"""Findings that depend on the data, not the question: tracking edits, absent edits, flat weeks.

Expected values are read from the fixtures at runtime, so no interview data is written into this file.
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import create_app
from investigation import is_measurement_edit

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
requires_fixtures = pytest.mark.skipif(
    not all((FIXTURES / f"{c}/meta.json").is_file() for c in ("acme", "globex", "initech")),
    reason="Add the fixtures from the private interview package.")


def ask(client, client_id, session, message):
    response = client.post("/chat", json=dict(client_id=client_id, session_id=session, message=message, model="offline"))
    final = json.loads(response.text.splitlines()[-1])
    assert final["type"] == "final", final
    return final


def tracking_edits(final):
    return [event for event in final["timeline"] if is_measurement_edit(event)]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with TestClient(create_app(root=FIXTURES, database=str(tmp_path_factory.mktemp("db") / "chat.sqlite3"))) as http:
        yield http


@requires_fixtures
def test_tracking_edit_in_the_window_is_flagged_with_its_overlap(client):
    final = ask(client, "globex", "find-1", "Why did Search cost per conversion rise last week?")
    edits = tracking_edits(final)
    assert edits, "globex is expected to carry a tracking edit in the compared weeks"
    edit = edits[0]
    assert "**Tracking change inside the comparison — supported.**" in final["text"]
    assert f"{edit['old_value']} → {edit['new_value']}" in final["text"]
    assert "Overlapping edits in the same week" in final["text"]
    assert "not measured the same way" in final["summary"]["takeaway"]


@requires_fixtures
def test_tracking_edit_review_agrees_with_the_answer(client):
    final = ask(client, "globex", "find-2", "Could a conversion counting change explain it?")
    assert is_measurement_edit(final["review"]["event"])
    assert final["review"]["verdict"] == "supported"


@requires_fixtures
def test_an_edit_that_did_not_happen_is_answered_directly(client):
    final = ask(client, "globex", "find-3", "Was it Tuesday's bidding change?")
    assert final["review"] is None
    assert "No bidding change recorded on Tuesday" in final["text"]
    assert "ruled out as a cause" in final["summary"]["detail"]


@requires_fixtures
def test_a_wrong_direction_is_corrected_before_the_finding(client):
    final = ask(client, "acme", "find-wrong-way", "Why did Search CPA fall last week?")
    assert final["comparison"]["figures"]["percent"] > 5
    premise = final["summary"]["premise"]
    assert premise.startswith("**Premise check:** Search CPA rose") and "it did not fall" in premise
    assert "Search - Generic" in final["summary"]["detail"]  # the finding itself is still shown in full


@requires_fixtures
def test_a_flat_week_corrects_the_premise(client):
    final = ask(client, "initech", "find-4", "Why did Search cost per conversion rise last week?")
    assert abs(final["comparison"]["figures"]["percent"]) < 5
    assert "**Premise check:** Search CPA" in final["text"]
    assert "no material change to explain" in final["summary"]["takeaway"]
    drill = ask(client, "initech", "find-4", "Show me the keyword drill-down.")
    assert "Premise check" not in drill["text"]  # "drill-down" is not "went down"


@requires_fixtures
def test_evidence_ids_differ_between_clients(client):
    ids = [set(ask(client, c, f"find-5-{c}", "Search CPA last week?")["comparison"]["source_ids"])
           for c in ("acme", "globex")]
    assert not ids[0] & ids[1]
