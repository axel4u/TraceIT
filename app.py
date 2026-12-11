from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import asyncio
import hashlib
import secrets
import shutil
import json
import os
import re
import sqlite3
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


def load_env_file(path=Path(__file__).with_name(".env")):
    """Read KEY=value lines from .env. Variables already set in the environment win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.removeprefix("export ").split("=", 1)
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value


load_env_file()

import board
import check_fixtures
import imports
import sources
import reproduce
from investigation import (BUDGET_RESERVE, DEFAULT_MODEL, MODEL_CHOICES, Investigation, Planner, brief_answer,
                           budget_status, is_measurement_edit, public_context, render)
from metrics import FixtureTools, FixtureValidationError, Scope, event_day
from sandbox import AnalysisError
from speech import MAX_AUDIO_BYTES, transcribe

REFUSAL = "Permission refused. This session can only access its bound client, Ads account and GA4 property."


class Chat(BaseModel):
    client_id: str = Field(max_length=100)
    session_id: str = Field(min_length=1,max_length=120)
    message: str = Field(min_length=1,max_length=4000)
    event_id: str | None = Field(default=None,max_length=120)
    model: str | None = Field(default=None,max_length=100)


class ReportReview(BaseModel):
    client_id: str = Field(max_length=100)
    decision: str = Field(pattern="^(approved|changes_requested)$")
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=1000)


class ImportClient(BaseModel):
    client_id: str = Field(default="",max_length=60)
    client_name: str = Field(default="",max_length=120)
    currency: str = Field(default="",max_length=3)
    timezone: str = Field(default="",max_length=64)
    google_ads_customer_id: str = Field(default="",max_length=20)
    ga4_property: str = Field(default="",max_length=40)


class ImportFile(BaseModel):
    name: str = Field(max_length=200)
    content: str  # base64


class ImportBody(BaseModel):
    client: ImportClient
    files: list[ImportFile] = Field(max_length=imports.MAX_FILES)


class Store:
    def __init__(self,path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, revision INTEGER NOT NULL,
                    snapshot TEXT NOT NULL, report TEXT);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    role TEXT NOT NULL, content TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS llm_calls (at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS llm_backoff (until_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS report_reviews (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, at TEXT NOT NULL, decision TEXT NOT NULL,
                    reviewer TEXT NOT NULL, note TEXT NOT NULL, report_sha256 TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=10)
        db.row_factory=sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def begin(self,request,tools):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            session=db.execute("SELECT * FROM sessions WHERE id=?",(request.session_id,)).fetchone()
            if session:
                scope=Scope(**json.loads(session["scope"]))
                if scope.client_id != request.client_id:
                    raise PermissionError(REFUSAL)
                revision=session["revision"]+1
                previous=json.loads(session["snapshot"])
                db.execute("UPDATE sessions SET revision=? WHERE id=?",(revision,request.session_id))
            else:
                scope=tools.bind(request.client_id)
                previous,revision={},1
                db.execute("INSERT INTO sessions VALUES (?,?,?,?,NULL)",
                           (request.session_id,json.dumps(asdict(scope)),revision,"{}"))
            db.execute("INSERT INTO messages VALUES (NULL,?,?,?,?)",
                       (request.session_id,revision,"user",request.message))
        return scope,revision,previous

    def active(self,sid,revision):
        with self.connect() as db:
            return db.execute("SELECT revision FROM sessions WHERE id=?",(sid,)).fetchone()[0]==revision

    def publish(self,sid,revision,snapshot,final,report):
        with self.connect() as db:
            updated=db.execute("""UPDATE sessions SET snapshot=?, report=COALESCE(?,report)
                                  WHERE id=? AND revision=?""",
                               (json.dumps(snapshot),report,sid,revision))
            if not updated.rowcount:
                return False
            db.execute("INSERT INTO messages VALUES (NULL,?,?,?,?)",
                       (sid,revision,"assistant",json.dumps(final)))
        return True

    def answer(self,sid,revision,reply):
        """Save a short reply without touching the investigation snapshot."""
        with self.connect() as db:
            if db.execute("SELECT revision FROM sessions WHERE id=?",(sid,)).fetchone()[0]!=revision:
                return False
            db.execute("INSERT INTO messages VALUES (NULL,?,?,?,?)",(sid,revision,"assistant",json.dumps(reply)))
        return True

    def stop(self,sid,client):
        """End the session's unanswered run: a newer revision stops it publishing. Returns whether one ran."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            session=db.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
            if not session:
                raise HTTPException(404,"Session not found.")
            if json.loads(session["scope"])["client_id"]!=client:
                raise HTTPException(403,REFUSAL)
            last=db.execute("SELECT role,revision FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 1",
                            (sid,)).fetchone()
            if not last or last["role"]!="user" or last["revision"]!=session["revision"]:
                return False
            db.execute("UPDATE sessions SET revision=revision+1 WHERE id=?",(sid,))
            db.execute("INSERT INTO messages VALUES (NULL,?,?,?,?)",
                       (sid,session["revision"],"assistant",json.dumps(dict(type="stopped",text=STOPPED))))
        return True

    def reserve(self,backoff=False):
        now=time.time()
        cap=min(60,max(0,int(os.getenv("LLM_MAX_CALLS","30"))))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if backoff:
                db.execute("INSERT INTO llm_backoff VALUES (?)",(now+60,))
                return False
            db.execute("DELETE FROM llm_backoff WHERE until_at<=?",(now,))
            total,recent=db.execute("SELECT COUNT(*), SUM(at>?) FROM llm_calls",(now-60,)).fetchone()
            if total>=cap or (recent or 0)>=10 or db.execute("SELECT 1 FROM llm_backoff").fetchone():
                return False
            db.execute("INSERT INTO llm_calls VALUES (?)",(now,))
            return True

    def live_block(self):
        """Why a live call cannot start now, in words for the status line; None when one could."""
        now=time.time()
        cap=min(60,max(0,int(os.getenv("LLM_MAX_CALLS","30"))))
        with self.connect() as db:
            total,recent=db.execute("SELECT COUNT(*), SUM(at>?) FROM llm_calls",(now-60,)).fetchone()
            paused=db.execute("SELECT 1 FROM llm_backoff WHERE until_at>?",(now,)).fetchone()
        if total>=cap:
            return (f"this chat database has used its {cap} live calls (LLM_MAX_CALLS); "
                    "start with a new CHAT_DB or raise LLM_MAX_CALLS, at most 60")
        if paused:
            return "the proxy rate-limited a call, so live calls pause for 60 seconds"
        if (recent or 0)>=10:
            return "10 live calls in the last minute, the proxy's limit"
        return None

    def get(self,sid,client):
        with self.connect() as db:
            session=db.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
            if not session:
                raise HTTPException(404,"Session not found.")
            if json.loads(session["scope"])["client_id"]!=client:
                raise HTTPException(403,REFUSAL)
            messages=db.execute("SELECT role,content,revision FROM messages WHERE session_id=? ORDER BY id",(sid,))
            return dict(snapshot=json.loads(session["snapshot"]), scope=json.loads(session["scope"]),
                        report=session["report"], messages=[dict(message) for message in messages])

    def review_report(self,sid,review):
        """Append a review. The record keeps the hash of the exact draft reviewed, so a later draft is
        never shown as approved and the history cannot be rewritten through the API."""
        report=self.get(sid,review.client_id)["report"]
        if not report:
            raise HTTPException(404,"No saved report.")
        record=dict(at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),decision=review.decision,
                    reviewer=" ".join(review.reviewer.split()),note=" ".join(review.note.split()),
                    report_sha256=hashlib.sha256(report.encode()).hexdigest())
        with self.connect() as db:
            db.execute("INSERT INTO report_reviews VALUES (NULL,:sid,:at,:decision,:reviewer,:note,:report_sha256)",
                       dict(record,sid=sid))
        return record

    def reviews(self,sid):
        with self.connect() as db:
            rows=db.execute("SELECT at,decision,reviewer,note,report_sha256 FROM report_reviews "
                            "WHERE session_id=? ORDER BY id",(sid,))
            return [dict(row) for row in rows]


