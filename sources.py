"""Where client data comes from: the fixture files, or Google Ads and GA4 directly.

FixtureTools reads every document through one method, so a source only has to return the same six
documents the fixtures hold. GoogleSource builds them from the Google Ads API (GAQL over REST) and the
GA4 Data API, then hands them to the same validation, scoping, verification and investigation code.
Each client still has a local meta.json: the IDs, currency and timezone an agency configures per client.

Set TRACEIT_SOURCE=google and the credentials in CREDENTIALS to use it. Without them, /live/plan shows
the exact requests TraceIT would send and which credential is missing; nothing is sent.

This code follows Google's published API reference. It is tested against mocked responses in that
documented shape, not against a live account.
"""

from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import httpx

CREDENTIALS = {
    "GOOGLE_ADS_DEVELOPER_TOKEN": "Google Ads API developer token (apply in the Ads API Center; a test token works on test accounts)",
    "GOOGLE_OAUTH_CLIENT_ID": "OAuth client ID from a Google Cloud project",
    "GOOGLE_OAUTH_CLIENT_SECRET": "OAuth client secret for that client ID",
    "GOOGLE_OAUTH_REFRESH_TOKEN": "Refresh token granted the adwords and analytics.readonly scopes",
}
OPTIONAL = {"GOOGLE_ADS_LOGIN_CUSTOMER_ID": "Manager account ID, when access goes through a manager (MCC) account"}
ADS_VERSION = os.getenv("GOOGLE_ADS_API_VERSION", "v22")
WINDOW_DAYS = 28  # Covers the latest complete week and the one before; change history keeps only 30 days.
CACHE_SECONDS = 900
LIMITS = [
    "Google Ads change history (change_event) does not list conversion actions among its resource types, so "
    "conversion counting and attribution edits are not visible in live mode. The Ads-versus-GA4 gap check "
    "still flags a measurement shift.",
    "change_event returns only the last 30 days, at most 10,000 rows per query; TraceIT asks for 28 days.",
    "The Google Ads API needs an approved developer token for live accounts. The GA4 Data API is free "
    "within its quotas.",
    "Ads dates are in the account's timezone and GA4 dates in the property's, as in the fixtures.",
]

ADS_HEADER = ("client_id", "client_name", "currency", "timezone", "google_ads_customer_id")
GA_HEADER = ("client_id", "client_name", "currency", "timezone", "ga4_property")


def gaql(name, start, end):
    """The GAQL query for one fixture file, for [start, end] in the account's timezone."""
    between = f"segments.date BETWEEN '{start}' AND '{end}'"
    if name == "ads_campaign_daily":
        return ("SELECT segments.date, campaign.id, campaign.name, campaign.advertising_channel_type, "
                "segments.device, metrics.impressions, metrics.clicks, metrics.cost_micros, metrics.conversions, "
                "metrics.conversions_value, metrics.search_impression_share, "
                "metrics.search_budget_lost_impression_share, metrics.search_rank_lost_impression_share "
                f"FROM campaign WHERE {between}")
    if name == "ads_keyword_daily":
        return ("SELECT segments.date, campaign.id, campaign.name, ad_group.name, "
                "ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type, segments.device, "
                "metrics.impressions, metrics.clicks, metrics.cost_micros, metrics.conversions, "
                f"metrics.conversions_value FROM keyword_view WHERE {between} "
                "AND campaign.advertising_channel_type = 'SEARCH'")
    if name == "ads_change_history":
        return ("SELECT change_event.resource_name, change_event.change_date_time, change_event.user_email, "
                "change_event.change_resource_type, change_event.change_resource_name, "
                "change_event.resource_change_operation, change_event.changed_fields, change_event.old_resource, "
                "change_event.new_resource, change_event.campaign FROM change_event "
                f"WHERE change_event.change_date_time >= '{start} 00:00:00' "
                f"AND change_event.change_date_time <= '{end} 23:59:59' "
                "ORDER BY change_event.change_date_time LIMIT 10000")
    raise KeyError(name)


def ga4_body(name, start, end):
    dimensions = ["date", "sessionSource", "sessionMedium"] + (["landingPage"] if name == "ga4_landing_page" else [])
    return {"dateRanges": [{"startDate": start, "endDate": end}],
            "dimensions": [{"name": item} for item in dimensions],
            "metrics": [{"name": item} for item in
                        ("sessions", "totalUsers", "engagedSessions", "keyEvents", "purchaseRevenue")],
            "limit": 250000}


