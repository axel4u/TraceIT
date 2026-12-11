"""Imports from Google exports: exact or refused. Exports are written in the layouts Google documents."""

import base64
import io
import json
import math
from datetime import datetime
from pathlib import Path
import zipfile
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import create_app
from imports import ImportRefused, classify, convert, parse_number, number_style

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
requires_interview_data = pytest.mark.skipif(not (FIXTURES / "acme" / "meta.json").is_file(),
                                             reason="Needs the private interview fixtures.")
DEVICE = {"DESKTOP": "Computers", "MOBILE": "Mobile phones", "TABLET": "Tablets"}
MATCH = {"EXACT": "Exact match", "PHRASE": "Phrase match", "BROAD": "Broad match"}


def fixture(client, name):
    return json.loads((FIXTURES / client / f"{name}.json").read_text(encoding="utf-8"))


def fmt(value, places, european):
    text = f"{value:,.{places}f}"
    return text.translate(str.maketrans(",.", ".,")) if european else text


def ads_export(client, kind, european=False, tamper=0.0):
    """A Google Ads report download: title, date range, header, rows, Total rows."""
    rows = fixture(client, "ads_campaign_daily" if kind == "campaign" else "ads_keyword_daily")["rows"]
    header = ["Day", "Campaign", "Campaign ID"] + (["Campaign type"] if kind == "campaign" else
                                                   ["Ad group", "Keyword", "Match type"]) + \
             ["Device", "Currency code", "Impr.", "Clicks", "Cost", "Conversions", "Conv. value"] + \
             (["Search impr. share", "Search lost IS (budget)", "Search lost IS (rank)"] if kind == "campaign" else [])
    sep = ";" if european else ","
    quote = lambda cells: sep.join('"' + str(c).replace('"', '""') + '"' for c in cells)
    lines = [f"{'Campaign' if kind == 'campaign' else 'Search keyword'} report", "All time", quote(header)]
    for r in rows:
        cells = [r["date"], r["campaign_name"], r["campaign_id"]]
        cells += ([r["campaign_type"].replace("_", " ").title()] if kind == "campaign" else
                  [r["ad_group"], r["keyword"], MATCH[r["match_type"]]])
        cells += [DEVICE[r["device"]], "USD", fmt(r["impressions"], 0, european), fmt(r["clicks"], 0, european),
                  fmt(r["cost"], 2, european), fmt(r["conversions"], 2, european), fmt(r["conversions_value"], 2, european)]
        if kind == "campaign":
            cells += ["--" if r[f] is None else fmt(100 * r[f], 2, european) + "%" for f in ("search_impression_share",
                      "search_budget_lost_impression_share", "search_rank_lost_impression_share")]
        lines.append(quote(cells))
    total = lambda f: sum(r[f] for r in rows)
    width = 4 if kind == "campaign" else 6
    lines.append(quote(["Total: Account"] + [""] * width + ["USD", fmt(total("impressions"), 0, european),
                       fmt(total("clicks"), 0, european), fmt(total("cost") + tamper, 2, european),
                       fmt(total("conversions"), 2, european), fmt(total("conversions_value"), 2, european)]))
    text = "\n".join(lines)
    return text.encode("utf-16") if european else text.encode("utf-8")


CHANGE_TEXT = {
    "BIDDING_STRATEGY": "Bid strategy type changed from {old} to {new}",
    "BIDDING_STRATEGY_TARGET": "Target CPA changed from {old} to {new}",
    "DAILY_BUDGET": "Budget amount changed from {old} to {new}",
    "CPC_BID": "Default max. CPC changed from {old} to {new}",
    "FINAL_URL": "Final URL changed from {old} to {new}",
    "COUNTING_TYPE": "Count changed from {old} to {new}",
    "ATTRIBUTION_MODEL": "Attribution model changed from {old} to {new}",
    "AD_COPY": "Headline changed from {old} to {new}",
    "KEYWORD_PAUSED": "Status changed from Enabled to Paused",
}


def change_export(client):
    meta, rows = fixture(client, "meta"), fixture(client, "ads_change_history")["rows"]
    zone = ZoneInfo(meta["timezone"])
    lines = ['"Date & time","User","Campaign","Ad group","Changes"']
    for r in rows:
        local = datetime.fromisoformat(r["timestamp_utc"].replace("Z", "+00:00")).astimezone(zone)
        stamp = local.strftime("%b %d, %Y, %I:%M:%S %p").replace(" 0", " ")
        if r["change_type"] == "KEYWORD_ADDED":
            text = ("Negative keyword " if r["resource_type"] == "NEGATIVE_KEYWORD" else "Keyword ") + \
                   f"{r['new_value']} added"
        else:
            text = CHANGE_TEXT[r["change_type"]].format(old=r["old_value"], new=r["new_value"])
        lines.append(",".join(f'"{c}"' for c in (stamp, r["user_email"], r["resource_name"], "", text.replace('"', '""'))))
    return "\n".join(lines).encode("utf-8")