def review_state(report,reviews):
    """The latest review of this exact draft, if any."""
    digest=hashlib.sha256(report.encode()).hexdigest() if report else None
    current=[item for item in reviews if item["report_sha256"]==digest]
    return current[-1] if current else None


def reviewed_report(report,reviews):
    latest=review_state(report,reviews)
    if latest:
        status=(f"Approved by {latest['reviewer']}, {latest['at']}" if latest["decision"]=="approved" else
                f"Changes requested by {latest['reviewer']}, {latest['at']}"
                +(f": {latest['note']}" if latest["note"] else ""))
        report=report.replace("Review status: Pending approval","Review status: "+status,1)
    if reviews:
        lines=["## Review record","Each entry names the draft it reviewed by its SHA-256 hash."]
        for item in reviews:
            words="approved" if item["decision"]=="approved" else "requested changes"
            lines.append(f"- {item['at']} · {item['reviewer']} {words}"
                         +(f": {item['note']}" if item["note"] else "")+f" · draft {item['report_sha256'][:12]}"
                         +("" if latest and item["report_sha256"]==latest["report_sha256"] else " (an earlier draft)"))
        report=report.rstrip("\n")+"\n\n"+"\n\n".join(lines)+"\n"
    return report


STOPPED="Stopped. Nothing from this run was saved."


