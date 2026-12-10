import re
import asyncio
import json
from pathlib import Path
import shutil

import httpx
import pytest
from fastapi.testclient import TestClient

from app import create_app
from metrics import FixtureTools, verify

ROOT=Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "tests/reference.json"
REF = json.loads(REFERENCE.read_text()) if REFERENCE.is_file() else {}
requires_interview_data = pytest.mark.skipif(
    not REFERENCE.is_file() or not (ROOT / "fixtures/acme/meta.json").is_file(),
    reason="Add the fixtures and tests/reference.json from the private interview package.",
)


class Stub:
    def __init__(self,reserve):
        pass

    async def steps(self,message,context,tool,active):
        if "keyword" in message:
            await tool("keyword")


def post(client, message, client_id="acme", session_id="sample", **extra):
    with client.stream("POST","/chat",json=dict(message=message,client_id=client_id,
                                               session_id=session_id,**extra)) as response:
        return response.status_code,[json.loads(line) for line in response.iter_lines()]


def service(tmp_path,root=ROOT/"fixtures",planner=Stub):
    return create_app(root,tmp_path/"test.db",planner)


@requires_interview_data
def test_reference_and_reuse(tmp_path):
    client=TestClient(service(tmp_path))
    status,events=post(client,"Why did Search cost per conversion rise last week?")
    assert status==200
    assert [e["type"] for e in events]==["progress","progress","final"]
    answer=events[-1]
    assert "**What to tell the client**" in answer["text"]
    brief=answer["summary"]
    assert "12.94" in brief["headline"] and "17.79" in brief["headline"]
    assert "2.79" in brief["detail"] and "Search - Generic" in brief["detail"]
    # Short enough to read at a glance; the takeaway is a complete message the client can be sent as is.
    # Citation chips like [4167f154a42b] are not words a reader reads, so they do not count.
    words = [w for field in ("headline","detail","takeaway") for w in brief[field].split()
             if not re.fullmatch(r"\[[0-9a-f]{12}\]", w)]
    assert len(words) < 80
    comparison=answer["comparison"]["figures"]
    assert comparison["baseline"]["cpa"]==pytest.approx(REF["baseline_cpa"])
    assert comparison["current"]["cpa"]==pytest.approx(REF["current_cpa"])
    assert sum(c["contribution"] for c in comparison["contributions"])==pytest.approx(comparison["delta"])
    for item in comparison["contributions"]:
        expected=REF["campaigns"][item["name"]]
        assert item["contribution"]==pytest.approx(expected["contribution"])
        assert item["row_ids"]==[expected["baseline_ids"],expected["current_ids"]]
    keys=answer["comparison"]["source_ids"]
    for key in keys:
        source=client.get(f"/sessions/sample/evidence/{key}?client_id=acme").json()
        assert key in answer["text"]
        assert source["query"]["campaign_type"]=="SEARCH"
        assert len(source["rows"])==42
    client=TestClient(service(tmp_path))
    _,events=post(client,"Was it Tuesday's bidding change?")
    review=events[-1]["review"]
    assert review["event"]["change_event_id"]==REF["event_id"]
    assert review["verdict"]=="cannot be determined"
    assert "cannot be determined" in events[-1]["summary"]["detail"]
    assert all(events[-1]["activity"][key]=="Reused session evidence" for key in keys)
    assert all(events[-1]["activity"][key]=="Fresh query" for key in review["before_after"])
    assert len(client.get("/sessions/sample?client_id=acme").json()["messages"])==4
    _,events=post(client,"Draft the explanation for this week's client report.")
    assert events[-1]["report_saved"]
    draft=client.get("/sessions/sample/report?client_id=acme")
    assert draft.status_code==200
    assert "17.79" in draft.text and "cannot be determined" in draft.text and keys[0] in draft.text
    assert client.get(f"/sessions/sample/evidence/{keys[0]}?client_id=globex").status_code==403


