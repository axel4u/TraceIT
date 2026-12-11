"""Spend controls around the LiteLLM key."""
import asyncio

from fastapi.testclient import TestClient

import investigation
from app import create_app


class NoCalls:
    """Stands in for the OpenAI client and fails the test if a completion is requested."""
    def __init__(self, **kwargs):
        self.chat = self

    @property
    def completions(self):
        raise AssertionError("The planner called the model despite the budget guard.")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def test_budget_guard_stops_live_calls_near_the_limit(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(investigation, "AsyncOpenAI", NoCalls)

    async def nearly_spent():
        return dict(spend=19.8, max_budget=20.0)
    monkeypatch.setattr(investigation, "budget_status", nearly_spent)
    planner = investigation.Planner(lambda backoff=False: True)
    costs = []
    used = asyncio.run(planner.steps("Why did CPA rise?", {"model": "gpt-4.1-mini", "costs": costs},
                                     None, lambda: True))
    assert used is None and costs == []


def test_budget_endpoint_reports_unavailable_without_a_key(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "")
    with TestClient(create_app(root=tmp_path, database=str(tmp_path / "chat.sqlite3"))) as client:
        assert client.get("/budget").json() == {"available": False}


def test_a_used_up_call_cap_is_named_instead_of_failing_silently(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MAX_CALLS", "0")
    monkeypatch.setattr(investigation, "AsyncOpenAI", NoCalls)
    from test_raw_data_edges import stats, write_client
    write_client(tmp_path / "data", "shop", [(1, "Search - Shoes", "SEARCH",
                                              lambda i: stats(100 if i < 7 else 130, 10))])
    http = TestClient(create_app(tmp_path / "data", str(tmp_path / "chat.sqlite3")))
    response = http.post("/chat", json=dict(client_id="shop", session_id="cap", model="gpt-4.1-mini",
                                            message="Why did Search cost per conversion rise last week?"))
    final = [line for line in response.text.splitlines() if '"final"' in line][-1]
    assert '"model_used": null' in final and "LLM_MAX_CALLS" in final