def window(meta, today=None):
    """The last WINDOW_DAYS full days, ending yesterday in the client's timezone."""
    today = today or datetime.now(ZoneInfo(meta["timezone"])).date()
    end = today - timedelta(days=1)
    return (end - timedelta(days=WINDOW_DAYS - 1)).isoformat(), end.isoformat()


def plan(meta, env=None, today=None):
    """Every request live mode would send for this client, and what it still needs. Sends nothing."""
    env = os.environ if env is None else env
    start, end = window(meta, today)
    customer = meta["google_ads_customer_id"].replace("-", "")
    requests = [dict(file=name + ".json", api="Google Ads API", method="POST",
                     url=f"https://googleads.googleapis.com/{ADS_VERSION}/customers/{customer}/googleAds:searchStream",
                     body={"query": gaql(name, start, end)})
                for name in ("ads_campaign_daily", "ads_keyword_daily", "ads_change_history")]
    requests += [dict(file=name + ".json", api="GA4 Data API", method="POST",
                      url=f"https://analyticsdata.googleapis.com/v1beta/{meta['ga4_property']}:runReport",
                      body=ga4_body(name, start, end))
                 for name in ("ga4_source_medium", "ga4_landing_page")]
    missing = [dict(name=key, what=text) for key, text in CREDENTIALS.items() if not env.get(key)]
    return dict(client_id=meta["client_id"], window=[start, end], ready=not missing, missing=missing,
                optional=[dict(name=key, what=text) for key, text in OPTIONAL.items()],
                active=env.get("TRACEIT_SOURCE") == "google", requests=requests, limits=LIMITS)


class LiveSourceUnavailable(ValueError):
    """Shown to the user as the turn's error: what is missing or what Google refused."""


# ---- Mapping Google's documented REST responses to the fixture schema --------------------------------

def _number(value):
    return float(value) if value not in (None, "") else 0.0


def _merge(rows, dimensions, fields):
    """Sum rows that share the dataset grain (for example the same keyword text twice in an ad group)."""
    merged = {}
    for row in rows:
        key = tuple(row[field] for field in dimensions)
        if key in merged:
            for field in fields:
                merged[key][field] += row[field]
        else:
            merged[key] = row
    return list(merged.values())


def campaign_rows(client_id, results):
    rows = []
    for item in results:
        campaign, segments, metrics = item["campaign"], item["segments"], item.get("metrics", {})
        rows.append(dict(date=segments["date"], campaign_id=int(campaign["id"]), campaign_name=campaign["name"],
                         campaign_type=campaign["advertisingChannelType"], device=segments["device"],
                         impressions=_number(metrics.get("impressions")), clicks=_number(metrics.get("clicks")),
                         cost=_number(metrics.get("costMicros")) / 1e6, conversions=_number(metrics.get("conversions")),
                         conversions_value=_number(metrics.get("conversionsValue")),
                         search_impression_share=metrics.get("searchImpressionShare"),
                         search_budget_lost_impression_share=metrics.get("searchBudgetLostImpressionShare"),
                         search_rank_lost_impression_share=metrics.get("searchRankLostImpressionShare")))
    rows = _merge(rows, ("date", "campaign_id", "device"), ("impressions", "clicks", "cost", "conversions",
                                                             "conversions_value"))
    for row in rows:
        row["row_id"] = f"{client_id}-camp-{row['date']}-{row['campaign_id']}-{row['device']}"
    return rows


def keyword_rows(client_id, results):
    rows = []
    for item in results:
        keyword = item["adGroupCriterion"]["keyword"]
        metrics, segments = item.get("metrics", {}), item["segments"]
        rows.append(dict(date=segments["date"], campaign_id=int(item["campaign"]["id"]),
                         campaign_name=item["campaign"]["name"], ad_group=item["adGroup"]["name"],
                         keyword=keyword["text"], match_type=keyword["matchType"], device=segments["device"],
                         impressions=_number(metrics.get("impressions")), clicks=_number(metrics.get("clicks")),
                         cost=_number(metrics.get("costMicros")) / 1e6, conversions=_number(metrics.get("conversions")),
                         conversions_value=_number(metrics.get("conversionsValue"))))
    rows = _merge(rows, ("date", "campaign_id", "ad_group", "keyword", "match_type", "device"),
                  ("impressions", "clicks", "cost", "conversions", "conversions_value"))
    for index, row in enumerate(sorted(rows, key=lambda r: (r["date"], r["campaign_id"], r["ad_group"],
                                                            r["keyword"], r["match_type"], r["device"]))):
        row["row_id"] = f"{client_id}-kw-{row['date']}-{index:06d}"
    return rows


def _money(micros):
    return f"{int(micros) / 1e6:.2f}"