@requires_interview_data
def test_permission_both_surfaces(tmp_path,monkeypatch):
    client=TestClient(service(tmp_path))
    post(client,"Search CPA")
    status,events=post(client,"Show data",client_id="globex")
    assert status==403 and events[0]["type"]=="refused"
    assert post(client,"Show Globex cost")[1][-1]["type"]=="refused"
    tools=FixtureTools(ROOT/"fixtures")
    scope=tools.bind("acme")
    def unexpected_read(*args):
        pytest.fail("Scope check ran after reading a file")
    monkeypatch.setattr(tools,"read",unexpected_read)
    arguments=dict(dataset="campaign",start="2026-11-23",end="2026-11-29")
    for binding in (("globex",scope.google_ads_customer_id,scope.ga4_property),
                    ("acme","wrong",scope.ga4_property),("acme",scope.google_ads_customer_id,"wrong")):
        with pytest.raises(PermissionError):
            tools.query(scope,client_id=binding[0],google_ads_customer_id=binding[1],
                        ga4_property=binding[2],**arguments)


@requires_interview_data
def test_verifier(tmp_path):
    client=TestClient(service(tmp_path))
    _,messages=post(client,"Search CPA")
    comparison=messages[-1]["comparison"]
    evidence={key:client.get(f"/sessions/sample/evidence/{key}?client_id=acme").json()
              for key in comparison["source_ids"]}
    verify(evidence,comparison)
    comparison["figures"]["current"]["cpa"]+=1
    with pytest.raises(ValueError,match="rejected comparison"):
        verify(evidence,comparison)
    evidence[next(iter(evidence))]["figures"]["total"]["cost"]+=1
    with pytest.raises(ValueError,match="rejected query"):
        verify(evidence)


@requires_interview_data
def test_alternate_values_and_zero(tmp_path,monkeypatch):
    root=tmp_path/"alternate"
    folder=root/"fresh-client"
    shutil.copytree(ROOT/"fixtures/acme",folder)
    for path in folder.glob("*.json"):
        doc=json.loads(path.read_text())
        doc["client_id"]="fresh-client"
        if "google_ads_customer_id" in doc:
            doc["google_ads_customer_id"]="different"
        if "ga4_property" in doc:
            doc["ga4_property"]="properties/9000"
        if path.stem=="ads_campaign_daily":
            for row in doc["rows"]:
                row["cost"]*=2
        path.write_text(json.dumps(doc))
    monkeypatch.setenv("FIXTURES_DIR",str(root))
    client=TestClient(create_app(database=tmp_path/"test.db",planner_factory=Stub))
    _,events=post(client,"What happened to Search CPA and landing pages?",client_id="fresh-client")
    final=events[-1]
    assert final["comparison"]["figures"]["current"]["cpa"]==pytest.approx(2*REF["current_cpa"])
    assert "Landing page detail" in final["text"]
    path=folder/"ads_campaign_daily.json"
    doc=json.loads(path.read_text())
    for row in doc["rows"]:
        if row["date"]>="2026-11-30":
            row["conversions"]=0
    path.write_text(json.dumps(doc))
    _,events=post(client,"Search CPA",client_id="fresh-client",session_id="zero")
    assert events[-1]["comparison"]["figures"]["current"]["cpa"] is None
    assert "zero conversions" in events[-1]["text"]


@requires_interview_data
def test_redirect(tmp_path):
    async def run():
        started,release=asyncio.Event(),asyncio.Event()
        class PausingStub(Stub):
            async def steps(self,message,context,tool,active):
                if message=="Search CPA":
                    started.set()
                    await release.wait()

        app=service(tmp_path,planner=PausingStub)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
            async def send(message):
                response=await client.post("/chat",json=dict(client_id="acme",session_id="r",message=message))
                return [json.loads(line) for line in response.text.splitlines()]
            first=asyncio.create_task(send("Search CPA"))
            await asyncio.wait_for(started.wait(),3)
            second=await send("Was it Tuesday's bidding change?")
            release.set()
            earlier=await first
            assert earlier[-1]["type"]=="redirected"
            assert all(item["type"]!="final" for item in earlier)
            assert second[-1]["review"]["verdict"]=="cannot be determined"
            response=await client.get("/sessions/r?client_id=acme")
            assert [m["revision"] for m in response.json()["messages"] if m["role"]=="assistant"]==[2]
    asyncio.run(run())