def packet(kind,**data):
    return json.dumps(dict(type=kind,**data),ensure_ascii=False)+"\n"


WEEKDAYS=("monday","tuesday","wednesday","thursday","friday","saturday","sunday")
EDIT_KINDS=[
    (("bid","target cpa","maximize clicks"),"bidding change",lambda e:"BID" in e["change_type"]),
    (("budget",),"budget change",lambda e:"BUDGET" in e["change_type"] or "BUDGET" in e["resource_type"]),
    (("negative keyword","keyword edit","keyword change"),"keyword change",lambda e:"KEYWORD" in e["change_type"]),
    (("ad copy","creative edit"),"ad copy change",lambda e:"AD_COPY" in e["change_type"]),
    (("tracking edit","tracking change","attribution edit","conversion counting","counting change"),
     "tracking change",is_measurement_edit),
    (("landing page change","final url","url change"),"final URL change",lambda e:"URL" in e["change_type"]),
]


TOPIC=re.compile(r"\b(cpa|cost|costs|spend|spent|conver\w*|campaigns?|search|keywords?|devices?|mobile|desktop|"
                 r"tablet|landing|pages?|tracking|ga4|analytics|bid\w*|budgets?|edits?|chang\w*|report|draft|lag|"
                 r"season\w*|outage|cpc|clicks?|impressions?|week\w*|ris\w*|rose|fell|drop\w*|increas\w*|"
                 r"decreas\w*|compare|client|account|ads|google|explain\w*|driv\w*|drove|caus\w*|traffic|"
                 r"performance|metrics?|results?|happened|attribution|sessions?|investigat\w*|checks?|analy\w*|"
                 r"custom|data|numbers|figures|trends?|query|queries|breakdown|drill\w*|evidence|sources?|"
                 r"summar\w*)\b",re.I)
OTHER_TYPES=(("performance max","Performance Max"),("pmax","Performance Max"),("shopping","Shopping"),
             ("display","Display"),("youtube","Video"),("video","Video"),("demand gen","Demand Gen"),
             ("discovery","Discovery"),("app campaign","App"))
OTHER_METRICS=(("roas","ROAS"),("return on ad spend","ROAS"),("ctr","click-through rate"),
               ("click-through","click-through rate"),("click through","click-through rate"),("cpm","CPM"),
               ("impression share","impression share"),("average order","average order value"),("aov","average order value"))
MONTH_DAY=re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2}\b|\b\d{1,2} "
                     r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b|\b(yesterday|today)\b",re.I)
SCOPE_HELP=("I investigate this client's Search cost per conversion (CPA): how it moved between two weeks, which "
            "campaigns, devices, keywords and landing pages drove it, which account edits or tracking changes line "
            "up with it, and what to tell the client. Try “Why did Search CPA rise last week?”")
LIVE_HINT=" Choose a live model in the AI model menu for questions outside these checks."


