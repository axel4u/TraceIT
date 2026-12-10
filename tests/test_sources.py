"""Live mode against mocked Google responses in the shape Google's API reference documents."""

from datetime import date, datetime
import json
import math
from pathlib import Path
import shutil
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

import sources
from app import create_app
from sources import GoogleSource, LiveSourceUnavailable, classify_change, plan

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
requires_interview_data = pytest.mark.skipif(not (FIXTURES / "acme" / "meta.json").is_file(),
                                             reason="Needs the private interview fixtures.")
ENV = {"GOOGLE_ADS_DEVELOPER_TOKEN": "dev", "GOOGLE_OAUTH_CLIENT_ID": "id", "GOOGLE_OAUTH_CLIENT_SECRET": "secret",
       "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh", "TRACEIT_SOURCE": "google"}


def fixture(client, name):
    return json.loads((FIXTURES / client / f"{name}.json").read_text(encoding="utf-8"))


def micros(value):
    return str(round(value * 1_000_000))


def as_change_event(row, zone, campaign_ids):
    """A fixture change row written back as the change_event Google would return."""
    local = datetime.fromisoformat(row["timestamp_utc"].replace("Z", "+00:00")).astimezone(zone)
    campaign = f"customers/1/campaigns/{campaign_ids.get(row['resource_name'], 0)}"
    event = {"resourceName": "customers/1/changeEvents/" + row["change_event_id"],
             "changeDateTime": local.strftime("%Y-%m-%d %H:%M:%S.000000"), "userEmail": row["user_email"],
             "campaign": campaign, "changeResourceName": campaign}
    kind = row["change_type"]
    if kind == "BIDDING_STRATEGY":
        def bid(text):
            name, _, target = text.partition(" (target ")
            body = {"biddingStrategyType": name}
            if target:
                body["targetCpa"] = {"targetCpaMicros": micros(float(target.rstrip(")")))}
            return {"campaign": body}
        event.update(changeResourceType="CAMPAIGN", resourceChangeOperation="UPDATE",
                     changedFields="bidding_strategy_type,target_cpa.target_cpa_micros",
                     oldResource=bid(row["old_value"]), newResource=bid(row["new_value"]))
    elif kind == "DAILY_BUDGET":
        event.update(changeResourceType="CAMPAIGN_BUDGET", resourceChangeOperation="UPDATE", changedFields="amount_micros",
                     oldResource={"campaignBudget": {"amountMicros": micros(float(row["old_value"]))}},
                     newResource={"campaignBudget": {"amountMicros": micros(float(row["new_value"]))}})
    elif kind == "CPC_BID":
        event.update(changeResourceType="AD_GROUP", resourceChangeOperation="UPDATE", changedFields="cpc_bid_micros",
                     oldResource={"adGroup": {"cpcBidMicros": micros(float(row["old_value"]))}},
                     newResource={"adGroup": {"cpcBidMicros": micros(float(row["new_value"]))}})
    elif kind == "KEYWORD_ADDED":
        text, _, rest = row["new_value"].partition(" (")
        event.update(changeResourceType="AD_GROUP_CRITERION", resourceChangeOperation="CREATE", changedFields="",
                     newResource={"adGroupCriterion": {"negative": "negative" in rest, "keyword": {
                         "text": text, "matchType": rest.split(",")[0].rstrip(")")}}})
    elif kind == "KEYWORD_PAUSED":
        event.update(changeResourceType="AD_GROUP_CRITERION", resourceChangeOperation="UPDATE", changedFields="status",
                     oldResource={"adGroupCriterion": {"status": "ENABLED", "keyword": {"text": "x", "matchType": "EXACT"}}},
                     newResource={"adGroupCriterion": {"status": "PAUSED", "keyword": {"text": "x", "matchType": "EXACT"}}})
    else:
        return None  # Conversion-action and ad-copy edits are left out: see the README's limits.
    return {"changeEvent": event}