def ga4_export(client, landing=False):
    rows = fixture(client, "ga4_landing_page" if landing else "ga4_source_medium")["rows"]
    header = ["Session source / medium", "Date"] + (["Landing page + query string"] if landing else []) + \
             ["Sessions", "Total users", "Engaged sessions", "Key events", "Purchase revenue"]
    lines = ["# ----------------------------------------", "# Traffic acquisition", "# Start date: 20261012",
             "# ----------------------------------------", "", ",".join(header),
             ",".join(["Grand total", ""] + ([""] if landing else []) + ["0"] * 5)]
    for r in rows:
        cells = [f"{r['session_source']} / {r['session_medium']}", r["date"].replace("-", "")]
        cells += [r["landing_page"]] if landing else []
        cells += [str(r["sessions"]), str(r["total_users"]), str(r["engaged_sessions"]),
                  f"{r['key_event_conversions']:.2f}", f"{r['purchase_revenue']:.2f}"]
        lines.append(",".join('"' + c + '"' for c in cells))
    return "\n".join(lines).encode("utf-8")


def exports(client, european=False):
    return [("campaign.csv", ads_export(client, "campaign", european)),
            ("keywords.csv", ads_export(client, "keyword", european)), ("changes.csv", change_export(client)),
            ("traffic.csv", ga4_export(client)), ("landing.csv", ga4_export(client, landing=True))]


def details(client, client_id):
    meta = fixture(client, "meta")
    return dict(client_id=client_id, client_name="Imported " + client, currency=meta["currency"],
                timezone=meta["timezone"], google_ads_customer_id="999-000-1111", ga4_property="properties/999")


def upload(http, files, client):
    body = dict(client=client, files=[dict(name=name, content=base64.b64encode(data).decode()) for name, data in files])
    return http.post("/imports/preview", json=body).json()


def ask(http, client):
    with http.stream("POST", "/chat", json=dict(client_id=client, session_id="s-" + client, model="offline",
                                                 message="Why did Search cost per conversion rise last week?")) as r:
        return [json.loads(line) for line in r.iter_lines()][-1]


@requires_interview_data
@pytest.mark.parametrize("european", [False, True], ids=["US CSV", "European UTF-16"])
def test_imported_exports_answer_exactly_like_the_files(tmp_path, european):
    http = TestClient(create_app(FIXTURES, tmp_path / "chat.db"))
    preview = upload(http, exports("acme", european), details("acme", "acme-export"))
    assert preview["ok"], preview.get("error")
    assert preview["row"]["status"] == "Investigate" and not (tmp_path / "uploads" / "acme-export").exists()
    stored = json.loads((tmp_path / "import-staging" / preview["token"] / "acme-export" / "ads_campaign_daily.json")
                        .read_text(encoding="utf-8"))["rows"]
    original_rows = {(r["date"], r["campaign_id"], r["device"]): r for r in fixture("acme", "ads_campaign_daily")["rows"]}
    for row in stored:  # Every value, not only the answer: shares stay unknown where Google shows "--".
        source = original_rows[(row["date"], row["campaign_id"], row["device"])]
        for field in ("cost", "conversions", "clicks", "impressions", "conversions_value", "search_impression_share"):
            assert source[field] == row[field] or math.isclose(source[field], row[field], abs_tol=1e-9), field
    assert {f["file"]: f["rows"] for f in preview["files"]}["ads_campaign_daily.json"] == \
           len(fixture("acme", "ads_campaign_daily")["rows"])
    assert http.post(f"/imports/{preview['token']}/confirm").json() == {"client_id": "acme-export"}
    assert "acme-export" in [row["client_id"] for row in http.get("/board").json()["clients"]]
    imported, original = ask(http, "acme-export"), ask(http, "acme")
    a, b = imported["comparison"]["figures"], original["comparison"]["figures"]
    for key in ("delta", "percent", "efficiency", "mix"):
        assert math.isclose(a[key], b[key], abs_tol=1e-9), key
    assert [c["name"] for c in a["contributions"]] == [c["name"] for c in b["contributions"]]
    assert {(e["change_type"], e["timestamp_utc"]) for e in imported["timeline"]} == \
           {(e["change_type"], e["timestamp_utc"]) for e in original["timeline"]}
    # The import is its own client: the original's IDs never appear, and it cannot read the original.
    assert "123-456-7890" not in json.dumps(imported)
    assert http.post(f"/imports/{preview['token']}/confirm").status_code == 404  # A preview is used once.


