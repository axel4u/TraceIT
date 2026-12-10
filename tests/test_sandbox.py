"""Sandboxed analysis: unanticipated questions, isolation from other clients, verification."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import sandbox
from app import create_app
from investigation import Investigation
from metrics import FixtureTools
from sandbox import AnalysisError, check_code, check_selections, execute, run_verified

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
requires_interview_data = pytest.mark.skipif(
    not all((FIXTURES / client / "meta.json").is_file() for client in ("acme", "globex")),
    reason="Add the fixtures from the private interview package.",
)

IMPRESSION_SHARE = """
out = []
for name, (start, end) in sorted(PERIODS.items()):
    rows = select('campaign', start, end, campaign_type='SEARCH')
    impressions = sum(r['impressions'] for r in rows)
    lost = sum(r['search_rank_lost_impression_share'] * r['impressions'] for r in rows)
    out.append({'period': name, 'impressions': impressions,
                'rank_lost_share': lost / impressions})
result = out
"""

HOSTILE = {
    "file read": "result = {'x': open('../globex/meta.json').read()}",
    "os import": "import os\nresult = {'x': os.listdir('..')}",
    "dunder escape": "result = {'n': len(().__class__.__base__.__subclasses__())}",
    "dynamic attribute": "result = {'x': getattr(select, '__globals__')}",
    "format escape": "result = {'x': '{0.__globals__}'.format(select)}",
    "foreign filter": "rows = select('campaign', client_id='globex')\nresult = {'n': len(rows)}",
    "foreign dataset": "rows = select('../globex/ads_campaign_daily')\nresult = {'n': len(rows)}",
}


def scripted(messages):
    """A planner stub that sends fixed code to run_analysis and records tool output."""
    outputs = []

    class Planner:
        def __init__(self, reserve):
            pass

        async def steps(self, message, context, tool, active):
            for code in messages.get(message, []):
                outputs.append(await tool("analysis", code=code, question=message))

    return Planner, outputs


def post(client, message, client_id="acme", session_id="analysis"):
    with client.stream("POST", "/chat", json=dict(message=message, client_id=client_id,
                                                 session_id=session_id)) as response:
        return response.status_code, [json.loads(line) for line in response.iter_lines()]


def expected_rank_lost():
    rows = json.loads((FIXTURES / "acme/ads_campaign_daily.json").read_text())["rows"]
    out = {}
    for name, (start, end) in {"baseline": ("2026-11-23", "2026-11-29"),
                               "current": ("2026-11-30", "2026-12-06")}.items():
        chosen = [r for r in rows if start <= r["date"] <= end and r["campaign_type"] == "SEARCH"]
        impressions = sum(r["impressions"] for r in chosen)
        out[name] = (impressions, sum(r["search_rank_lost_impression_share"] * r["impressions"]
                                      for r in chosen) / impressions, [r["row_id"] for r in chosen])
    return out


@requires_interview_data
def test_unanticipated_question_runs_in_sandbox_with_traceable_output(tmp_path):
    question = "Did Search lose impression share to rank last week?"
    planner, outputs = scripted({question: [IMPRESSION_SHARE]})
    client = TestClient(create_app(FIXTURES, tmp_path / "test.db", planner))
    status, events = post(client, question)
    assert status == 200 and events[-1]["type"] == "final", events[-1]
    assert any(e["type"] == "progress" and "sandboxed" in e["text"] for e in events)
    final = events[-1]
    analysis = final["analyses"][0]
    expected = expected_rank_lost()
    for row in analysis["result"]:
        impressions, share, _ = expected[row["period"]]
        assert row["impressions"] == impressions
        assert row["rank_lost_share"] == pytest.approx(share, abs=1e-12)
    key = analysis["source"]
    assert "**Custom analysis (sandboxed code)**" in final["text"] and f"[{key}]" in final["text"]
    assert final["summary"]["focus"].startswith("**Custom analysis")
    evidence = client.get(f"/sessions/analysis/evidence/{key}?client_id=acme").json()
    assert evidence["query"]["code"] == IMPRESSION_SHARE
    assert evidence["query"]["client_id"] == "acme"
    selections = evidence["query"]["selections"]
    assert [s["filters"] for s in selections] == [{"campaign_type": "SEARCH"}] * 2
    cited = [row["row_id"] for row in evidence["rows"]]
    assert cited == expected["baseline"][2] + expected["current"][2]
    assert client.get(f"/sessions/analysis/evidence/{key}?client_id=globex").status_code == 403
    # A follow-up reuses the saved analysis instead of re-running it.
    _, again = post(client, question)
    assert again[-1]["activity"][key] == "Reused session evidence"
    _, report = post(client, "Draft the explanation for this week's client report.")
    assert report[-1]["report_saved"]


@requires_interview_data
def test_generated_code_cannot_reach_another_client(tmp_path):
    planner, outputs = scripted({"Run custom checks": list(HOSTILE.values())})
    client = TestClient(create_app(FIXTURES, tmp_path / "test.db", planner))
    _, events = post(client, "Run custom checks")
    assert events[-1]["type"] == "final"
    assert all("error" in output for output in outputs), outputs
    assert events[-1]["analyses"] == []
    assert "globex" not in json.dumps(events).lower()


@requires_interview_data
def test_sandbox_inputs_hold_only_the_bound_client():
    tools = FixtureTools(FIXTURES)
    run = Investigation(tools, tools.bind("acme"), {}, "custom")
    payload = json.dumps(run.analysis_inputs())
    globex = tools.bind("globex")
    assert "globex" not in payload.lower() and "initech" not in payload.lower()
    assert globex.google_ads_customer_id not in payload and globex.ga4_property not in payload
    ids = [row.get("row_id", row.get("change_event_id"))
           for item in run.analysis_inputs().values() for row in item["rows"]]
    assert ids and all(i.startswith("acme-") for i in ids)
    # Every input row came through the scoped tool; a forged scope never reaches a file.
    with pytest.raises(PermissionError):
        tools.query(tools.bind("acme"), client_id="globex", google_ads_customer_id="x",
                    ga4_property="y", dataset="campaign", start="2026-11-23", end="2026-11-29")


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_static_checks_or_scoped_helpers_reject_hostile_code(name):
    data = {"campaign": dict(file="ads_campaign_daily.json", date_field="date", id_field="row_id",
                             rows=[{"row_id": "acme-1", "date": "2026-11-30", "cost": 1.0}])}
    with pytest.raises(AnalysisError):
        execute(HOSTILE[name], data, {}, "USD", "UTC")


ESCAPES = {
    "read another client file": f"f = open({str(FIXTURES / 'globex' / 'meta.json')!r})\nresult = {{'x': f.read()}}",
    "open via helper globals": "b = select.__globals__['__builtins__']\nresult = {'x': b['open']('meta.json').read()}",
    "reach interpreter internals": """