def _bidding(campaign):
    kind = campaign.get("biddingStrategyType")
    target = (campaign.get("targetCpa") or {}).get("targetCpaMicros") or \
        (campaign.get("maximizeConversions") or {}).get("targetCpaMicros")
    roas = (campaign.get("targetRoas") or {}).get("targetRoas")
    return (kind or "") + (f" (target {_money(target)})" if target else f" (target ROAS {roas})" if roas else "")


def classify_change(item):
    """(resource_type, change_type, old_value, new_value) in the fixture's vocabulary."""
    event = item["changeEvent"]
    kind, operation = event.get("changeResourceType", "UNSPECIFIED"), event.get("resourceChangeOperation", "")
    fields = event.get("changedFields", "")
    fields = fields if isinstance(fields, str) else ",".join(fields.get("paths", []))
    old, new = event.get("oldResource") or {}, event.get("newResource") or {}
    if kind == "CAMPAIGN":
        a, b = old.get("campaign", {}), new.get("campaign", {})
        if "bidding_strategy_type" in fields or "biddingStrategyType" in fields:
            return "CAMPAIGN", "BIDDING_STRATEGY", _bidding(a), _bidding(b)
        if "target_cpa" in fields or "targetCpa" in fields or "target_roas" in fields or "targetRoas" in fields:
            return "CAMPAIGN", "BIDDING_STRATEGY_TARGET", _bidding(a), _bidding(b)
        if "status" in fields:
            return "CAMPAIGN", "CAMPAIGN_STATUS", a.get("status", ""), b.get("status", "")
    if kind == "CAMPAIGN_BUDGET" and ("amount_micros" in fields or "amountMicros" in fields):
        a, b = old.get("campaignBudget", {}), new.get("campaignBudget", {})
        return ("CAMPAIGN_BUDGET", "DAILY_BUDGET", _money(a.get("amountMicros", 0)) if a else "",
                _money(b.get("amountMicros", 0)) if b else "")
    if kind == "AD_GROUP" and ("cpc_bid_micros" in fields or "cpcBidMicros" in fields):
        a, b = old.get("adGroup", {}), new.get("adGroup", {})
        return "AD_GROUP", "CPC_BID", _money(a.get("cpcBidMicros", 0)), _money(b.get("cpcBidMicros", 0))
    if kind == "AD_GROUP_CRITERION":
        a, b = old.get("adGroupCriterion", {}), new.get("adGroupCriterion", {})
        keyword = (b or a).get("keyword", {})
        negative = (b or a).get("negative", False)
        label = f"{keyword.get('text', '')} ({keyword.get('matchType', '')}{', negative' if negative else ''})"
        resource = "NEGATIVE_KEYWORD" if negative else "KEYWORD"
        if operation == "CREATE":
            return resource, "KEYWORD_ADDED", "", label
        if "status" in fields and b.get("status") == "PAUSED":
            return resource, "KEYWORD_PAUSED", a.get("status", ""), "PAUSED"
    if kind in ("AD", "AD_GROUP_AD"):
        a = old.get("ad") or old.get("adGroupAd", {}).get("ad", {})
        b = new.get("ad") or new.get("adGroupAd", {}).get("ad", {})
        if "final_urls" in fields or "finalUrls" in fields:
            return "AD", "FINAL_URL", ", ".join(a.get("finalUrls", [])), ", ".join(b.get("finalUrls", []))
        if "responsive_search_ad" in fields or "responsiveSearchAd" in fields:
            text = lambda ad: " | ".join(part.get("text", "") for part in
                                         (ad.get("responsiveSearchAd") or {}).get("headlines", []))
            return "AD", "AD_COPY", text(a), text(b)
    # Anything else is kept and named by the fields that changed, never dropped.
    return kind, "OTHER", "", fields or operation


def change_rows(client_id, results, timezone, campaign_names):
    zone, rows = ZoneInfo(timezone), []
    for index, item in enumerate(results):
        event = item["changeEvent"]
        local = datetime.fromisoformat(event["changeDateTime"].replace(" ", "T")).replace(tzinfo=zone)
        resource_type, change_type, old_value, new_value = classify_change(item)
        campaign_id = (event.get("campaign") or "").rsplit("/", 1)[-1]
        rows.append(dict(change_event_id=event.get("resourceName") or f"{client_id}-chg-{index:06d}",
                         timestamp_utc=local.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                         user_email=event.get("userEmail", ""), resource_type=resource_type,
                         resource_name=campaign_names.get(campaign_id) or event.get("changeResourceName", ""),
                         change_type=change_type, old_value=old_value, new_value=new_value))
    return rows