@requires_interview_data
def test_conversion_counting_edit_in_the_export_is_seen(tmp_path):
    http = TestClient(create_app(FIXTURES, tmp_path / "chat.db"))
    preview = upload(http, exports("globex"), details("globex", "globex-export"))
    assert preview["ok"], preview.get("error")
    assert preview["row"]["status"] == "Check tracking"  # Unlike the live API, the UI export includes it.


@requires_interview_data
def test_rows_that_do_not_match_the_export_total_are_refused(tmp_path):
    files = exports("acme")
    files[0] = ("campaign.csv", ads_export("acme", "campaign", tamper=12.5))
    with pytest.raises(ImportRefused, match=r"do not add up to the export's own 'Total: Account' row \(cost differs by 12.50\)"):
        convert(files, details("acme", "x"))


@requires_interview_data
def test_missing_column_and_wrong_currency_are_named(tmp_path):
    files = exports("acme")
    text = ads_export("acme", "campaign").decode().replace('"Campaign ID"', '"Campaign id code"', 1)
    with pytest.raises(ImportRefused, match="add the column\\(s\\) Campaign ID"):
        convert([("campaign.csv", text.encode())] + files[1:], details("acme", "x"))
    with pytest.raises(ImportRefused, match="rows are in USD, but the client's currency is EUR"):
        convert(files, dict(details("acme", "x"), currency="EUR"))


def test_numbers_and_dates_that_could_be_read_two_ways_are_refused():
    assert number_style(["1,234.56", "12"], "f") == "point" and number_style(["1.234,56"], "f") == "comma"
    assert parse_number("US$1,234.50", "point", "f", "cost") == 1234.5
    assert parse_number("89,80 %", "comma", "f", "share") == pytest.approx(0.898)
    assert parse_number("< 10%", "point", "f", "share") is None and parse_number("--", "point", "f", "x") == 0.0
    with pytest.raises(ImportRefused, match="could be read two ways"):
        number_style(["1,234", "2,500"], "f")
    with pytest.raises(ImportRefused, match="two different formats"):
        number_style(["1,234.56", "7,5"], "f")
    from imports import date_parser
    assert date_parser(["13/02/2026", "01/02/2026"], "f")("01/02/2026") == "2026-02-01"
    assert date_parser(["02/13/2026", "02/01/2026"], "f")("02/01/2026") == "2026-02-01"
    with pytest.raises(ImportRefused, match="day/month or month/day"):
        date_parser(["01/02/2026", "03/04/2026"], "f")


def test_change_history_text_is_classified_or_kept():
    assert classify("Bid strategy type changed from Target CPA to Maximize clicks")[1:] == \
           ("BIDDING_STRATEGY", "Target CPA", "Maximize clicks")
    assert classify("Count changed from Every to One")[:2] == ("CONVERSION_ACTION", "COUNTING_TYPE")
    assert classify("Location targeting: added Boston")[:2] == ("OTHER", "OTHER")


def test_zip_paths_are_never_used_and_unknown_files_are_refused(tmp_path):
    http = TestClient(create_app(FIXTURES, tmp_path / "chat.db"))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../../evil.json", "{}")
    result = upload(http, [("client.zip", archive.getvalue())],
                    dict(client_id="x", client_name="X", currency="USD", timezone="UTC"))
    assert not result["ok"] and "evil.json: not one of TraceIT's file names" in result["error"]
    assert not (tmp_path.parent / "evil.json").exists()
    assert http.post("/imports/../confirm").status_code == 404
    assert http.post("/imports/0123456789abcdef/confirm").status_code == 404


@requires_interview_data
def test_fixture_zip_imports_and_existing_names_are_refused(tmp_path):
    http = TestClient(create_app(FIXTURES, tmp_path / "chat.db"))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        for path in (FIXTURES / "initech").iterdir():
            z.write(path, "initech/" + path.name)
    taken = upload(http, [("initech.zip", archive.getvalue())], dict(client_id="", client_name=""))
    assert not taken["ok"] and "already exists" in taken["error"]
    fresh = upload(http, [("initech.zip", archive.getvalue())], dict(client_id="initech-copy"))
    assert fresh["ok"], fresh.get("error")
    assert fresh["row"]["status"] == "Steady" and fresh["client"]["ga4_property"] == fixture("initech", "meta")["ga4_property"]