@requires_interview_data
def test_timeline_review_reuses_fresh_windows(tmp_path):
    client=TestClient(service(tmp_path))
    post(client,"Search CPA")
    _,events=post(client,"Test this explanation",event_id=REF["event_id"])
    first=events[-1]["review"]
    assert len(first["before_after"])==2 and first["campaign_id"]==1002
    assert all(events[-1]["activity"][key]=="Fresh query" for key in first["before_after"])
    _,events=post(client,"Test this explanation",event_id=REF["event_id"])
    second=events[-1]["review"]
    assert second["before_after"]==first["before_after"]
    assert all(events[-1]["activity"][key]=="Reused session evidence" for key in second["before_after"])
    _,events=post(client,"Test this explanation",event_id="globex-chg-0001")
    assert events[-1]["type"]=="error"


@requires_interview_data
def test_model_selection_and_public_query_isolation(tmp_path,monkeypatch):
    import investigation
    from openai import AsyncOpenAI
    from types import SimpleNamespace

    captured=[]
    async def transport(request):
        body=json.loads(request.content)
        captured.append((str(request.url),body))
        if "serper.dev" in str(request.url):
            return httpx.Response(200,json={"organic":[{"title":"Platform status","link":"https://example.com/status"}]})
        response={"id":"mock","object":"chat.completion","created":0,"model":"mock"}
        if body["messages"][-1]["role"]=="tool":
            reply={"role":"assistant","content":"I think CPA was 9999."}
        else:
            reply={"role":"assistant","tool_calls":[{"id":"call1","type":"function",
                   "function":{"name":"inspect_metrics","arguments":'{"dataset":"keyword"}'}}]}
        return httpx.Response(200,json=dict(response,choices=[{"index":0,"message":reply,"finish_reason":"stop"}]))

    http_client=httpx.AsyncClient
    monkeypatch.setattr(investigation,"AsyncOpenAI",lambda **options: AsyncOpenAI(
        **options,http_client=http_client(transport=httpx.MockTransport(transport))))
    monkeypatch.setattr(investigation,"httpx",SimpleNamespace(
        AsyncClient=lambda **options: http_client(**options,transport=httpx.MockTransport(transport)),
        HTTPError=httpx.HTTPError))
    monkeypatch.setenv("LLM_BASE_URL","https://example.com/v1")
    monkeypatch.setenv("LLM_MODEL","mock")
    monkeypatch.setenv("LLM_API_KEY","dummy")
    monkeypatch.setenv("SERPER_API_KEY","dummy")
    client=TestClient(create_app(ROOT/"fixtures",tmp_path/"test.db"))
    config=client.get("/models").json()
    assert config["live"] and config["default"]=="mock"
    assert "gpt-5-mini" in {option["id"] for option in config["options"]}
    _,events=post(client,"Could an outage explain it? Internal marker XYZ_PRIVATE.",model="gpt-5-mini")
    final=events[-1]
    assert final["type"]=="final" and "Keyword/device detail" in final["text"], final
    assert "9999" not in final["text"]
    live_requests=[body for url,body in captured if "example.com" in url]
    assert live_requests and all(body["model"]=="gpt-5-mini" for body in live_requests)
    assert final["model_used"]=="gpt-5-mini"
    assert final["public"]["results"][0]["title"]=="Platform status"
    outbound=next(body for url,body in captured if "serper.dev" in url)
    assert outbound=={"q":investigation.PUBLIC_QUERIES["outage"],"num":3}
    count=len(captured)
    _,offline=post(client,"Show device metrics",model="offline")
    assert offline[-1]["type"]=="final" and offline[-1]["model_used"] is None
    assert len(captured)==count
    status,invalid=post(client,"Show device metrics",model="unlisted")
    assert status==422 and invalid[-1]["type"]=="error"


def test_persistent_quota(tmp_path,monkeypatch):
    from app import Store
    monkeypatch.setenv("LLM_MAX_CALLS","30")
    db=tmp_path/"quota.db"
    store=Store(db)
    assert all(store.reserve() for _ in range(10))
    assert not Store(db).reserve()
    monkeypatch.setenv("LLM_MAX_CALLS","1")
    small=Store(tmp_path/"small.db")
    assert small.reserve() and not small.reserve()