def google(client):
    """A mock of the three Google endpoints, serving the client's fixture data in Google's REST shape."""
    meta = fixture(client, "meta")
    zone = ZoneInfo(meta["timezone"])
    campaign_ids = {r["campaign_name"]: r["campaign_id"] for r in fixture(client, "ads_campaign_daily")["rows"]}
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        assert request.headers["Authorization"] == "Bearer token"
        body = json.loads(request.content)
        if request.url.host == "googleads.googleapis.com":
            assert request.headers["developer-token"] == "dev"
            query = body["query"]
            quoted = query.split("BETWEEN ")[1].split("'") if "BETWEEN " in query else ["", None, "", None]
            start, end = quoted[1], quoted[3]
            if " FROM campaign " in query:
                results = [{"segments": {"date": r["date"], "device": r["device"]},
                            "campaign": {"id": str(r["campaign_id"]), "name": r["campaign_name"],
                                         "advertisingChannelType": r["campaign_type"]},
                            "metrics": {"impressions": str(r["impressions"]), "clicks": str(r["clicks"]),
                                        "costMicros": micros(r["cost"]), "conversions": r["conversions"],
                                        "conversionsValue": r["conversions_value"],
                                        "searchImpressionShare": r["search_impression_share"]}}
                           for r in fixture(client, "ads_campaign_daily")["rows"]]
            elif " FROM keyword_view " in query:
                results = [{"segments": {"date": r["date"], "device": r["device"]},
                            "campaign": {"id": str(r["campaign_id"]), "name": r["campaign_name"]},
                            "adGroup": {"name": r["ad_group"]},
                            "adGroupCriterion": {"keyword": {"text": r["keyword"], "matchType": r["match_type"]}},
                            "metrics": {"impressions": str(r["impressions"]), "clicks": str(r["clicks"]),
                                        "costMicros": micros(r["cost"]), "conversions": r["conversions"],
                                        "conversionsValue": r["conversions_value"]}}
                           for r in fixture(client, "ads_keyword_daily")["rows"]]
            else:
                results = [event for r in fixture(client, "ads_change_history")["rows"]
                           if (event := as_change_event(r, zone, campaign_ids))]
            results = [r for r in results if "segments" not in r or start <= r["segments"]["date"] <= end]
            return httpx.Response(200, json=[{"results": results[:len(results) // 2]},
                                             {"results": results[len(results) // 2:]}])  # Streamed in batches.
        landing = any(d["name"] == "landingPage" for d in body["dimensions"])
        name = "ga4_landing_page" if landing else "ga4_source_medium"
        dims = [d["name"] for d in body["dimensions"]]
        field = {"date": "date", "sessionSource": "session_source", "sessionMedium": "session_medium",
                 "landingPage": "landing_page"}
        metric = {"sessions": "sessions", "totalUsers": "total_users", "engagedSessions": "engaged_sessions",
                  "keyEvents": "key_event_conversions", "purchaseRevenue": "purchase_revenue"}
        rows = [{"dimensionValues": [{"value": r[field[d]].replace("-", "") if d == "date" else r[field[d]]} for d in dims],
                 "metricValues": [{"value": str(r[metric[m["name"]]])} for m in body["metrics"]]}
                for r in fixture(client, name)["rows"]]
        return httpx.Response(200, json={"dimensionHeaders": [{"name": d} for d in dims],
                                         "metricHeaders": [{"name": m["name"], "type": "TYPE_INTEGER"}
                                                           for m in body["metrics"]], "rows": rows})

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def live_app(tmp_path, monkeypatch, client):
    """TraceIT in live mode: the client folder holds only meta.json, Google is the mock above."""
    config = tmp_path / "clients"
    (config / client).mkdir(parents=True)
    shutil.copy(FIXTURES / client / "meta.json", config / client / "meta.json")
    http, seen = google(client)
    end = date.fromisoformat(fixture(client, "meta")["data_end"])
    monkeypatch.setenv("TRACEIT_SOURCE", "google")
    monkeypatch.setattr(sources, "GoogleSource", lambda root: GoogleSource(root, env=ENV, http=http,
                                                                          today=date.fromordinal(end.toordinal() + 1)))
    return TestClient(create_app(config, tmp_path / "live.db")), seen


def ask(client, http):
    with http.stream("POST", "/chat", json=dict(client_id=client, session_id="s", message="Why did Search CPA rise?",
                                                 model="offline")) as response:
        return [json.loads(line) for line in response.iter_lines()]


@requires_interview_data
def test_live_mode_answers_exactly_like_the_files(tmp_path, monkeypatch):
    live, seen = live_app(tmp_path, monkeypatch, "acme")
    monkeypatch.setenv("TRACEIT_SOURCE", "")
    files = TestClient(create_app(FIXTURES, tmp_path / "files.db"))
    a, b = ask("acme", live)[-1], ask("acme", files)[-1]
    assert a["type"] == b["type"] == "final", (a.get("text"), b.get("text"))
    fa, fb = a["comparison"]["figures"], b["comparison"]["figures"]
    for key in ("delta", "percent", "efficiency", "mix"):
        assert math.isclose(fa[key], fb[key], abs_tol=1e-9), key
    assert [(c["name"], round(c["contribution"], 9)) for c in fa["contributions"]] == \
           [(c["name"], round(c["contribution"], 9)) for c in fb["contributions"]]
    live_edits = {(e["change_type"], e["resource_name"], e["new_value"]) for e in a["timeline"]}
    assert ("BIDDING_STRATEGY", "Search - Generic", "MAXIMIZE_CLICKS") in live_edits
    assert ("DAILY_BUDGET", "Search - Brand", "220.00") in live_edits
    # Same timestamps after the account-timezone round trip.
    assert {e["timestamp_utc"] for e in a["timeline"] if e["change_type"] == "BIDDING_STRATEGY"} == \
           {e["timestamp_utc"] for e in b["timeline"] if e["change_type"] == "BIDDING_STRATEGY"}
    assert sum(r.url.host == "oauth2.googleapis.com" for r in seen) == 1  # The token is reused.
    assert not (tmp_path / "clients" / "acme" / "ads_campaign_daily.json").exists()


def test_live_mode_without_credentials_says_what_is_missing(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "meta.json").write_text(json.dumps(dict(
        client_id="acme", client_name="Acme", currency="USD", timezone="America/New_York",
        google_ads_customer_id="123-456-7890", ga4_property="properties/1")), encoding="utf-8")
    source = GoogleSource(tmp_path, env={}, http=httpx.Client(transport=httpx.MockTransport(
        lambda request: pytest.fail("nothing may be sent without credentials"))))
    with pytest.raises(LiveSourceUnavailable, match="GOOGLE_ADS_DEVELOPER_TOKEN"):
        source.read("acme", "ads_campaign_daily")
    details = plan(source.meta("acme"), env={}, today=date(2026, 12, 7))
    assert details["window"] == ["2026-11-09", "2026-12-06"] and not details["ready"]
    assert details["requests"][0]["url"].endswith("/customers/1234567890/googleAds:searchStream")
    assert details["requests"][3]["url"] == "https://analyticsdata.googleapis.com/v1beta/properties/1:runReport"
    assert "change_event" in details["requests"][2]["body"]["query"] and "LIMIT 10000" in details["requests"][2]["body"]["query"]


def test_unknown_change_is_kept_and_named():
    item = {"changeEvent": {"changeResourceType": "CAMPAIGN_CRITERION", "resourceChangeOperation": "UPDATE",
                            "changedFields": "bid_modifier"}}
    assert classify_change(item) == ("CAMPAIGN_CRITERION", "OTHER", "", "bid_modifier")


@requires_interview_data
def test_google_refusal_is_shown_not_hidden(tmp_path, monkeypatch):
    live, _ = live_app(tmp_path, monkeypatch, "acme")
    refuse = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json={"access_token": "t", "expires_in": 3600}) if request.url.host == "oauth2.googleapis.com"
        else httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})))
    monkeypatch.setattr(sources, "GoogleSource", lambda root: GoogleSource(root, env=ENV, http=refuse,
                                                                          today=date(2026, 12, 7)))
    events = ask("acme", TestClient(create_app(tmp_path / "clients", tmp_path / "refused.db")))
    assert events[-1]["type"] == "error" and "Google Ads refused the request (HTTP 403)" in events[-1]["text"]