def scope_reply(message,offline):
    """A short answer for questions the investigation would otherwise answer with an unrelated CPA report."""
    text=message.lower()
    word=lambda term:re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])",text)
    kind=next((label for term,label in OTHER_TYPES if word(term)),None)
    metric=next((label for term,label in OTHER_METRICS if word(term)),None)
    if not (TOPIC.search(text) or kind or metric):
        return SCOPE_HELP
    if not offline:
        return None  # The live planner can write an analysis for other campaign types, metrics and days.
    if kind and not word("search"):
        return (f"Offline analysis covers Search campaigns only, so {kind} campaigns are left out of every figure "
                "here. Ask about Search CPA, or choose a live model in the AI model menu for other campaign types.")
    if metric:
        return (f"Offline analysis calculates Search cost, conversions, CPA, CPC and conversion rate, not {metric}."
                + LIVE_HINT)
    edit_terms=any(term in text for terms,*_ in EDIT_KINDS for term in terms) or re.search(r"\b(edit|change)",text)
    if not edit_terms and (MONTH_DAY.search(text) or len(re.findall(r"\b\d{4}-\d{2}-\d{2}\b",text)) in (1,3)):
        return ("Offline analysis compares whole Monday–Sunday weeks, so it does not report a single day. "
                "To compare other weeks, give four dates, baseline first: “Compare Search CPA for 2026-11-16 to "
                "2026-11-22 versus 2026-11-23 to 2026-11-29.”" + LIVE_HINT)
    return None


def select_event(request,events,scope,period):
    """Return (edit to review, note). The note answers a question about an edit that has no single match."""
    if request.event_id:
        selected=next((event for event in events if event["change_event_id"]==request.event_id),None)
        if selected is None:
            raise ValueError("That edit is outside this investigation timeline.")
        return selected,None
    text=request.message.lower()
    kind=next(((label,test) for terms,label,test in EDIT_KINDS if any(term in text for term in terms)),None)
    weekday=next((index for index,day in enumerate(WEEKDAYS) if re.search(rf"\b{day}",text)),None)
    if kind is None and weekday is None:
        return None,None
    in_week=[event for event in events if period[0]<=event_day(event,scope.timezone)<=period[1]]
    on_day=lambda event:weekday is None or date.fromisoformat(event_day(event,scope.timezone)).weekday()==weekday
    candidates=[event for event in in_week if on_day(event) and (kind is None or kind[1](event))]
    if len(candidates)==1:
        return candidates[0],None
    day=None
    if weekday is not None:
        start=date.fromisoformat(period[0])
        day=(start+timedelta(days=(weekday-start.weekday())%7)).isoformat()
    if weekday is None and kind and kind[0]=="tracking change":
        return None,None  # Ads history cannot rule out tracking problems; the tracking hypothesis covers this.
    return None,dict(asked=kind[0] if kind else None,weekday=WEEKDAYS[weekday].title() if weekday is not None else None,
                     day=day,matches=len(candidates),
                     day_events=[event for event in in_week if on_day(event)] if weekday is not None else [])


def short_period(start,end):
    """'Nov 30–Dec 6' style label; None when the range is not a pair of ISO dates."""
    try:
        first,last=date.fromisoformat(start),date.fromisoformat(end)
    except (TypeError,ValueError):
        return None
    left=first.strftime("%b ")+str(first.day)
    if first==last:
        return left
    if (first.year,first.month)==(last.year,last.month):
        return f"{left}–{last.day}"
    return f"{left}–{last.strftime('%b ')}{last.day}"


def source_label(item):
    """Human-readable name for a cited evidence item, built from its stored query."""
    query,rows=item["query"],item["rows"]
    dataset=query["dataset"]
    if dataset=="analysis":
        return "Sandboxed analysis"
    if dataset=="campaign":
        name=rows[0]["campaign_name"] if query.get("campaign_id") is not None and rows else None
        label=name or ("Search campaigns" if query.get("campaign_type")=="SEARCH" else "Campaigns")
    elif dataset=="keyword":
        label="Keywords"+(f" · {rows[0]['campaign_name']}" if rows else "")
    elif dataset=="changes":
        label="Change history"
    elif dataset=="source_medium":
        label="GA4 "+(f"{query['session_source']} / {query['session_medium']}" if query.get("session_source") else "source/medium")
    else:
        label="GA4 landing pages"
    period=short_period(query.get("start"),query.get("end"))
    return label+(f" · {period}" if period else "")


