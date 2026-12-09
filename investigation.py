"""Evidence-backed investigation and bounded OpenAI-compatible LiteLLM planning."""
from datetime import date, timedelta
import hashlib
import json
import os
import re
import time

import httpx
from openai import AsyncOpenAI, OpenAIError, RateLimitError

from metrics import compare, daterange, event_day, verify

DEFAULT = (("2026-11-23","2026-11-29"),("2026-11-30","2026-12-06"))
OPS = ("campaign", "keyword", "device", "changes", "source_medium", "landing")
MODEL_CHOICES = (
    ("gpt-4.1-mini", "GPT-4.1 Mini"),
    ("gpt-5-mini", "GPT-5 Mini"),
    ("gpt-5.6-luna", "GPT-5.6 Luna"),
    ("gpt-5.4", "GPT-5.4"),
    ("gpt-5.4-pro", "GPT-5.4 Pro"),
    ("claude-haiku-5-5", "Claude Haiku 5.5"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
    ("claude-opus-5-5", "Claude Opus 5.5"),
    ("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite"),
    ("gemini-3.8-flash", "Gemini 3.8 Flash"),
    ("gemini-3.1-pro-preview", "Gemini 3.1 Pro Preview"),
)
DEFAULT_MODEL = "gpt-4.1-mini"
METHOD = ("(campaign spend change − baseline account CPA × campaign conversion change)"
          " / current account Search conversions. CPA = SUM(cost) / SUM(conversions).")
PUBLIC_QUERIES = {
    "outage": "Google Ads Google Analytics official status dashboard outage history",
    "bidding": "Google Ads Help Maximize Clicks Target CPA bidding strategies",
}


def periods_for(message, previous):
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", message)
    if dates:
        if len(dates) != 4:
            raise ValueError("Supply four ISO dates in baseline-start, baseline-end, current-start, current-end order.")
        for day in dates:
            date.fromisoformat(day)
        if dates != sorted(dates) or dates[1] >= dates[2]:
            raise ValueError("Supply two ordered, non-overlapping comparison periods.")
        return [dates[:2], dates[2:]]
    return previous.get("periods", DEFAULT)


class Investigation:
    def __init__(self, tools, scope, previous, message):
        self.tools, self.scope = tools, scope
        self.periods = periods_for(message, previous)
        self.evidence = previous.get("evidence", {}).copy()
        self.reviews = previous.get("reviews", {}).copy() if previous.get("periods")==list(map(list,self.periods)) else {}
        self.activity = {}
        self.comparison = None

    def query(self, dataset, period, **filters):
        identity = json.dumps([dataset, period, filters], sort_keys=True)
        key = hashlib.sha256(identity.encode()).hexdigest()[:12]
        if key not in self.activity:
            self.activity[key] = "Reused session evidence" if key in self.evidence else "Fresh query"
        if key not in self.evidence:
            scope = self.scope
            self.evidence[key] = self.tools.query(
                scope, client_id=scope.client_id, google_ads_customer_id=scope.google_ads_customer_id,
                ga4_property=scope.ga4_property, dataset=dataset, start=period[0], end=period[1], **filters)
        return key

    def pair(self, dataset, **filters):
        return [self.query(dataset, period, **filters) for period in self.periods]

    def search(self):
        ids = self.pair("campaign")
        left,right = [self.evidence[key]["rows"] for key in ids]
        self.comparison = dict(source_ids=ids, method=METHOD, figures=compare(left,right,self.periods))
        return self.comparison["figures"]

    def review(self, event, timeline):
        cid = next((r["campaign_id"] for key in self.comparison["source_ids"]
                    for r in self.evidence[key]["rows"]
                    if r["campaign_name"] == event["resource_name"]), None)
        evidence = [timeline,*self.comparison["source_ids"]]
        edit_day = date.fromisoformat(event_day(event,self.scope.timezone))
        start,end = map(date.fromisoformat,self.periods[1])
        before_after = []
        checks = [
            dict(label="Original change and overlapping edits", evidence=[timeline]),
            dict(label="Weekly Search contribution and campaign scope", evidence=self.comparison["source_ids"]),
        ]
        if cid is not None:
            windows = [(start,min(end,edit_day-timedelta(days=1))),
                       (max(start,edit_day+timedelta(days=1)),end)]
            for low,high in windows:
                if low <= high:
                    key = self.query("campaign",(low.isoformat(),high.isoformat()),campaign_id=cid)
                    evidence.append(key)
                    before_after.append(key)
            checks.append(dict(label="Full days before and after the edit; event day excluded",
                               evidence=before_after))
        overlap = [row["change_event_id"] for row in self.evidence[timeline]["rows"]
                   if row != event and event_day(row,self.scope.timezone) >= self.periods[1][0]]
        if edit_day > end:
            verdict = "ruled out"
            reason = "The edit occurred after the comparison period."
        else:
            verdict = "cannot be determined"
            reason = ("The timing check is observational. Day-of-week differences, conversion lag, "
                      "and concurrent changes are uncontrolled. The campaign contribution measures "
                      "where CPA moved; the edit's incremental effect is unknown.")
        result = dict(event=event, event_day=edit_day.isoformat(), campaign_id=cid,
                      scope=event["resource_name"], verdict=verdict, reason=reason, checks=checks,
                      overlap=overlap, evidence=evidence, before_after=before_after,
                      what_would_change="A controlled bidding comparison or credible matched control, "
                      "mature conversion data, and confirmation of tracking and overlapping edits.")
        self.reviews[event["change_event_id"]] = result
        return result

    def snapshot(self):
        return dict(periods=self.periods, evidence=self.evidence, reviews=self.reviews,
                    comparison=self.comparison)


class Planner:
    def __init__(self, reserve):
        self.reserve = reserve
        self.key = os.getenv("LLM_API_KEY")
        self.model = os.getenv("LLM_MODEL",DEFAULT_MODEL)
        self.endpoint = os.getenv("LLM_BASE_URL","https://litellm.internal.getspike.co/")

    async def steps(self, message, context, run_tool, active):
        model = context.get("model", self.model)
        if not self.key or model == "offline":
            for name in OPS:
                if name in message.lower():
                    await run_tool(name)
            return
        schema = [{"type":"function","function":{"name":"inspect_metrics",
                  "description":"Run a scoped data check and summarize available metrics.",
                  "parameters":{"type":"object","properties":{"dataset":{"type":"string","enum":list(OPS)}},
                                "required":["dataset"],"additionalProperties":False}}}]
        messages = [
            {"role":"system","content":"Plan Ads/GA4 checks using inspect_metrics. Choose relevant drill-downs. "
             "Use prior context. Never propose another client, make causal claims, or write user-facing figures. "
             "Finish when further checks are unnecessary."},
            {"role":"user","content":json.dumps({"message":message[:1800],"context":context})},
        ]
        used_model = None
        async with AsyncOpenAI(api_key=self.key,base_url=self.endpoint, max_retries=0,timeout=12) as llm:
            for _ in range(3):
                if not active() or not self.reserve():
                    return used_model
                try:
                    completion = await llm.chat.completions.create(
                        model=model, messages=messages, tools=schema, max_completion_tokens=300)
                except RateLimitError:
                    self.reserve(backoff=True)
                    return used_model
                except (httpx.HTTPError, OpenAIError):
                    return used_model
                used_model = model
                reply = completion.choices[0].message
                calls = reply.tool_calls or []
                if not calls or not active():
                    return used_model
                messages.append(reply.model_dump(exclude_none=True))
                for call in calls:
                    try:
                        args = json.loads(call.function.arguments)
                        name = args["dataset"]
                        if call.function.name != "inspect_metrics" or set(args)!={"dataset"} or name not in OPS:
                            raise ValueError
                        output = await run_tool(name)
                    except (ValueError, KeyError, TypeError):
                        output = {"error":"Invalid scoped tool arguments"}
                    messages.append({"role":"tool","tool_call_id":call.id,
                                     "content":json.dumps(output)[:1500]})
        return used_model


async def public_context(message):
    lower = message.lower()
    topic = "outage" if "outage" in lower else "bidding"
    key = os.getenv("SERPER_API_KEY")
    if not key:
        return {"query":PUBLIC_QUERIES[topic],"results":[],"status":"Public search is unconfigured."}
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.post("https://google.serper.dev/search",headers={"X-API-KEY":key},
                                         json={"q":PUBLIC_QUERIES[topic],"num":3})
            response.raise_for_status()
            return {"query":PUBLIC_QUERIES[topic],"status":"Public context only",
                    "results":[{k:r.get(k,"") for k in ("title","link","snippet")}
                               for r in response.json().get("organic",[])[:3]]}
    except (httpx.HTTPError,ValueError):
        return {"query":PUBLIC_QUERIES[topic],"results":[],"status":"Public search unavailable."}


def number(value, signed=False):
    if value is None:
        return "unavailable"
    if abs(value)<1e-9:
        value=0
    return format(value,"+,.2f" if signed else ",.2f")


def cite(*ids):
    return " ".join("["+key+"]" for key in ids)


def missing_query_dates(item):
    query = item["query"]
    return daterange((query["start"], query["end"])) - {row["date"] for row in item["rows"]}


def brief_answer(run, review, message, full_answer):
    """Summarize already-verified results without copying the audit trail into chat."""
    figures = run.comparison["figures"]
    sources = cite(*run.comparison["source_ids"])
    currency = run.scope.currency
    periods = " vs ".join(" to ".join(period) for period in reversed(run.periods))
    if figures["delta"] is None:
        missing = [day for window in figures["coverage"] for day in window]
        detail = ("Missing Search dates: " + ", ".join(missing) + "." if missing
                  else "At least one period has no recorded conversions.")
        return dict(headline="Search CPA comparison unavailable", detail=detail+" "+sources,
                    takeaway="We need complete Search cost and conversion data before quantifying the change. "+sources,
                    periods=periods)

    baseline = number(figures["baseline"]["cpa"])
    current = number(figures["current"]["cpa"])
    delta = figures["delta"]
    direction = "rose" if delta >= .005 else "fell" if delta <= -.005 else "held steady"
    change = figures["percent"]
    headline = f"Search CPA {direction} · {currency} {baseline} → {currency} {current}"
    if change is not None and abs(change) >= .005:
        headline += f" ({number(change, True)}%)"
    headline += " " + sources
    lead = figures["contributions"][0]
    detail = (
        f"{lead['name']} had the largest measured impact "
        f"({currency} {number(lead['contribution'], True)} per conversion). {sources}"
        if abs(lead["contribution"]) >= .005 else
        f"No campaign contribution reached one cent per conversion. {sources}"
    )
    takeaway = (
        f"Search CPA {direction}. We’re checking whether account edits or other factors explain the movement. {sources}"
        if direction != "held steady" else f"Search CPA was essentially unchanged at the displayed precision. {sources}"
    )
    if review:
        event_source = cite(review["evidence"][0])
        verdict = review["verdict"]
        edit = review["event"]
        detail = f"**Edit verdict: {verdict}.** {edit['resource_name']}, {review['event_day']}. {event_source}"
        takeaway = (
            "The timing check cannot establish whether the edit drove the change. "
            if verdict == "cannot be determined" else review["reason"] + " "
        ) + cite(*review["evidence"])
    question = message.lower()
    focus_labels = (("keyword", "**Keyword/device detail"), ("landing", "**Landing page detail"),
                    ("device", "**Device detail"), ("outage", "**Platform outage"),
                    ("tracking", "**Tracking or attribution change"))
    selected = next((label for term,label in focus_labels if term in question), None)
    focus = next((line for line in full_answer.split("\n\n") if selected and line.startswith(selected)), None)
    return dict(headline=headline, detail=detail, takeaway=takeaway, periods=periods, focus=focus)


def render(run, timeline, ga, review, drilldowns, public=None, message=""):
    verify(run.evidence,run.comparison)
    current = run.comparison["figures"]
    prior,new = current["baseline"],current["current"]
    ads = run.comparison["source_ids"]
    currency = run.scope.currency
    baseline,latest = [" to ".join(period) for period in run.periods]
    lines = [f"**Search CPA | {latest} versus {baseline}**"]
    if any(current["coverage"]):
        missing_dates = ", ".join(day for window in current["coverage"] for day in window)
        lines.append(f"**Comparison unavailable:** Search records are missing for {missing_dates}. {cite(*ads)}")
    else:
        lines.append(f"{currency} {number(prior['cpa'])} → {currency} {number(new['cpa'])}. "
                     f"Spend {number(prior['cost'])} → {number(new['cost'])}; "
                     f"Ads conversions {number(prior['conversions'])} → {number(new['conversions'])}. {cite(*ads)}")
    if current["delta"] is None and not any(current["coverage"]):
        lines.append("**Cannot be determined:** a period has missing data or zero conversions. "
                     f"Missing Search dates: {current['coverage']}. {cite(*ads)}")
    elif current["delta"] is not None:
        lines.extend([f"**Measured change:** {currency} {number(current['delta'],True)} "
                      f"({number(current['percent'],True)}%). {cite(*ads)}",
                      "**Supported — measured campaign contributions**"])
        for item in current["contributions"]:
            a,b=item["baseline"],item["current"]
            lines.append(f"• {item['name']}: {currency} {number(item['contribution'],True)} per conversion. "
                         f"Spend {number(a['cost'])} → {number(b['cost'])}; "
                         f"conversions {number(a['conversions'])} → {number(b['conversions'])}. {cite(*ads)}")
        lines.append(f"Unexplained arithmetic remainder: {currency} {number(current['remainder'])}. "
                     f"Values are rounded for display. {cite(*ads)}")
    paid = [run.evidence[key]["figures"]["total"] for key in ga]
    ga_missing = sorted(set().union(*(missing_query_dates(run.evidence[key]) for key in ga)))
    lines.append("**GA4 paid Google cross-check** · session_source = google AND session_medium = cpc.")
    if ga_missing:
        lines.append(f"The GA4 comparison is incomplete. No paid Google rows were supplied for "
                     f"{', '.join(ga_missing)}. {cite(*ga)}")
    else:
        lines.append(f"Sessions {number(paid[0]['sessions'])} → {number(paid[1]['sessions'])}; "
                     f"key events {number(paid[0]['key_event_conversions'])} → {number(paid[1]['key_event_conversions'])}; "
                     f"purchase revenue {currency} {number(paid[0]['purchase_revenue'])} → {number(paid[1]['purchase_revenue'])}. {cite(*ga)}")
        if not any(current["coverage"]) and [item["key_event_conversions"] for item in paid] != [prior["conversions"],new["conversions"]]:
            lines.append("GA4 key events and Ads Search conversions differ. GA4 here has no Ads "
                         f"campaign-type filter and uses its own attribution and event definitions. {cite(*ads,*ga)}")
    for name,ids in drilldowns.items():
        label, metric = {"keyword":("Keyword/device","cost"),"landing":("Landing page","sessions"),
                         "device":("Device","cost")}[name]
        if any(missing_query_dates(run.evidence[key]) for key in ids):
            lines.append(f"**{label} detail unavailable** · records are missing on one or more dates. {cite(*ids)}")
            continue
        dataset = run.evidence[ids[0]]["query"]["dataset"]
        groups = []
        for key in ids:
            source = run.evidence[key]
            group = {}
            for row in source["figures"]["groups"]:
                dims = row["dimensions"]
                if name=="keyword":
                    name_key = f"{dims['keyword']} · {dims['match_type']} · {dims['device']}"
                else:
                    name_key = dims["landing_page" if dataset=="landing" else "device"]
                value = row["values"][metric]
                if value is not None:
                    group[name_key]=group.get(name_key,0)+value
            groups.append(group)
        a,b=groups
        names=sorted(a.keys()|b.keys(),key=lambda key:abs(b.get(key,0)-a.get(key,0)),reverse=True)[:3]
        summary="; ".join(f"{key} {number(a.get(key))} → {number(b.get(key))}" for key in names)
        lines.append(f"**{label} detail** · {metric}: {summary or 'unavailable'}. "
                     f"This view is excluded from the campaign contribution sum. {cite(*ids)}")
    events=run.evidence[timeline]["rows"]
    lines.append(f"**Account edits — cannot be determined from edit history alone.** "
                 f"Open an edit in Cause Review to inspect timing and scope. {cite(timeline)}"
                 if events else f"No account edits recorded in the current window. {cite(timeline)}")
    if review:
        edit=review["event"]
        lines.append(f"**Cause Review — {review['verdict']}** · {edit['resource_name']}, "
                     f"{review['event_day']}: {edit['old_value']} → {edit['new_value']}. {cite(timeline)}")
        ids=review["before_after"]
        if ids:
            samples=[run.evidence[key] for key in ids]
            parts=[f"{item['query']['start']} to {item['query']['end']}: "
                   + ("CPA unavailable for incomplete window" if missing_query_dates(item)
                    else f"{currency} {number(item['figures']['total']['cpa'])} CPA") for item in samples]
            lines.append("Full-day timing check · "+"; ".join(parts)+". "+cite(*ids))
        lines.append(review["reason"]+" "+cite(*review["evidence"]))
        lines.append("Evidence that would change the verdict: "+review["what_would_change"])
    question=message.lower()
    hypotheses=[
        (("outage",),"Platform outage",
         "Neither fixture contains platform incident logs. A public incident would still need a confirmed overlap with the affected scope.",(*ads,*ga)),
        (("seasonality","competitor promotion"),"Market effects",
         "These records show performance changes. A matched historical comparison or an external market signal would be needed to attribute the movement.",tuple(ads)),
        (("tracking","attribution"),"Tracking or attribution change",
         "Differences between Ads conversions and GA4 key events are insufficient to identify a tracking change. Verify conversion action settings and event instrumentation.",(*ads,*ga,timeline)),
        (("landing page","website issue"),"Landing page issue",
         "GA4 shows the paid Google landing-page mix. A page failure or campaign-specific impact requires more granular diagnostics.",tuple(drilldowns.get("landing",ga))),
    ]
    for terms,label,reason,ids in hypotheses:
        if any(term in question for term in terms):
            lines.append(f"**{label} — cannot be determined.** {reason} {cite(*ids)}")
    if public:
        lines.append("**Public context** · "+public["status"]+" Query: "+public["query"])
        lines.extend(f"• {item['title']} — {item['link']}" for item in public["results"])
    lines.append("**What to tell the client**")
    if current["delta"] is None:
        lines.append(f"We need complete Search cost and conversion data before quantifying the change. {cite(*ads)}")
    else:
        leading = current["contributions"][0]
        lines.append(f"Search CPA moved from {currency} {number(prior['cpa'])} to "
                     f"{currency} {number(new['cpa'])}. {leading['name']} had the largest measured "
                     f"impact ({currency} {number(leading['contribution'],True)} per conversion). "
                     f"We're checking whether edits, conversion lag, or other factors explain the movement. "
                     f"{cite(*ads,timeline)}")
    return "\n\n".join(lines)
