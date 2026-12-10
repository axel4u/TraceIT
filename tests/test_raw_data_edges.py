"""Raw-data shapes an evaluator's fixtures may contain that the supplied clients do not."""
from datetime import date, timedelta
import json
import random

import pytest
from fastapi.testclient import TestClient

from app import create_app
from check_fixtures import check
from metrics import FILES, FixtureTools, campaign_type, compare

DAYS = [(date(2026, 11, 23) + timedelta(days=index)).isoformat() for index in range(14)]


def stats(cost, conversions, clicks=100, impressions=1000):
    return dict(cost=cost, conversions=conversions, clicks=clicks, impressions=impressions)


def write_client(root, client_id, campaigns, *, ga4=True, timezone="UTC", changes=()):
    """campaigns: (campaign_id, name, type, day_index -> stats or None)."""
    folder = root / client_id
    folder.mkdir(parents=True)
    meta = dict(client_id=client_id, google_ads_customer_id="ads-1", ga4_property="ga4-1",
                currency="USD", timezone=timezone, data_start=DAYS[0], data_end=DAYS[-1])
    (folder / "meta.json").write_text(json.dumps(meta))
    campaign_rows = [dict(row_id=f"{cid}-{index}", date=day, campaign_id=cid, campaign_type=kind,
                          campaign_name=name, device="MOBILE", **values)
                     for cid, name, kind, daily in campaigns
                     for index, day in enumerate(DAYS) if (values := daily(index)) is not None]
    ga4_rows = [dict(row_id=f"ga-{index}", date=day, session_source="google", session_medium="cpc",
                     sessions=10, key_event_conversions=2, purchase_revenue=40)
                for index, day in enumerate(DAYS)] if ga4 else []
    rows = dict(campaign=campaign_rows, source_medium=ga4_rows, changes=list(changes))
    for dataset, name in FILES.items():
        (folder / (name + ".json")).write_text(json.dumps(dict(meta, rows=rows.get(dataset, []))))


def weekly(baseline, current):
    return lambda index: baseline if index < 7 else current


CASES = {
    # client: (campaigns, current CPA, baseline CPA)
    "new-and-paused": ([(1, "Brand", "SEARCH", weekly(stats(100, 10), stats(100, 10))),
                        (2, "Launched", "SEARCH", weekly(None, stats(50, 1))),
                        (3, "Paused", "SEARCH", weekly(stats(30, 3), None))], 150 / 11, 130 / 13),
    "fractional": ([(1, "A", "SEARCH", weekly(stats(10, 1.25), stats(10, 0.5)))], 20, 8),
    "string-ids": ([("9001", "A", "SEARCH", weekly(stats(10, 2), stats(10, 1))),
                    ("9002", "B", "SEARCH", weekly(stats(5, 1), stats(5, 1)))], 7.5, 5),
    "cpa-fell": ([(1, "A", "SEARCH", weekly(stats(10, 1), stats(10, 4)))], 2.5, 10),
    "pmax-excluded": ([(1, "S", "SEARCH", weekly(stats(10, 2), stats(10, 2))),
                       (2, "PMax", "PERFORMANCE_MAX", weekly(stats(10, 1), stats(500, 1)))], 5, 5),
    "title-case-type": ([(1, "A", "Search", weekly(stats(10, 2), stats(10, 1))),
                         (2, "PMax", "Performance Max", weekly(stats(10, 1), stats(500, 1)))], 10, 5),
}


@pytest.fixture(scope="module")
def http(tmp_path_factory):
    root = tmp_path_factory.mktemp("edges") / "fixtures"
    for client_id, (campaigns, *_ ) in CASES.items():
        write_client(root, client_id, campaigns)
    write_client(root, "zero-baseline", [(1, "A", "SEARCH", weekly(stats(10, 0), stats(10, 2)))])
    write_client(root, "zero-both", [(1, "A", "SEARCH", weekly(stats(10, 0), stats(10, 0)))])
    write_client(root, "no-ga4", [(1, "A", "SEARCH", weekly(stats(10, 2), stats(10, 1)))], ga4=False)
    with TestClient(create_app(root, tmp_path_factory.mktemp("db") / "chat.db")) as client:
        yield client


def final_answer(http, client_id):
    response = http.post("/chat", json=dict(client_id=client_id, session_id="edge-" + client_id,
                                            message="Why did Search CPA rise last week?", model="offline"))
    events = [json.loads(line) for line in response.iter_lines() if line]
    assert events[-1]["type"] == "final", events[-1]
    return events[-1]


@pytest.mark.parametrize("client_id", CASES)
def test_cpa_is_exact_for_unusual_but_valid_data(http, client_id):
    _, current, baseline = CASES[client_id]
    figures = final_answer(http, client_id)["comparison"]["figures"]
    assert figures["current"]["cpa"] == pytest.approx(current)
    assert figures["baseline"]["cpa"] == pytest.approx(baseline)
    assert figures["delta"] == pytest.approx(current - baseline)
    assert figures["remainder"] == pytest.approx(0, abs=1e-9)


def test_campaigns_in_one_week_only_still_contribute(http):
    contributions = final_answer(http, "new-and-paused")["comparison"]["figures"]["contributions"]
    assert {item["name"] for item in contributions} == {"Brand", "Launched", "Paused"}


def test_fall_is_reported_as_a_fall(http):
    assert "fell" in final_answer(http, "cpa-fell")["summary"]["headline"]


def test_title_case_types_do_not_look_like_missing_days(http):
    final = final_answer(http, "title-case-type")
    assert "missing" not in final["text"].lower().split("causes checked")[0]