for c in ().__class__.__base__.__subclasses__():
    try:
        g = c.__init__.__globals__
    except Exception:
        continue
    if 'sys' in g:
        result = {'x': str(g['sys'].modules['os'].listdir('..'))}
        break
""",
}


@pytest.mark.parametrize("name", sorted(ESCAPES))
def test_runtime_guard_blocks_escapes_even_without_static_checks(name):
    data = {"campaign": dict(file="ads_campaign_daily.json", date_field="date", id_field="row_id", rows=[])}
    with pytest.raises(AnalysisError) as caught:
        execute(ESCAPES[name], data, {}, "USD", "UTC", static_check=False)
    assert "Organic" not in str(caught.value) and "globex" not in str(caught.value).lower()


def test_limits(monkeypatch):
    data = {"campaign": dict(file="f", date_field="date", id_field="row_id", rows=[])}
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 1)
    with pytest.raises(AnalysisError, match="limit"):
        execute("while True:\n    pass", data, {}, "USD", "UTC")
    with pytest.raises(AnalysisError):
        execute("x = [0] * (10 ** 10)\nresult = {'n': len(x)}", data, {}, "USD", "UTC")
    with pytest.raises(AnalysisError, match="result"):
        execute("x = 1", data, {}, "USD", "UTC", require_data=False)
    with pytest.raises(AnalysisError, match="dict"):
        execute("result = 5", data, {}, "USD", "UTC", require_data=False)
    with pytest.raises(AnalysisError):
        check_code("x = 1\n" * 2000)


def test_verifier_catches_forged_sources_and_nondeterminism(monkeypatch):
    rows = [{"row_id": f"acme-{i}", "date": "2026-11-30", "device": d, "cost": float(i)}
            for i, d in enumerate(("MOBILE", "DESKTOP", "MOBILE"))]
    data = {"campaign": dict(file="f", date_field="date", id_field="row_id", rows=rows)}
    code = "rows = select('campaign', device='MOBILE')\nresult = {'cost': sum(r['cost'] for r in rows)}"
    output = run_verified(code, data, {}, "USD", "UTC")
    assert output["result"] == {"cost": 2.0}
    assert output["selections"][0]["row_ids"] == ["acme-0", "acme-2"]
    # Caught: a run whose logged sources claim rows the filters do not select.
    forged = [dict(output["selections"][0], row_ids=["acme-0", "acme-1"])]
    with pytest.raises(AnalysisError, match="source rows"):
        check_selections(data, forged)
    # Caught: two isolated runs that disagree.
    answers = iter([{"result": {"x": 1}, "selections": []}, {"result": {"x": 2}, "selections": []}])
    monkeypatch.setattr(sandbox, "execute", lambda *args, **kwargs: next(answers))
    with pytest.raises(AnalysisError, match="disagreed"):
        run_verified(code, data, {}, "USD", "UTC")


def test_datetime_parsing_works_inside_the_guard():
    data = {"campaign": dict(file="f", date_field="date", id_field="row_id", rows=[])}
    code = ("from datetime import datetime\n"
            "result = {'weekday': datetime.strptime('2026-12-01', '%Y-%m-%d').weekday()}")
    assert execute(code, data, {}, "USD", "UTC", require_data=False)["result"] == {"weekday": 1}


@requires_interview_data
def test_planner_repairs_failed_analysis_and_skips_repeat_checks(tmp_path, monkeypatch):
    """Live-run regression: the model repeated a check, then its first code failed in round 3."""
    import httpx
    import investigation
    from openai import AsyncOpenAI

    broken = "rows = select('campaign')\nresult = {'x': sum(r['search_rank_lost_impression_share'] for r in rows)}"
    fixed = IMPRESSION_SHARE
    script = [("inspect_metrics", {"dataset": "campaign"}), ("inspect_metrics", {"dataset": "campaign"}),
              ("run_analysis", {"question": "Rank-lost share", "code": broken}),
              ("run_analysis", {"question": "Rank-lost share", "code": fixed})]
    seen_tool_output, models = [], []

    async def transport(request):
        body = json.loads(request.content)
        models.append(body["model"])
        seen_tool_output.extend(m["content"] for m in body["messages"][-1:] if m["role"] == "tool")
        name, args = script[len([m for m in body["messages"] if m["role"] == "assistant"])]
        reply = {"role": "assistant", "tool_calls": [{"id": f"c{len(body['messages'])}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}}]}
        return httpx.Response(200, json={"id": "m", "object": "chat.completion", "created": 0, "model": "m",
                                         "choices": [{"index": 0, "message": reply, "finish_reason": "tool_calls"}]})

    monkeypatch.setattr(investigation, "AsyncOpenAI", lambda **options: AsyncOpenAI(
        **options, http_client=httpx.AsyncClient(transport=httpx.MockTransport(transport))))
    monkeypatch.setenv("LLM_API_KEY", "dummy")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.com/v1")
    client = TestClient(create_app(FIXTURES, tmp_path / "test.db"))
    _, events = post(client, "Did Search lose impression share to rank last week?")
    final = events[-1]
    assert final["type"] == "final" and len(final["analyses"]) == 1, final
    assert final["analyses"][0]["code"] == fixed
    assert any("already checked" in text for text in seen_tool_output)
    assert any("TypeError" in text for text in seen_tool_output)
    # Model per step: only the round after failed code goes to the stronger repair model.
    assert models == ["gpt-4.1-mini", "gpt-4.1-mini", "gpt-4.1-mini", "gpt-5.4"]
    assert [step["purpose"] for step in final["llm_steps"]] == ["plan", "plan", "plan", "repair"]
    assert final["model_used"] == "gpt-4.1-mini"


FABRICATED = {
    # Live-run regression: gpt-4.1-mini typed plausible rows into the code instead of calling select().
    "typed-in table": ("baseline = [{'share': 0.18, 'impressions': 48912}]\n"
                       "result = {'share': sum(d['share'] for d in baseline)}"),
    "no rows read": "result = {'share': 0.18}",
    "filters match nothing": "rows = select('campaign', device='TABLET')\nresult = {'share': 0.18}",
}


@pytest.mark.parametrize("name", sorted(FABRICATED))
def test_analysis_must_read_client_rows(name):
    rows = [{"row_id": "acme-1", "date": "2026-11-30", "device": "MOBILE", "cost": 1.0}]
    data = {"campaign": dict(file="f", date_field="date", id_field="row_id", rows=rows)}
    with pytest.raises(AnalysisError, match="select|client rows"):
        execute(FABRICATED[name], data, {}, "USD", "UTC")
