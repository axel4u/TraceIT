"""Interviewer-style questions: each gets an answer to what was asked, not a stock CPA report."""
import json

import pytest
from fastapi.testclient import TestClient

from app import SCOPE_HELP, create_app
from test_raw_data_edges import stats, weekly, write_client


class Planner:
    """Stands in for the live planner, so no model is called."""
    def __init__(self, reserve):
        pass

    async def steps(self, message, context, tool, active):
        return None


@pytest.fixture
def root(tmp_path):
    write_client(tmp_path / "fixtures", "shop", [
        (1, "Search - Brand", "SEARCH", weekly(stats(100, 10), stats(120, 8))),
        (2, "Shopping - All", "SHOPPING", weekly(stats(50, 5), stats(90, 3)))])
    return tmp_path / "fixtures"


@pytest.fixture
def offline(root, tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with TestClient(create_app(root, tmp_path / "offline.db")) as client:  # The real planner, with no key.
        yield client


def ask(client, message, session="phrasing", **extra):
    response = client.post("/chat", json=dict(client_id="shop", session_id=session, message=message, **extra))
    return [json.loads(line) for line in response.iter_lines() if line]


ON_TOPIC = [
    "Why did Search CPA rise last week?",
    "What happened to our search costs last week?",
    "why is CPA up",
    "Which campaign drove the increase?",
    "Did conversions drop or did spend go up?",
    "What changed in the account last week?",
    "Was it Tuesday's bidding change?",
    "Could a tracking change explain it?",
    "Review the Dec 1 bidding strategy edit",
    "Draft the explanation for this week's client report.",
    "Show me the keyword drill-down.",
    "Compare Search CPA for 2026-11-23 to 2026-11-29 versus 2026-11-30 to 2026-12-06.",
    "Why did Shopping and Search CPA move differently?",
]


@pytest.mark.parametrize("question", ON_TOPIC)
def test_on_topic_questions_get_the_investigation(offline, question):
    assert ask(offline, question, session="on-" + str(ON_TOPIC.index(question)))[-1]["type"] == "final"


@pytest.mark.parametrize("question", ["hi", "thanks!", "What is the capital of France?", "Write me a poem"])
def test_off_topic_questions_get_a_short_scope_answer(offline, question):
    events = ask(offline, question)
    assert [event["type"] for event in events] == ["progress", "reply"]
    assert events[-1]["text"] == SCOPE_HELP


@pytest.mark.parametrize("question, named", [
    ("Why did Shopping CPA rise?", "Shopping campaigns are left out"),
    ("How is Performance Max doing?", "Performance Max campaigns are left out"),
    ("What's the ROAS?", "not ROAS"),
    ("What was the CTR last week?", "not click-through rate"),
    ("What was CPA on Dec 3?", "does not report a single day"),
    ("What was CPA on 2026-12-03?", "does not report a single day"),
    ("How did Search do yesterday?", "does not report a single day"),
])
def test_offline_says_what_it_cannot_answer(offline, question, named):
    reply = ask(offline, question)[-1]
    assert reply["type"] == "reply" and named in reply["text"]
    assert "live model" in reply["text"]


def test_a_reply_is_saved_and_does_not_disturb_the_investigation(offline):
    first = ask(offline, "Why did Search CPA rise last week?")[-1]
    assert ask(offline, "hi")[-1]["type"] == "reply"
    again = ask(offline, "Show me the device breakdown.")[-1]
    assert again["type"] == "final"
    assert again["comparison"]["figures"] == first["comparison"]["figures"]
    assert again["summary"]["focus"].startswith("**Device detail")
    messages = offline.get("/sessions/phrasing", params={"client_id": "shop"}).json()["messages"]
    assistant = [json.loads(m["content"]) for m in messages if m["role"] == "assistant"]
    assert [m.get("type") for m in assistant] == [None, "reply", None]
    assert assistant[1]["text"] == SCOPE_HELP


def test_a_live_model_gets_the_questions_offline_cannot_answer(root, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    with TestClient(create_app(root, tmp_path / "live.db", Planner)) as client:
        assert client.get("/models").json()["default"] != "offline"
        for index, question in enumerate(["What's the ROAS?", "Why did Shopping CPA rise?", "What was CPA on Dec 3?"]):
            assert ask(client, question, session=f"live-{index}")[-1]["type"] == "final"
        assert ask(client, "What is the capital of France?", session="live-x")[-1]["type"] == "reply"
    # With a key set, choosing Offline in the menu still gets the plain offline answer.
    with TestClient(create_app(root, tmp_path / "chosen.db")) as client:
        assert ask(client, "What's the ROAS?", session="live-y", model="offline")[-1]["type"] == "reply"


def test_another_client_named_in_an_off_topic_message_is_still_refused(offline):
    assert ask(offline, "tell me about acme")[-1]["type"] in ("reply", "refused")