def draft(text,run):
    lines=["# Client report draft", "Review status: Pending approval", text,
           "## Sources", "Campaign decomposition: "+run.comparison["method"]]
    for key,item in run.evidence.items():
        if "["+key+"]" not in text:
            continue
        if item["query"]["dataset"]=="analysis":
            query=item["query"]
            ids=[row["row_id"] for row in item["rows"]]
            shown=", ".join(ids[:40])+(f", and {len(ids)-40} more" if len(ids)>40 else "")
            lines.append(f"- [{key}] Sandboxed analysis: {query['question']}\n"
                         f"  Inputs: `{json.dumps(query['selections'])}`\n"
                         f"  Result: `{json.dumps(item['figures']['result'])}`\n"
                         f"  Source rows: {shown or 'none'}\n"
                         f"  {query['verification']}\n\n```python\n{query['code']}\n```")
            continue
        ids=[row.get("row_id",row.get("change_event_id")) for row in item["rows"]]
        lines.append(f"- [{key}] `{json.dumps(item['query'])}` · {', '.join(ids) or 'no matching rows'}")
    return "\n\n".join(lines)+"\n"


def create_app(root=None, database=None, planner_factory=Planner):
    root=root or os.getenv("FIXTURES_DIR","./fixtures")
    # TRACEIT_SOURCE=google reads Google Ads and GA4 live; client folders then hold only meta.json.
    database=database or os.getenv("CHAT_DB","work/chat.sqlite3")
    # Clients added in the browser go here, never into the fixture folder; staging holds them until confirmed.
    uploads=Path(os.getenv("TRACEIT_UPLOADS") or Path(database).parent/"uploads").resolve()
    staging=Path(database).parent.resolve()/"import-staging"
    tools=FixtureTools(root,source=sources.GoogleSource(root) if os.getenv("TRACEIT_SOURCE")=="google" else None,
                       extra_roots=[uploads])
    store=Store(database)
    planner=planner_factory(store.reserve)
    app=FastAPI(title="Search Investigation")
    choices = dict(MODEL_CHOICES)
    default_model = os.getenv("LLM_MODEL", DEFAULT_MODEL)
    choices.setdefault(default_model, default_model)
    live_models = bool(os.getenv("LLM_API_KEY"))
    # Only the built-in planner goes quiet offline; a supplied planner (tests, evals) always runs.
    offline_only=lambda model:planner_factory is Planner and (model=="offline" or not live_models)
    voice_dir = os.getenv("TRACEIT_VOICE_MODEL_DIR")
    voice_available = bool(voice_dir and Path(voice_dir).is_dir())
    voice_slot = asyncio.Semaphore(1)
    frontend = Path(__file__).parent / "static" / "frontend"
    app.mount("/frontend/assets", StaticFiles(directory=frontend / "assets", check_dir=False),
              name="frontend-assets")

    @app.get("/")
    def index():
        entry = frontend / "index.html"
        if not entry.is_file():
            raise HTTPException(503, "Build the frontend with npm --prefix frontend ci and npm --prefix frontend run build.")
        # Always revalidate the page so a rebuilt frontend is never served from a stale cache.
        return FileResponse(entry, headers={"Cache-Control": "no-cache"})

    @app.get("/budget")
    async def budget():
        """Real spend on the LiteLLM key, as the proxy reports it."""
        status = await budget_status() if live_models else None
        if not status:
            return {"available": False}
        return {"available": True, **status, "reserve": BUDGET_RESERVE}

    @app.get("/voice")
    def voice_status():
        return {"local": voice_available}

    @app.post("/voice")
    async def voice(request: Request):
        if not voice_available:
            raise HTTPException(503, "Local dictation is unavailable on this installation.")
        if request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "Expected microphone audio.")
        if voice_slot.locked():
            raise HTTPException(429, "Dictation is busy. Try again shortly.")
        async with voice_slot:
            audio = bytearray()
            async for chunk in request.stream():
                if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                    raise HTTPException(413, "Record up to 20 seconds at a time.")
                audio.extend(chunk)
            if not audio or len(audio) % 2:
                raise HTTPException(422, "No usable microphone audio was received.")
            try:
                transcript = await run_in_threadpool(transcribe, voice_dir, bytes(audio))
            except (ImportError, OSError, RuntimeError, ValueError):
                raise HTTPException(503, "The local speech model could not start.") from None
        if not transcript:
            raise HTTPException(422, "No speech was recognized. Check your microphone and speak closer to it.")
        return {"text": transcript}

    @app.get("/models")
    def models():
        return dict(default=default_model if live_models else "offline", live=live_models,
                    options=[dict(id=model,label=label) for model,label in choices.items()])

    @app.post("/sessions/{session_id}/stop")
    def stop(session_id: str,client_id: str):
        return dict(stopped=store.stop(session_id,client_id))

    @app.get("/sessions/{session_id}")
    def session(session_id: str,client_id: str):
        data=store.get(session_id,client_id)
        snapshot=data["snapshot"]
        return dict(scope=data["scope"],messages=data["messages"],report=bool(data["report"]),
                    reviews=snapshot.get("reviews",{}),
                    report_review=review_state(data["report"],store.reviews(session_id)),
                    reproducible=bool(reproduce.script(snapshot,data["scope"]["client_id"])))

    @app.get("/sessions/{session_id}/evidence/{key}")
    def source(session_id: str,key: str,client_id: str):
        snapshot=store.get(session_id,client_id)["snapshot"]
        evidence=snapshot.get("evidence",{}).get(key)
        if not evidence:
            raise HTTPException(404,"Evidence not found.")
        return dict(**evidence, comparison=snapshot.get("comparison"))

    @app.get("/sessions/{session_id}/report")
    def report(session_id: str,client_id: str):
        value=store.get(session_id,client_id)["report"]
        if not value:
            raise HTTPException(404,"No saved report.")
        value=reviewed_report(value,store.reviews(session_id))
        return PlainTextResponse(value,media_type="text/markdown",
                                 headers={"Content-Disposition":'attachment; filename="client-report.md"'})

    @app.get("/live/plan")
    def live_plan(client_id: str):
        """The exact Google requests live mode would send for this client, and what it still needs. Sends nothing."""
        try:
            meta=json.loads((tools.folder(client_id)/"meta.json").read_text(encoding="utf-8-sig"))
            return sources.plan(meta)
        except (PermissionError,OSError,ValueError,KeyError):
            raise HTTPException(404,"No client configuration for that client ID.")

    @app.post("/imports/preview")
    def import_preview(body: ImportBody):
        """Convert, validate and summarise an upload. Nothing is added until /imports/{token}/confirm."""
        try:
            files=imports.from_upload([item.model_dump() for item in body.files])
            documents,notes,warnings=imports.convert(files,body.client.model_dump())
            client=documents["meta"]["client_id"]
            if client.lower() in (name.lower() for name in tools.clients()):
                raise imports.ImportRefused(f"A client called {client} already exists. Choose another client ID.")
            token=secrets.token_hex(8)
            folder=staging/token/client
            folder.mkdir(parents=True)
            for name,document in documents.items():
                (folder/(name+".json")).write_text(json.dumps(document,ensure_ascii=False),encoding="utf-8")
            staged=FixtureTools(folder.parent)
            try:
                lines=check_fixtures.check(staged,client)
            except (ValueError,KeyError,TypeError,PermissionError) as error:
                shutil.rmtree(folder.parent,ignore_errors=True)
                raise imports.ImportRefused(f"The converted data did not pass validation: {error}") from None
        except imports.ImportRefused as error:
            return dict(ok=False,error=str(error))
        files_summary=[]
        for name in imports.FIXTURE_FILES[1:]:
            rows=documents[name]["rows"]
            days=sorted(r["date"] if "date" in r else r["timestamp_utc"][:10] for r in rows)
            files_summary.append(dict(file=name+".json",source=notes[name],rows=len(rows),
                                      first=days[0] if days else None,last=days[-1] if days else None))
        return dict(ok=True,token=token,client=documents["meta"],files=files_summary,warnings=warnings,
                    checks=[line.strip() for line in lines],row=board.client_row(staged,client))

    @app.post("/imports/{token}/confirm")
    def import_confirm(token: str):
        if not re.fullmatch(r"[0-9a-f]{16}",token) or not (staging/token).is_dir():
            raise HTTPException(404,"This preview has expired. Upload the files again.")
        folder=next((staging/token).iterdir())
        if folder.name.lower() in (name.lower() for name in tools.clients()):
            raise HTTPException(409,f"A client called {folder.name} already exists.")
        uploads.mkdir(parents=True,exist_ok=True)
        shutil.move(str(folder),str(uploads/folder.name))
        shutil.rmtree(staging/token,ignore_errors=True)
        return dict(client_id=folder.name)

    @app.get("/board")
    def client_board():
        """Every client's verified week at a glance: the agency's view, before any session is opened.
        A deployed version would list only the clients the signed-in user is entitled to."""
        return dict(clients=board.board(tools))

    @app.get("/board/digest")
    def monday_digest():
        return PlainTextResponse(board.digest(board.board(tools)),media_type="text/markdown",
                                 headers={"Content-Disposition":'attachment; filename="monday-digest.md"'})

    @app.post("/sessions/{session_id}/report/review")
    def review_report(session_id: str,review: ReportReview):
        record=store.review_report(session_id,review)
        return dict(review=record)

    @app.get("/sessions/{session_id}/reproduce")
    def reproduce_figures(session_id: str,client_id: str):
        data=store.get(session_id,client_id)
        text=reproduce.script(data["snapshot"],client_id)
        if not text:
            raise HTTPException(404,"This investigation has no CPA change to reproduce.")
        return PlainTextResponse(text,media_type="text/x-python",
                                 headers={"Content-Disposition":'attachment; filename="reproduce.py"'})

    @app.post("/chat")
    async def chat(request: Chat):
        model = request.model or default_model
        if model not in choices and model != "offline":
            return StreamingResponse(iter([packet("error",text="Choose an available AI model.")]),
                                     status_code=422,media_type="application/x-ndjson")
        try:
            scope,revision,previous=store.begin(request,tools)
        except FileNotFoundError:
            clients=tools.clients()
            if any(name.lower()==request.client_id.lower() for name in clients):
                return StreamingResponse(iter([packet("refused",text=REFUSAL)]),  # Same name, other case.
                                         status_code=403,media_type="application/x-ndjson")
            text=(f"No fixture data for client ID “{request.client_id}”. Check the spelling of the client ID."
                  if clients else
                  "No fixtures found. Set FIXTURES_DIR to the folder that contains the client folders, "
                  "then restart TraceIT.")
            return StreamingResponse(iter([packet("error",text=text)]),
                                     status_code=404,media_type="application/x-ndjson")
        except PermissionError:
            return StreamingResponse(iter([packet("refused",text=REFUSAL)]),
                                     status_code=403,media_type="application/x-ndjson")
        except FixtureValidationError as error:
            return StreamingResponse(iter([packet("error",text=str(error))]),
                                     status_code=422,media_type="application/x-ndjson")

        async def stream():
            active=lambda:store.active(request.session_id,revision)
            yield packet("progress",text="Continuing from saved evidence." if previous else "Checking the scoped fixture records.")
            await asyncio.sleep(0)
            try:
                if not active():
                    yield packet("redirected",text="A newer message took over this investigation.")
                    return
                for other in tools.clients():
                    if (other!=scope.client_id
                        and re.search(r"(?<![\w-])"+re.escape(other)+r"(?![\w-])",request.message,re.I)):
                        yield packet("refused",text=REFUSAL)
                        return
                reply=None if request.event_id else scope_reply(request.message,offline_only(model))
                if reply:
                    if store.answer(request.session_id,revision,dict(type="reply",text=reply)):
                        yield packet("reply",text=reply)
                    else:
                        yield packet("redirected",text="A newer message took over this investigation.")
                    return
                run=Investigation(tools,scope,previous,request.message)
                comparison=run.search()
                ga=run.pair("source_medium",source="google",medium="cpc")
                timeline=run.query("changes",(run.periods[0][0],run.periods[1][1]))
                events=run.evidence[timeline]["rows"]
                review=None
                edit,edit_note=select_event(request,events,scope,run.periods[1])
                lower=request.message.lower()
                if not edit and "report" in lower and run.reviews:
                    edit=next(reversed(run.reviews.values()))["event"]
                if edit:
                    review=run.review(edit,timeline)
                yield packet("progress",text="Compared Search totals, campaign contributions, GA4 paid traffic and account edits.")
                drilldowns={}
                rejected=[]

                async def run_tool(name, **args):
                    if name=="analysis":
                        try:
                            key=await run_in_threadpool(run.analyze,args.get("code",""),args.get("question",""))
                        except AnalysisError as error:
                            # Kept for the stream and the answer: why the checks stopped it. The model's code and
                            # question are not echoed, since hostile code may name another client.
                            reason=str(error)
                            for other in tools.clients():
                                if other!=scope.client_id:
                                    reason=re.sub(re.escape(other),"[another client]",reason,flags=re.I)
                            rejected.append(dict(reason=reason))
                            return {"error":str(error)}
                        item=run.evidence[key]
                        return {"source":key,"result":item["figures"]["result"],
                                "inputs":[{k:s[k] for k in ("dataset","start","end","filters","row_count")}
                                          for s in item["query"]["selections"]]}
                    lead=comparison["contributions"]
                    cid=lead[0]["campaign_id"] if lead else None
                    if name=="keyword":
                        ids=run.pair("keyword",campaign_id=cid)
                    elif name=="landing":
                        ids=run.pair("landing",source="google",medium="cpc")
                    elif name=="changes":
                        return {"event_count":len(events),"source":timeline}
                    elif name=="source_medium":
                        ids=ga
                    else:
                        ids=run.comparison["source_ids"]
                    if name in ("keyword","landing","device"):
                        drilldowns[name]=ids
                    return {"sources":ids,"totals":[run.evidence[key]["figures"]["total"] for key in ids]}

                for name,terms in {"keyword":("keyword",),"device":("device","mobile","desktop"),
                                   "landing":("landing","page")}.items():
                    if any(term in lower for term in terms):
                        await run_tool(name)
                if not previous and not drilldowns:
                    await run_tool("device")
                used_model = None
                costs = []
                steps = []
                if active():
                    used_model = await planner.steps(request.message,{"periods":run.periods,
                                        "model":model,
                                        "prior_context":bool(previous),
                                        "existing_evidence":list(previous.get("evidence",{})),
                                        "selected_edit":edit["change_type"] if edit else None,
                                        "costs":costs,"steps":steps},
                                        run_tool,active)
                public=await public_context(lower) if active() and any(
                    term in lower for term in ("public search","web search","outage")) else None
                if not active():
                    yield packet("redirected",text="A newer message took over this investigation.")
                    return
                if review:
                    for check in review["checks"]:
                        check["activity"]={key:run.activity[key] for key in check["evidence"]}
                for item in rejected:
                    yield packet("progress",text="Checks rejected a sandboxed analysis before publishing: "+item["reason"])
                if run.analyses:
                    yield packet("progress",text=f"Verified {len(run.analyses)} sandboxed analysis run(s).")
                answer=render(run,timeline,ga,review,drilldowns,public,request.message,run.analyses,
                              None if review else edit_note,rejected)
                saved=draft(answer,run) if "report" in lower or "draft" in lower else None
                final=dict(text=answer,comparison=run.comparison,timeline=events,review=review,
                           analyses=[dict(source=key,question=run.evidence[key]["query"]["question"],
                                          code=run.evidence[key]["query"]["code"],
                                          result=run.evidence[key]["figures"]["result"])
                                     for key in run.analyses],
                           sources={key:source_label(item) for key,item in run.evidence.items()},
                           causes=run.causes,rejected=rejected,
                           activity=run.activity,report_saved=bool(saved),public=public,
                           model=model,model_used=used_model,
                           planner_note=None if used_model or offline_only(model) else
                               (store.live_block() or "the proxy did not answer, or the budget reserve was reached"),
                           llm_cost=round(sum(costs),6) if costs else None,llm_calls=len(costs),llm_steps=steps,
                           summary=brief_answer(run,review,request.message,answer))
                if store.publish(request.session_id,revision,run.snapshot(),final,saved):
                    yield packet("final",**final)
                else:
                    yield packet("redirected",text="A newer message took over this investigation.")
            except PermissionError:
                yield packet("refused",text=REFUSAL)
            except FileNotFoundError:
                yield packet("error",text="A required fixture file is missing. Check the configured data directory.")
            except ValueError as error:
                yield packet("error",text=str(error))
            except (KeyError, TypeError, OSError):
                yield packet("error",text="Fixture data is incomplete or invalid for this investigation.")

        return StreamingResponse(stream(),media_type="application/x-ndjson",
                                 headers={"Cache-Control":"no-store","X-Accel-Buffering":"no"})

    return app


app=create_app()
