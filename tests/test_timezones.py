"""Edits are logged in UTC but belong to the client's local day, and so to the right week."""
import json

import pytest
from fastapi.testclient import TestClient

from app import create_app
from test_raw_data_edges import stats, weekly, write_client


def edit(event_id, timestamp, change_type="BUDGET_UPDATED", resource_type="CAMPAIGN_BUDGET"):
    return dict(change_event_id=event_id, timestamp_utc=timestamp, user_email="ops@agency.example",
                resource_type=resource_type, resource_name="Search - Brand", change_type=change_type,
                old_value="100", new_value="150")


# Weeks: baseline Nov 23-29, current Nov 30-Dec 6 (local days).
NEW_YORK = [  # UTC-5 in late November
    edit("sun-late", "2026-11-30T03:30:00Z"),   # Sun Nov 29, 22:30 local: baseline week
    edit("mon-early", "2026-11-30T05:30:00Z"),  # Mon Nov 30, 00:30 local: current week
    edit("last-sun", "2026-12-07T04:00:00Z"),   # Sun Dec 6, 23:00 local: still current week
    edit("before", "2026-11-23T04:30:00Z"),     # Sun Nov 22, 23:30 local: before the baseline
]
KOLKATA = [  # UTC+5:30
    edit("ist-mon", "2026-11-29T19:00:00Z"),    # Mon Nov 30, 00:30 local: current week
    edit("ist-sun", "2026-11-29T18:00:00Z"),    # Sun Nov 29, 23:30 local: baseline week
]


@pytest.fixture(scope="module")
def http(tmp_path_factory):
    root = tmp_path_factory.mktemp("tz") / "fixtures"
    campaigns = [(1, "Search - Brand", "SEARCH", weekly(stats(100, 10), stats(120, 8)))]
    write_client(root, "nyc", campaigns, timezone="America/New_York", changes=NEW_YORK)
    write_client(root, "ist", campaigns, timezone="Asia/Kolkata", changes=KOLKATA)
    with TestClient(create_app(root, tmp_path_factory.mktemp("db") / "chat.db")) as client:
        yield client


def ask(http, client_id, message, session, **extra):
    response = http.post("/chat", json=dict(client_id=client_id, session_id=session, message=message,
                                            model="offline", **extra))
    final = [json.loads(line) for line in response.iter_lines() if line][-1]
    assert final["type"] == "final", final
    return final


@pytest.mark.parametrize("client_id, event_id, day", [
    ("nyc", "sun-late", "2026-11-29"), ("nyc", "mon-early", "2026-11-30"), ("nyc", "last-sun", "2026-12-06"),
    ("ist", "ist-mon", "2026-11-30"), ("ist", "ist-sun", "2026-11-29"),
])
def test_an_edit_is_dated_on_the_clients_local_day(http, client_id, event_id, day):
    final = ask(http, client_id, "Test this explanation", f"{client_id}-{event_id}", event_id=event_id)
    assert final["review"]["event_day"] == day


@pytest.mark.parametrize("client_id, expected", [("nyc", {"sun-late", "mon-early", "last-sun"}),
                                                 ("ist", {"ist-mon", "ist-sun"})])
def test_the_timeline_holds_only_edits_inside_the_two_local_weeks(http, client_id, expected):
    final = ask(http, client_id, "Why did Search CPA rise last week?", f"{client_id}-timeline")
    assert {event["change_event_id"] for event in final["timeline"]} == expected


@pytest.mark.parametrize("client_id, event_id", [("nyc", "mon-early"), ("ist", "ist-mon")])
def test_a_named_weekday_finds_the_edit_made_that_local_day(http, client_id, event_id):
    final = ask(http, client_id, "Was it Monday's budget change?", f"{client_id}-monday")
    assert final["review"]["event"]["change_event_id"] == event_id