@pytest.mark.parametrize("client_id, week", [("zero-baseline", "The baseline week"), ("zero-both", "Both weeks")])
def test_zero_conversions_are_explained_in_plain_words(http, client_id, week):
    final = final_answer(http, client_id)
    assert final["comparison"]["figures"]["delta"] is None
    for text in (final["text"], final["summary"]["detail"]):
        assert f"{week} recorded 0 Search conversions" in text
        assert "[[" not in text and "USD unavailable" not in text


def test_answers_without_ga4_rows(http):
    final = final_answer(http, "no-ga4")
    assert final["comparison"]["figures"]["current"]["cpa"] == 10


@pytest.mark.parametrize("raw, canonical", [("SEARCH", "SEARCH"), ("Search", "SEARCH"), (" search ", "SEARCH"),
                                            ("Performance Max", "PERFORMANCE_MAX"), ("display", "DISPLAY")])
def test_campaign_type_canonical_form(raw, canonical):
    assert campaign_type(raw) == canonical


def test_contributions_always_add_up_to_the_cpa_change():
    """Random campaigns, launches, pauses and fractional counts: the attribution must stay exact."""
    rng = random.Random(20261211)
    periods = [(DAYS[0], DAYS[6]), (DAYS[7], DAYS[13])]
    for _ in range(300):
        weeks = [[], []]
        for cid in range(rng.randint(1, 12)):
            active = rng.choice([(0, 1), (0,), (1,), (0, 1), (0, 1)])
            for week in active:
                for index in range(7):
                    weeks[week].append(dict(row_id=f"{cid}-{week}-{index}", date=DAYS[week * 7 + index],
                                            campaign_id=cid, campaign_name=f"C{cid}", device="MOBILE",
                                            **stats(round(rng.uniform(0, 900), 2),
                                                    rng.choice([0, 1, 2.5, rng.randint(0, 40)]),
                                                    rng.randint(0, 500), rng.randint(0, 9000))))
        for week, period in enumerate(periods):  # Keep every date covered so CPA is defined.
            seen = {row["date"] for row in weeks[week]}
            weeks[week] += [dict(row_id=f"pad-{day}", date=day, campaign_id="pad", campaign_name="Pad", device="MOBILE",
                                 **stats(1, 1)) for day in DAYS[week * 7:week * 7 + 7] if day not in seen]
        figures = compare(weeks[0], weeks[1], periods)
        old, new = figures["baseline"], figures["current"]
        if figures["delta"] is None:
            assert not old["conversions"] or not new["conversions"]
            continue
        assert old["cpa"] == pytest.approx(old["cost"] / old["conversions"])
        assert new["cpa"] == pytest.approx(new["cost"] / new["conversions"])
        assert figures["delta"] == pytest.approx(new["cpa"] - old["cpa"])
        assert sum(item["contribution"] for item in figures["contributions"]) == pytest.approx(figures["delta"])
        assert abs(figures["remainder"]) < 1e-6


def test_fixture_check_reports_what_the_app_will_do(tmp_path):
    write_client(tmp_path, "ready", CASES["title-case-type"][0])
    write_client(tmp_path, "zero", [(1, "A", "SEARCH", weekly(stats(10, 0), stats(10, 2)))], ga4=False)
    tools = FixtureTools(tmp_path)
    report = "\n".join(check(tools, "ready"))
    assert "PERFORMANCE_MAX ×14, SEARCH ×14" in report and "Warning" not in report
    assert "Last week: 2026-11-30 to 2026-12-06 vs 2026-11-23 to 2026-11-29" in report
    report = "\n".join(check(tools, "zero"))
    assert "baseline week has 0 Search conversions" in report and "no GA4 cross-check" in report


def test_missing_data_is_reported_as_missing_not_refused(tmp_path):
    def first_event(root, client_id):
        with TestClient(create_app(root, tmp_path / f"{root.name}.db")) as client:
            response = client.post("/chat", json=dict(client_id=client_id, session_id="s", message="Search CPA?",
                                                      model="offline"))
            return response.status_code, json.loads(response.text.splitlines()[0])

    empty = tmp_path / "empty"
    empty.mkdir()
    status, event = first_event(empty, "acme")
    assert (status, event["type"]) == (404, "error") and "Set FIXTURES_DIR" in event["text"]
    root = tmp_path / "fixtures"
    write_client(root, "acme", CASES["fractional"][0])
    status, event = first_event(root, "acem")
    assert (status, event["type"]) == (404, "error") and "“acem”" in event["text"]
    for hostile in ("../acme", "ACME"):  # Traversal, and a case variant on case-sensitive disks, stay refused.
        status, event = first_event(root, hostile)
        assert (status, event["type"]) == (403, "refused")


@pytest.mark.parametrize("client_id, expected", [
    ("cpa-fell", "Search cost per conversion fell 75%, from USD 10.00 to USD 2.50. Most of the drop came from A: "
                 "spend flat, conversions up 300%. No bidding, budget, keyword or URL edits were made"),
    ("title-case-type", "rose 100%, from USD 5.00 to USD 10.00. Most of the rise came from A: spend flat, "
                        "conversions down 50%."),
    ("new-and-paused", "Most of the rise came from Launched: a campaign that started this week."),
    ("pmax-excluded", "Search cost per conversion was steady: USD 5.00, against USD 5.00 the week before"),
    ("zero-baseline", "We can't give a reliable cost-per-conversion comparison yet: the baseline week recorded "
                      "0 Search conversions."),
])
def test_client_message_says_what_happened_in_plain_words(http, client_id, expected):
    final = final_answer(http, client_id)
    assert expected in final["summary"]["takeaway"]
    assert expected in final["text"].split("**What to tell the client**")[1]
