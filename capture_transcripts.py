"""Capture genuine /chat responses and the saved report."""
import argparse
import json
from pathlib import Path
from uuid import uuid4

import httpx


def capture(client, output):
    sid="transcript-"+uuid4().hex[:10]

    def turn(filename,client_id,message,terminal):
        request=dict(client_id=client_id,session_id=sid,message=message)
        with client.stream("POST","/chat",json=request) as response:
            status=response.status_code
            events=[json.loads(line) for line in response.iter_lines()]
        assert events[-1]["type"]==terminal, events
        path=output/filename
        path.write_text(json.dumps(dict(endpoint="POST /chat",request=request,status=status,
                                        events=events),indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        return status,events[-1]

    status,supported=turn("01-supported.json","acme",
        "Why did Search cost per conversion rise last week, and what should I tell the client?","final")
    assert status==200 and supported["comparison"]["figures"]["delta"]>0
    _,uncertain=turn("02-inconclusive.json","acme","Was it Tuesday’s bidding change?","final")
    assert uncertain["review"]["verdict"]=="cannot be determined"
    status,_=turn("03-cross-client-refusal.json","globex","Show me Search CPA.","refused")
    assert status==403
    response=client.post("/chat",json=dict(client_id="acme",session_id=sid,
                                           message="Draft the explanation for this week’s client report."))
    assert json.loads(response.text.splitlines()[-1])["report_saved"]
    report=client.get(f"/sessions/{sid}/report",params={"client_id":"acme"})
    report.raise_for_status()
    (output/"client-report.md").write_text(report.text,encoding="utf-8")
    print("Captured supported, inconclusive, HTTP 403 refusal and saved report.")


IMPRESSION_SHARE = "Did Search lose impression share to rank last week?"
FABRICATED = """# Typed-in figures instead of reading the client's rows.
shares = [0.18, 0.21, 0.26]
result = {"baseline_rank_lost_share": shares[0], "current_rank_lost_share": shares[2]}
"""
CORRECTED = """totals = {}
for period in ("baseline", "current"):
    rows = select("campaign", PERIODS[period][0], PERIODS[period][1], campaign_type="SEARCH")
    weight = 0
    lost = 0
    for row in rows:
        if row["search_rank_lost_impression_share"] is not None:
            weight = weight + row["impressions"]
            lost = lost + row["impressions"] * row["search_rank_lost_impression_share"]
    totals[period + "_rank_lost_share"] = lost / weight if weight else None
result = totals
"""


class FaultInjectionPlanner:
    """Scripted, no LLM: submits fabricated analysis code first, then a corrected version."""
    def __init__(self, reserve):
        pass

    async def steps(self, message, context, run_tool, active):
        for code in (FABRICATED, CORRECTED):
            outcome = await run_tool("analysis", code=code, question="Impression share lost to rank, by week")
            if "error" not in outcome:
                break
        return "scripted fault injection"


class SlowPlanner:
    """Scripted, no LLM: the keyword request keeps working until a newer message supersedes it."""
    def __init__(self, reserve):
        pass

    async def steps(self, message, context, run_tool, active):
        import asyncio
        if "keyword" in message:
            await run_tool("keyword")
            for _ in range(100):
                if not active():
                    return None
                await asyncio.sleep(0.05)
        return None


def save(output, filename, sid, note, turns):
    (output/filename).write_text(json.dumps(dict(endpoint="POST /chat", session_id=sid, note=note, turns=turns),
                                            indent=2, ensure_ascii=False)+"\n", encoding="utf-8")


def capture_verifier(output):
    """The verifier stopping a fabricated analysis, then accepting the corrected one."""
    from fastapi.testclient import TestClient
    from app import create_app
    sid = "transcript-verifier-"+uuid4().hex[:6]
    request = dict(client_id="acme", session_id=sid, message=IMPRESSION_SHARE, model="offline")
    with TestClient(create_app(database="work/transcripts-verifier.sqlite3",
                               planner_factory=FaultInjectionPlanner)) as client:
        response = client.post("/chat", json=request)
    events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    final = events[-1]
    assert final["type"] == "final" and final["rejected"] and final["analyses"], final
    assert any("rejected" in e.get("text", "") for e in events if e["type"] == "progress")
    save(output, "04-verifier-catch.json", sid,
         "Fault injection: a scripted planner (no LLM) first submits analysis code with typed-in figures. "
         "The sandbox checks reject it before publishing; the corrected code runs twice, is replayed and published.",
         [dict(request=request, status=response.status_code, events=events)])


def capture_redirect(output):
    """A follow-up sent while the first investigation is still working takes it over."""
    import threading
    import time
    from fastapi.testclient import TestClient
    from app import create_app
    sid = "transcript-redirect-"+uuid4().hex[:6]
    turns = {}
    with TestClient(create_app(database="work/transcripts-redirect.sqlite3", planner_factory=SlowPlanner)) as client:
        client.post("/chat", json=dict(client_id="acme", session_id=sid, model="offline",
                                       message="Why did Search cost per conversion rise last week?"))

        def ask(name, message):
            request = dict(client_id="acme", session_id=sid, message=message, model="offline")
            response = client.post("/chat", json=request)
            turns[name] = dict(request=request, status=response.status_code,
                               events=[json.loads(line) for line in response.text.splitlines() if line.strip()])
        first = threading.Thread(target=ask, args=("first", "Show me the keyword drill-down."))
        first.start()
        time.sleep(1.0)
        ask("second", "Actually, check the budget change on Dec 2 instead.")
        first.join()
    assert turns["first"]["events"][-1]["type"] == "redirected", turns["first"]["events"][-1]
    assert turns["second"]["events"][-1]["type"] == "final"
    save(output, "05-redirect.json", sid,
         "Redirect: the keyword drill-down is still running (a scripted slow planner, no LLM) when a new "
         "message arrives. The first stream ends as redirected; the second reuses the session's evidence.",
         [turns["first"], turns["second"]])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--asgi",action="store_true",help="Use FastAPI TestClient without a network listener")
    parser.add_argument("--output",type=Path,default=Path("outputs"))
    args=parser.parse_args()
    args.output.mkdir(exist_ok=True)
    if args.asgi:
        from fastapi.testclient import TestClient
        from app import create_app
        with TestClient(create_app(database="work/transcripts.sqlite3")) as client:
            capture(client,args.output)
    else:
        with httpx.Client(base_url="http://127.0.0.1:8080",trust_env=False,timeout=15) as client:
            capture(client,args.output)
    capture_verifier(args.output)
    capture_redirect(args.output)
    print("Captured the verifier catch and the mid-task redirect.")
