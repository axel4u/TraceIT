from datetime import date, timedelta
import json

import pytest
from fastapi.testclient import TestClient

from app import create_app
from metrics import FILES


@pytest.fixture
def fixture_set(tmp_path):
    client_id = "synthetic"
    root = tmp_path / "fixtures"
    folder = root / client_id
    folder.mkdir(parents=True)
    meta = dict(client_id=client_id, google_ads_customer_id="ads-1", ga4_property="ga4-1",
                currency="USD", timezone="UTC", data_start="2026-11-23", data_end="2026-12-06")
    (folder / "meta.json").write_text(json.dumps(meta))
    days = [(date(2026, 11, 23) + timedelta(days=index)).isoformat() for index in range(14)]
    for dataset, name in FILES.items():
        rows = []
        if dataset == "campaign":
            rows = [dict(row_id=f"ad-{index}", date=day, campaign_id=1, campaign_type="SEARCH",
                         campaign_name="Sample search", device="MOBILE", cost=10, conversions=2,
                         clicks=10, impressions=100) for index, day in enumerate(days)]
        elif dataset == "source_medium":
            rows = [dict(row_id=f"ga-{index}", date=day, session_source="google", session_medium="cpc",
                         sessions=10, key_event_conversions=2, purchase_revenue=40)
                    for index, day in enumerate(days)]
        (folder / (name + ".json")).write_text(json.dumps(dict(meta, rows=rows)))
    return folder, TestClient(create_app(root, tmp_path / "chat.db"))


def edit(folder, dataset, update):
    path = folder / (FILES[dataset] + ".json")
    document = json.loads(path.read_text())
    update(document)
    path.write_text(json.dumps(document))


def chat(client):
    response = client.post("/chat", json=dict(client_id="synthetic", session_id="validation",
                                            message="Why did Search CPA change?", model="offline"))
    return [json.loads(line) for line in response.iter_lines()]


def test_rejects_duplicate_grain_and_invalid_numbers(fixture_set):
    folder, client = fixture_set
    edit(folder, "campaign", lambda doc: doc["rows"].append(dict(doc["rows"][0], row_id="duplicate")))
    reply = chat(client)
    assert reply[-1]["type"] == "error" and "duplicate row" in reply[-1]["text"]
    assert not any(item["type"] == "final" for item in reply)
    edit(folder, "campaign", lambda doc: doc["rows"].pop())
    edit(folder, "campaign", lambda doc: doc["rows"][0].update(cost="10.00"))
    reply = chat(client)
    assert reply[-1]["type"] == "error" and "cost must be a finite number" in reply[-1]["text"]


def test_rejects_mismatched_units(fixture_set):
    folder, client = fixture_set
    edit(folder, "source_medium", lambda doc: doc.update(currency="EUR"))
    result = chat(client)[-1]
    assert result["type"] == "error" and "currency differs" in result["text"]


def test_withholds_partial_period_cpa_and_ga4_comparison(fixture_set):
    folder, client = fixture_set
    edit(folder, "campaign", lambda doc: doc["rows"].pop())
    edit(folder, "source_medium", lambda doc: doc["rows"].pop())
    final = chat(client)[-1]
    assert final["type"] == "final"
    assert final["comparison"]["figures"]["current"]["cpa"] is None
    assert final["comparison"]["figures"]["delta"] is None
    assert "Comparison unavailable" in final["text"] and "2026-12-06" in final["text"]
    assert "GA4 comparison is incomplete" in final["text"]
    assert "GA4 key events and Ads Search conversions differ" not in final["text"]


def test_replacement_dates_and_client_use_the_same_schema(fixture_set):
    folder, client = fixture_set
    for dataset in ("campaign", "source_medium"):
        def shift(document):
            for index, row in enumerate(document["rows"]):
                row["date"] = (date.fromisoformat(row["date"]) + timedelta(days=28)).isoformat()
                if dataset == "campaign" and index >= 7:
                    row["cost"] = 14
        edit(folder, dataset, shift)
    question = "Compare 2026-12-21 to 2026-12-27 with 2026-12-28 to 2027-01-03."
    response = client.post("/chat", json=dict(client_id="synthetic", session_id="new-periods",
                                            message=question, model="offline"))
    final = json.loads(response.text.splitlines()[-1])
    assert final["type"] == "final"
    assert final["comparison"]["figures"]["baseline"]["cpa"] == 5
    assert final["comparison"]["figures"]["current"]["cpa"] == 7
    assert "2027-01-03" in final["summary"]["periods"]
    assert "7.00" in final["summary"]["headline"]


def shift_all(folder, days):
    for dataset in ("campaign", "source_medium"):
        def shift(document):
            for row in document["rows"]:
                row["date"] = (date.fromisoformat(row["date"]) + timedelta(days=days)).isoformat()
        edit(folder, dataset, shift)


def test_last_week_follows_the_client_data_range(fixture_set):
    """Evaluator data may cover other dates: 'last week' comes from meta.json, not a fixed calendar."""
    folder, client = fixture_set
    shift_all(folder, 28)
    meta = json.loads((folder / "meta.json").read_text())
    meta.update(data_start="2026-12-21", data_end="2027-01-06")  # ends on a Wednesday
    (folder / "meta.json").write_text(json.dumps(meta))
    final = chat(client)[-1]
    assert final["type"] == "final"
    assert final["summary"]["periods"] == "2026-12-28 to 2027-01-03 vs 2026-12-21 to 2026-12-27"
    assert final["comparison"]["figures"]["current"]["cpa"] == 5


def test_last_week_falls_back_to_latest_campaign_date(fixture_set):
    folder, client = fixture_set
    shift_all(folder, -14)
    meta = json.loads((folder / "meta.json").read_text())
    del meta["data_end"]
    (folder / "meta.json").write_text(json.dumps(meta))
    final = chat(client)[-1]
    assert final["type"] == "final"
    assert final["summary"]["periods"] == "2026-11-16 to 2026-11-22 vs 2026-11-09 to 2026-11-15"


def test_names_a_missing_keyword_campaign_name(fixture_set):
    folder, client = fixture_set
    row = dict(row_id="kw-1", date="2026-12-01", campaign_id=1, ad_group="AG", keyword="shoes", match_type="PHRASE",
               device="MOBILE", cost=1, conversions=0, clicks=1, impressions=10)
    edit(folder, "keyword", lambda doc: doc["rows"].append(row))
    response = client.post("/chat", json=dict(client_id="synthetic", session_id="keywords",
                                            message="Show me the keyword drill-down.", model="offline"))
    final = json.loads(response.text.splitlines()[-1])
    assert final["type"] == "error" and "row 1: missing campaign_name" in final["text"]