def ga4_rows(client_id, response, landing=False):
    names = [item["name"] for item in response.get("dimensionHeaders", [])]
    metrics = [item["name"] for item in response.get("metricHeaders", [])]
    rows = []
    for index, item in enumerate(response.get("rows", [])):
        dims = dict(zip(names, (value["value"] for value in item["dimensionValues"])))
        values = dict(zip(metrics, (_number(value["value"]) for value in item["metricValues"])))
        day = dims["date"]
        row = dict(row_id=f"{client_id}-ga4{'lp' if landing else 'sm'}-{index:06d}",
                   date=f"{day[:4]}-{day[4:6]}-{day[6:]}", session_source=dims["sessionSource"],
                   session_medium=dims["sessionMedium"], sessions=values.get("sessions", 0.0),
                   total_users=values.get("totalUsers", 0.0), engaged_sessions=values.get("engagedSessions", 0.0),
                   key_event_conversions=values.get("keyEvents", 0.0),
                   purchase_revenue=values.get("purchaseRevenue", 0.0))
        if landing:
            row["landing_page"] = dims["landingPage"]
        rows.append(row)
    return rows


class GoogleSource:
    """Reads the same six documents as the fixtures, from Google. Same interface as reading the files."""

    def __init__(self, root, env=None, http=None, today=None):
        self.root = Path(root).resolve()
        self.env = os.environ if env is None else env
        self.http = http or httpx.Client(timeout=30)
        self.today = today
        self._token = (None, 0.0)
        self._cache = {}

    def meta(self, client_id):
        meta = json.loads((self.root / client_id / "meta.json").read_text(encoding="utf-8-sig"))
        meta["data_start"], meta["data_end"] = window(meta, self.today)
        return meta

    def token(self):
        missing = [key for key in CREDENTIALS if not self.env.get(key)]
        if missing:
            raise LiveSourceUnavailable("Live Google data needs " + ", ".join(missing) + ". See /live/plan.")
        value, expires = self._token
        if value and expires > time.time() + 60:
            return value
        response = self.http.post("https://oauth2.googleapis.com/token", data=dict(
            grant_type="refresh_token", client_id=self.env["GOOGLE_OAUTH_CLIENT_ID"],
            client_secret=self.env["GOOGLE_OAUTH_CLIENT_SECRET"],
            refresh_token=self.env["GOOGLE_OAUTH_REFRESH_TOKEN"]))
        if response.status_code != 200:
            raise LiveSourceUnavailable(f"Google sign-in failed (HTTP {response.status_code}).")
        body = response.json()
        self._token = (body["access_token"], time.time() + float(body.get("expires_in", 3600)))
        return self._token[0]

    def _post(self, url, body, ads):
        headers = {"Authorization": "Bearer " + self.token()}
        if ads:
            headers["developer-token"] = self.env["GOOGLE_ADS_DEVELOPER_TOKEN"]
            if self.env.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID"):
                headers["login-customer-id"] = self.env["GOOGLE_ADS_LOGIN_CUSTOMER_ID"].replace("-", "")
        response = self.http.post(url, json=body, headers=headers)
        if response.status_code != 200:
            raise LiveSourceUnavailable(f"{'Google Ads' if ads else 'GA4'} refused the request "
                                        f"(HTTP {response.status_code}).")
        return response.json()

    def read(self, client_id, name):
        if name == "meta":
            return self.meta(client_id)
        cached = self._cache.get((client_id, name))
        if cached and cached[0] > time.time():
            return cached[1]
        meta = self.meta(client_id)
        start, end = meta["data_start"], meta["data_end"]
        request = {item["file"]: item for item in plan(meta, self.env, self.today)["requests"]}[name + ".json"]
        if name.startswith("ads_"):
            batches = self._post(request["url"], request["body"], ads=True)
            results = [row for batch in batches for row in batch.get("results", [])]
            if name == "ads_campaign_daily":
                rows = campaign_rows(client_id, results)
            elif name == "ads_keyword_daily":
                rows = keyword_rows(client_id, results)
            else:
                names = {str(row["campaign_id"]): row["campaign_name"]
                         for row in self.read(client_id, "ads_campaign_daily")["rows"]}
                rows = change_rows(client_id, results, meta["timezone"], names)
            header = ADS_HEADER
        else:
            rows = ga4_rows(client_id, self._post(request["url"], request["body"], ads=False),
                            landing=name == "ga4_landing_page")
            header = GA_HEADER
        document = {key: meta[key] for key in header if key in meta}
        document.update(client_id=client_id, rows=rows, source="google", window=[start, end])
        self._cache[(client_id, name)] = (time.time() + CACHE_SECONDS, document)
        return document