@requires_interview_data
def test_reproduce_script_recomputes_the_answer_without_traceit(tmp_path):
    import subprocess, sys
    client=TestClient(service(tmp_path))
    post(client,"Why did Search cost per conversion rise last week?",session_id="repro")
    assert client.get("/sessions/repro/reproduce",params=dict(client_id="globex")).status_code==403
    response=client.get("/sessions/repro/reproduce",params=dict(client_id="acme"))
    assert response.status_code==200 and "attachment" in response.headers["content-disposition"]
    script=tmp_path/"reproduce.py"
    script.write_text(response.text,encoding="utf-8")
    run=subprocess.run([sys.executable,"-I",str(script)],capture_output=True,text=True,cwd=tmp_path)
    assert run.returncode==0, run.stdout
    assert "DIFF" not in run.stdout and "13/13 figures reproduced from 84 rows" in run.stdout
    # A tampered published figure is caught.
    script.write_text(response.text.replace("\n\n\ndef totals","\nPUBLISHED['delta'] += 1\n\n\ndef totals",1),
                      encoding="utf-8")
    tampered=subprocess.run([sys.executable,"-I",str(script)],capture_output=True,text=True,cwd=tmp_path)
    assert tampered.returncode==1 and "DIFF Change in CPA" in tampered.stdout


@requires_interview_data
def test_report_review_is_recorded_against_the_exact_draft(tmp_path):
    client=TestClient(service(tmp_path))
    review=lambda **body:client.post("/sessions/rev/report/review",json=dict(client_id="acme",**body))
    post(client,"Why did Search cost per conversion rise last week?",session_id="rev")
    assert review(decision="approved",reviewer="Dana").status_code==404  # No draft yet.
    post(client,"Draft the explanation for this week's client report.",session_id="rev")
    report=lambda:client.get("/sessions/rev/report",params=dict(client_id="acme")).text
    assert "Review status: Pending approval" in report()
    assert client.post("/sessions/rev/report/review",json=dict(client_id="globex",decision="approved",
                                                              reviewer="Mallory")).status_code==403
    assert review(decision="shipped",reviewer="Dana").status_code==422
    assert review(decision="changes_requested",reviewer="Dana",note="Name the device split.").status_code==200
    assert "Review status: Changes requested by Dana" in report() and "Name the device split." in report()
    record=review(decision="approved",reviewer="  Dana   Lee ").json()["review"]
    assert record["reviewer"]=="Dana Lee" and len(record["report_sha256"])==64
    text=report()
    assert "Review status: Approved by Dana Lee" in text and "## Review record" in text
    assert text.count(record["report_sha256"][:12])==2  # Both reviews name the same draft.
    assert client.get("/sessions/rev",params=dict(client_id="acme")).json()["report_review"]["decision"]=="approved"
    # A new draft is a different document: it goes back to pending, and the old approval is kept as history.
    post(client,"Draft the client report again with the device split.",session_id="rev")
    text=report()
    assert "Review status: Pending approval" in text and "(an earlier draft)" in text


@requires_interview_data
def test_board_ranks_clients_and_survives_a_broken_one(tmp_path):
    root=tmp_path/"fixtures"
    shutil.copytree(ROOT/"fixtures",root)
    (root/"zeta").mkdir()
    (root/"zeta"/"meta.json").write_text('{"client_id": "zeta"}',encoding="utf-8")  # Every other file missing.
    client=TestClient(service(tmp_path,root=root))
    rows=client.get("/board").json()["clients"]
    assert [(row["client_id"],row["status"]) for row in rows]==[
        ("zeta","Fix data first"),("globex","Check tracking"),("acme","Investigate"),("initech","Steady")]
    acme=rows[2]
    _,events=post(client,"Why did Search cost per conversion rise last week?",session_id="board")
    figures=events[-1]["comparison"]["figures"]
    assert acme["current_cpa"]==figures["current"]["cpa"] and acme["percent"]==figures["percent"]
    assert acme["lead"]["name"]=="Search - Generic" and acme["takeaway"].startswith("Search cost per conversion rose 37%")
    digest=client.get("/board/digest")
    assert digest.status_code==200 and "attachment" in digest.headers["content-disposition"]
    assert "4 clients: 1 fix data first, 1 check tracking, 1 investigate, 1 steady" in digest.text
    assert not re.search(r"\[[0-9a-f]{12}\]",digest.text)  # Citations are stripped; the digest points to the app.
