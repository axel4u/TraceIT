"""Stopping an investigation: the run ends, nothing from it is published, and the session stays usable."""
import asyncio
import json
import threading
import time

from fastapi.testclient import TestClient

from app import STOPPED, create_app
from test_raw_data_edges import stats, weekly, write_client


class SlowPlanner:
    """Holds the run open until it is no longer the active one, like a slow model call."""
    def __init__(self, reserve):
        pass

    async def steps(self, message, context, tool, active):
        for _ in range(100):
            if not active():
                return None
            await asyncio.sleep(0.05)


def ask(http, message, session="stop"):
    response = http.post("/chat", json=dict(client_id="shop", session_id=session, message=message, model="offline"))
    return [json.loads(line) for line in response.iter_lines() if line]


def test_stop_ends_the_run_without_saving_it(tmp_path):
    write_client(tmp_path / "fixtures", "shop", [(1, "Search - Brand", "SEARCH", weekly(stats(100, 10), stats(120, 8)))])
    with TestClient(create_app(tmp_path / "fixtures", tmp_path / "chat.db", SlowPlanner)) as http:
        result = {}
        worker = threading.Thread(target=lambda: result.update(events=ask(http, "Why did Search CPA rise?")))
        worker.start()
        time.sleep(0.5)
        stopped = http.post("/sessions/stop/stop", params={"client_id": "shop"})
        worker.join(timeout=10)
        assert stopped.json() == {"stopped": True}
        assert result["events"][-1]["type"] == "redirected"
        assert not any(event["type"] == "final" for event in result["events"])

        messages = http.get("/sessions/stop", params={"client_id": "shop"}).json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert json.loads(messages[1]["content"]) == dict(type="stopped", text=STOPPED)

        # Nothing is running now, so a second stop changes nothing; the session still answers.
        assert http.post("/sessions/stop/stop", params={"client_id": "shop"}).json() == {"stopped": False}
        assert http.post("/sessions/stop/stop", params={"client_id": "other"}).status_code == 403
        assert http.post("/sessions/missing/stop", params={"client_id": "shop"}).status_code == 404


def test_stop_after_an_answer_changes_nothing(tmp_path):
    write_client(tmp_path / "fixtures", "shop", [(1, "Search - Brand", "SEARCH", weekly(stats(100, 10), stats(120, 8)))])
    with TestClient(create_app(tmp_path / "fixtures", tmp_path / "chat.db")) as http:
        assert ask(http, "Why did Search CPA rise?")[-1]["type"] == "final"
        assert http.post("/sessions/stop/stop", params={"client_id": "shop"}).json() == {"stopped": False}
        assert ask(http, "Show me the device breakdown.")[-1]["type"] == "final"
