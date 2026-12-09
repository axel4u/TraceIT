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
