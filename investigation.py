"""Evidence-backed investigation and bounded OpenAI-compatible LiteLLM planning."""
from datetime import date, timedelta
import hashlib
import json
import os
import re
import time

import httpx
from openai import AsyncOpenAI, OpenAIError, RateLimitError

from metrics import consistency, display_safe, FILES, compare, daterange, event_day, verify
from sandbox import ALLOWED_MODULES, AnalysisError, run_verified

# Interview fixtures only; used when no client data is available to derive "last week".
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
REPAIR_MODEL = "gpt-5.4"  # Used only to repair sandbox code that failed; set LLM_REPAIR_MODEL="" to turn off.
METHOD = ("(campaign spend change − baseline account CPA × campaign conversion change)"
          " / current account Search conversions. CPA = SUM(cost) / SUM(conversions). Each contribution splits"
          " exactly into efficiency (current cost − current conversions × the campaign's baseline CPA) / current"
          " conversions, and mix (the rest: conversions shifting toward a campaign dearer or cheaper than the"
          " baseline account CPA).")
ANALYSIS_DATASETS = ("campaign", "keyword", "changes", "source_medium", "landing")
ANALYSIS_GUIDE = (
    "For a question the inspect_metrics checks cannot answer, call run_analysis with Python. "
    "The code runs in an isolated sandbox holding only this session's client rows. Call "
    "select(dataset, start=None, end=None, **equality_filters) to get rows as dicts; a list value "
    "means 'one of'. Datasets: campaign (all campaign types: filter campaign_type='SEARCH' for "
    "Search; fields include cost, conversions, clicks, impressions, conversions_value, device, "
    "search_impression_share, search_budget_lost_impression_share, search_rank_lost_impression_share), "
    "keyword (Search only: keyword, match_type, ad_group, device, cost, conversions, clicks, impressions), "
    "changes (change_event_id, timestamp_utc, local_date, resource_type, resource_name, change_type, "
    "old_value, new_value), source_medium and landing (GA4: session_source, session_medium, "
    "landing_page, sessions, key_event_conversions, purchase_revenue; filter session_source='google', "
    "session_medium='cpc' for paid Google). PERIODS = {'baseline':[start,end],'current':[start,end]}. "
    "Impression-share fields are fractions per row and are null outside Search campaigns: filter "
    "campaign_type='SEARCH', skip nulls, and weight shares by impressions (never sum shares). "
    "Ratios must be ratios of sums. Pass dates and filters to select() rather than filtering in "
    "Python, so the cited source rows are exactly the rows used. Never type data values into the code: "
    "every figure must come from select(); code that reads no rows or embeds numeric tables is rejected. "
    "Imports allowed: " + ", ".join(ALLOWED_MODULES) + ". No files, network, print, classes, "
    "underscore attributes or getattr. Assign result = a dict of scalars (<=12 keys) or a list of "
    "<=50 such dicts. The server shows the result, filters, source rows and code to the user, so "
    "never restate figures yourself."
)
# A weekly CPA move smaller than this is reported as stable rather than explained as a rise or fall.
MATERIAL_PERCENT = 5.0
# Edits that change how conversions are measured rather than how campaigns perform.
MEASUREMENT_TERMS = ("COUNTING", "ATTRIBUTION", "CONVERSION", "TRACKING", "TAG")
EDIT_LABELS = {
    "COUNTING_TYPE": "conversion counting", "ATTRIBUTION_MODEL": "attribution model",
    "BIDDING_STRATEGY": "bidding strategy", "BIDDING_STRATEGY_TARGET": "bidding target",
    "CPC_BID": "CPC bid", "DAILY_BUDGET": "daily budget", "FINAL_URL": "final URL",
    "AD_COPY": "ad copy", "KEYWORD_ADDED": "keyword added", "KEYWORD_PAUSED": "keyword paused",
}


def is_measurement_edit(event):
    return (event.get("resource_type") == "CONVERSION_ACTION"
            or any(term in (event.get("change_type") or "") for term in MEASUREMENT_TERMS))


def describe_edit(event, timezone):
    label = EDIT_LABELS.get(event["change_type"], event["change_type"].lower().replace("_", " "))
    old, new = (event.get("old_value") or "").strip(), (event.get("new_value") or "").strip()
    values = f" ({old} → {new})" if old and new else f" ({old or new})" if old or new else ""
    return f"{label} on {event['resource_name']}{values}, {event_day(event, timezone)}"


def counting_direction(event):
    """+1 if the edit should count more conversions, -1 fewer, 0 when the direction is unknown."""
    old, new = (event.get("old_value") or "").upper(), (event.get("new_value") or "").upper()
    if "MANY_PER_CLICK" in old and "ONE_PER_CLICK" in new:
        return -1
    if "ONE_PER_CLICK" in old and "MANY_PER_CLICK" in new:
        return 1
    return 0


def percent_label():
    return f"{MATERIAL_PERCENT:g}%"


def percent_change(before, after):
    return None if not before else (after - before) / before * 100


def measurement_findings(run, timeline, ga):
    """Tracking edits inside the compared weeks, tested against the GA4 paid-traffic trend."""
    events = run.evidence[timeline]["rows"]
    figures = run.comparison["figures"]
    tz = run.scope.timezone
    ads_change = ga_change = None
    if figures["delta"] is not None and not any(missing_query_dates(run.evidence[key]) for key in ga):
        ads_change = percent_change(figures["baseline"]["conversions"], figures["current"]["conversions"])
        paid = [run.evidence[key]["figures"]["total"]["key_event_conversions"] for key in ga]
        ga_change = percent_change(*paid)
    findings = []
    for event in events:
        if not is_measurement_edit(event):
            continue
        direction = counting_direction(event)
        gap = None if ads_change is None or ga_change is None else ads_change - ga_change
        supported = bool(direction and gap is not None and gap * direction > 0
                         and abs(gap) >= MATERIAL_PERCENT)
        overlaps = [other for other in events if other is not event and not is_measurement_edit(other)
                    and (event_day(other, tz) >= run.periods[1][0]) == (event_day(event, tz) >= run.periods[1][0])]
        findings.append(dict(event=event, verdict="supported" if supported else "cannot be determined",
                             ads_change=ads_change, ga_change=ga_change, direction=direction, overlaps=overlaps))
    return findings


GAP_SHIFT = 10.0  # Percent change in the GA4-to-Ads conversion ratio that TraceIT flags as a tracking signal.


def gap_trend(run, ga):
    """GA4 paid key events as a share of Ads Search conversions, each week. A steady share suggests both
    systems counted the same way in both weeks; a jump is a tracking signal worth checking first."""
    figures = run.comparison["figures"]
    if figures["delta"] is None or any(missing_query_dates(run.evidence[key]) for key in ga):
        return None
    paid = [run.evidence[key]["figures"]["total"]["key_event_conversions"] for key in ga]
    ads = [figures["baseline"]["conversions"], figures["current"]["conversions"]]
    if not all(ads) or None in paid:
        return None
    shares = [100 * g / a for g, a in zip(paid, ads)]
    shift = percent_change(*shares)
    return dict(shares=shares, shift=shift, moved=shift is not None and abs(shift) >= GAP_SHIFT)


def premise_note(message, figures):
    """Correct a question that assumes a direction the data does not show."""
    text = message.lower()
    asks_rise = re.search(r"\b(rise|rose|risen|increase[sd]?|(go|goes|went|gone|going) up|higher|jump(ed)?|spike[sd]?|worse)\b", text)
    asks_fall = re.search(r"\b(fall|fell|drop(ped)?|decrease[sd]?|(go|goes|went|gone|going) down|lower|improve[sd]?|better)\b", text)
    pct = figures.get("percent")
    if figures.get("delta") is None or pct is None or not (asks_rise or asks_fall):
        return None
    material = abs(pct) >= MATERIAL_PERCENT
    if asks_rise and (pct <= 0 or not material):
        actual = "fell" if pct < 0 else "rose"
    elif asks_fall and (pct >= 0 or not material):
        actual = "rose" if pct > 0 else "fell"
    else:
        return None
    size = "only " if not material and (actual == "rose") == bool(asks_rise) else ""
    asked = "rise" if asks_rise else "fall"
    contradicted = (actual == "rose") != bool(asks_rise)
    return (f"Search CPA {size}{actual} {number(abs(pct))}% in this comparison"
            + ("" if material else f", below the {percent_label()} threshold TraceIT treats as a material weekly move")
            + (f"; it did not {asked}. The findings below explain why it {actual}." if contradicted and material
               else "."))


PUBLIC_QUERIES = {
    "outage": "Google Ads Google Analytics official status dashboard outage history",
    "bidding": "Google Ads Help Maximize Clicks Target CPA bidding strategies",
}


def last_full_weeks(end_day):
    """'Last week' is the latest complete Monday-Sunday week on or before end_day; baseline is the week before."""
    end = date.fromisoformat(end_day)
    sunday = end - timedelta(days=(end.weekday() + 1) % 7)
    weeks = [(sunday - timedelta(days=13), sunday - timedelta(days=7)), (sunday - timedelta(days=6), sunday)]
    return [[start.isoformat(), stop.isoformat()] for start, stop in weeks]


def periods_for(message, previous, default=lambda: [list(p) for p in DEFAULT]):
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", message)
    if dates:
        if len(dates) != 4:
            raise ValueError("Supply four ISO dates in baseline-start, baseline-end, current-start, current-end order.")
        for day in dates:
            date.fromisoformat(day)
        if dates != sorted(dates) or dates[1] >= dates[2]:
            raise ValueError("Supply two ordered, non-overlapping comparison periods.")
        return [dates[:2], dates[2:]]
    return previous["periods"] if previous.get("periods") else default()


class Investigation:
    def __init__(self, tools, scope, previous, message):
        self.tools, self.scope = tools, scope
        self.periods = periods_for(message, previous, self.default_periods)
        self.evidence = previous.get("evidence", {}).copy()
        self.reviews = previous.get("reviews", {}).copy() if previous.get("periods")==list(map(list,self.periods)) else {}
        self.activity = {}
        self.comparison = None
        self.analyses = []
        self.causes = []
        self._analysis_inputs = None

    def default_periods(self):
        """Derive 'last week' from this client's data range instead of a fixed calendar date."""
        end_day = self.tools.read(self.scope.client_id, "meta").get("data_end")
        try:
            if not isinstance(end_day, str) or date.fromisoformat(end_day).isoformat() != end_day:
                raise ValueError
        except ValueError:
            scope = self.scope
            rows = self.tools.query(
                scope, client_id=scope.client_id, google_ads_customer_id=scope.google_ads_customer_id,
                ga4_property=scope.ga4_property, dataset="campaign", start="0001-01-01",
                end="9999-12-31", search_only=False)["rows"]
            if not rows:
                raise ValueError("No campaign data is available to define last week.") from None
            end_day = max(row["date"] for row in rows)
        return last_full_weeks(end_day)

    def query(self, dataset, period, **filters):
        scope = self.scope
        identity = json.dumps([scope.client_id, scope.google_ads_customer_id, scope.ga4_property,
                               dataset, period, filters], sort_keys=True)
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

    def analysis_inputs(self):
        """Load every dataset for this session's client through the scoped query tool."""
        if self._analysis_inputs is None:
            scope, data = self.scope, {}
            for dataset in ANALYSIS_DATASETS:
                item = self.tools.query(
                    scope, client_id=scope.client_id, google_ads_customer_id=scope.google_ads_customer_id,
                    ga4_property=scope.ga4_property, dataset=dataset, start="0001-01-01",
                    end="9999-12-31", search_only=False)
                rows = item["rows"]
                if dataset == "changes":
                    rows = [dict(row, local_date=event_day(row, scope.timezone)) for row in rows]
                data[dataset] = dict(file=item["query"]["file"], account_id=item["query"]["account_id"],
                                     date_field="local_date" if dataset == "changes" else "date",
                                     id_field="change_event_id" if dataset == "changes" else "row_id",
                                     rows=rows)
            self._analysis_inputs = data
        return self._analysis_inputs

    def analyze(self, code, question=""):
        """Run model-written code in the sandbox and keep it as cited evidence."""
        identity = json.dumps([self.scope.client_id, "analysis", code, self.periods], sort_keys=True)
        key = hashlib.sha256(identity.encode()).hexdigest()[:12]
        if key in self.evidence:
            self.activity.setdefault(key, "Reused session evidence")
        else:
            data = self.analysis_inputs()
            periods = dict(baseline=list(self.periods[0]), current=list(self.periods[1]))
            output = run_verified(code, data, periods, self.scope.currency, self.scope.timezone)
            selections = [dict(dataset=item["dataset"], file=data[item["dataset"]]["file"],
                               account_id=data[item["dataset"]]["account_id"], start=item["start"],
                               end=item["end"], filters=item["filters"], row_count=len(item["row_ids"]))
                          for item in output["selections"]]
            starts = [item["start"] for item in selections if item["start"]]
            ends = [item["end"] for item in selections if item["end"]]
            query = dict(dataset="analysis", tool="run_analysis", file="Sandboxed analysis (Python)",
                         client_id=self.scope.client_id,
                         google_ads_customer_id=self.scope.google_ads_customer_id,
                         ga4_property=self.scope.ga4_property, question=question[:300],
                         start=min(starts) if starts else "all data", end=max(ends) if ends else "all data",
                         periods=periods, selections=selections, code=code,
                         verification="Executed twice in fresh isolated processes with identical results; "
                                      "every select() call was replayed on the scoped rows by the server.")
            rows = [dict(dataset=item["dataset"], row_id=row_id)
                    for item in output["selections"] for row_id in item["row_ids"]]
            self.evidence[key] = dict(query=query, rows=rows, figures=dict(result=output["result"]))
            self.activity[key] = "Fresh sandboxed analysis"
        if key not in self.analyses:
            self.analyses.append(key)
        return key

    def snapshot(self):
        return dict(periods=self.periods, evidence=self.evidence, reviews=self.reviews,
                    comparison=self.comparison)


# Live calls stop when less than this much of the key's budget is left.
BUDGET_RESERVE = 0.50
_budget_cache = {}


async def budget_status():
    """The LiteLLM key's real spend and budget from the proxy, cached for a minute. None when unavailable."""
    key = os.getenv("LLM_API_KEY")
    if not key:
        return None
    now = time.monotonic()
    if _budget_cache.get("until", 0) > now:
        return _budget_cache["value"]
    base = os.getenv("LLM_BASE_URL", "https://litellm.internal.getspike.co/").rstrip("/")
    value = None
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            response = await client.get(base + "/key/info", headers={"Authorization": "Bearer " + key})
            response.raise_for_status()
            info = response.json().get("info", {})
            spend, budget = info.get("spend"), info.get("max_budget")
            if isinstance(spend, (int, float)):
                value = dict(spend=float(spend), max_budget=float(budget) if isinstance(budget, (int, float)) else None)
    except (httpx.HTTPError, ValueError):
        value = None
    _budget_cache.update(value=value, until=now + 60)
    return value


def note_spend(cost):
    """Keep the cached spend current between proxy reads."""
    if _budget_cache.get("value") and cost:
        _budget_cache["value"]["spend"] += cost


class Planner:
    def __init__(self, reserve):
        self.reserve = reserve
        self.key = os.getenv("LLM_API_KEY")
        self.model = os.getenv("LLM_MODEL",DEFAULT_MODEL)
        self.endpoint = os.getenv("LLM_BASE_URL","https://litellm.internal.getspike.co/")
        self.repair_model = os.getenv("LLM_REPAIR_MODEL", REPAIR_MODEL)

    async def steps(self, message, context, run_tool, active):
        costs = context.pop("costs", [])
        steps_used = context.pop("steps", [])
        model = context.get("model", self.model)
        if not self.key or model == "offline":
            for name in OPS:
                if name in message.lower():
                    await run_tool(name)
            return
        schema = [{"type":"function","function":{"name":"inspect_metrics",
                  "description":"Run a standard scoped check for the comparison periods. It returns only totals of "
                  "cost, conversions, clicks and impressions with CPA, CPC and CVR (Ads), or sessions, key events "
                  "and purchase revenue (GA4), or the edit count (changes). It does not return impression share, "
                  "conversion value, ROAS, daily trends, per-day or per-edit-window figures, or any other field.",
                  "parameters":{"type":"object","properties":{"dataset":{"type":"string","enum":list(OPS)}},
                                "required":["dataset"],"additionalProperties":False}}},
                  {"type":"function","function":{"name":"run_analysis",
                  "description":"Run Python in an isolated sandbox over this client's rows. " + ANALYSIS_GUIDE,
                  "parameters":{"type":"object","properties":{
                      "question":{"type":"string","description":"The question this code answers, in plain words."},
                      "code":{"type":"string","description":"Python that assigns `result`."}},
                      "required":["question","code"],"additionalProperties":False}}}]
        messages = [
            {"role":"system","content":"Plan Ads/GA4 checks. The server has already run the Search CPA comparison, "
             "campaign contributions, GA4 paid cross-check and edit timeline, so do not repeat those checks. "
             "Use inspect_metrics for keyword, device or landing-page drill-downs. If the question needs any metric "
             "or cut inspect_metrics does not return, call run_analysis in your first reply, and fix the code if "
             "the tool returns an error. Never call the same check twice. "
             "Use prior context. Never propose another client, make causal claims, or write user-facing figures. "
             "Finish when further checks are unnecessary."},
            {"role":"user","content":json.dumps({"message":message[:1800],"context":context})},
        ]
        used_model = None
        seen = {}
        rounds, repair_pending = 0, False
        async with AsyncOpenAI(api_key=self.key,base_url=self.endpoint, max_retries=0,timeout=12) as llm:
            # Three planning rounds, plus one repair round if the last one ended with a sandbox error.
            while rounds < 3 or (rounds == 3 and repair_pending):
                rounds += 1
                # Model per step: the chosen (usually cheap) model plans and writes code; only a round that
                # must repair failed sandbox code goes to the stronger repair model. Most turns never pay for it.
                step_model = self.repair_model if repair_pending and self.repair_model not in ("", model) else model
                repair_pending = False
                if not active() or not self.reserve():
                    return used_model
                budget = await budget_status()
                if budget and budget["max_budget"] and budget["spend"] >= budget["max_budget"] - BUDGET_RESERVE:
                    return used_model  # Budget guard: keep the last of the key's budget unspent.
                try:
                    raw = await llm.chat.completions.with_raw_response.create(
                        model=step_model, messages=messages, tools=schema, max_completion_tokens=1200)
                    completion = raw.parse()
                    try:
                        cost = float(raw.headers.get("x-litellm-response-cost") or 0)
                    except ValueError:
                        cost = 0.0
                    costs.append(cost)
                    steps_used.append(dict(model=step_model, purpose="repair" if step_model != model else "plan",
                                           cost=round(cost, 6)))
                    note_spend(cost)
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
                        if call.function.name == "run_analysis":
                            if not set(args) <= {"question","code"} or not isinstance(args.get("code"),str):
                                raise ValueError
                            output = await run_tool("analysis", code=args["code"],
                                                    question=str(args.get("question","")))
                            repair_pending = repair_pending or "error" in output
                        else:
                            name = args["dataset"]
                            if call.function.name != "inspect_metrics" or set(args)!={"dataset"} or name not in OPS:
                                raise ValueError
                            if name in seen:
                                output = {"note":f"{name} was already checked this turn; reuse the earlier result.",
                                          "sources":seen[name]}
                            else:
                                output = await run_tool(name)
                                seen[name] = output.get("sources", output.get("source"))
                    except (ValueError, KeyError, TypeError):
                        output = {"error":"Invalid scoped tool arguments"}
                    messages.append({"role":"tool","tool_call_id":call.id,
                                     "content":json.dumps(output)[:3000]})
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


def split_line(figures, currency, tracking=False):
    """Efficiency versus mix for the whole change, and the what-if for the lead campaign."""
    efficiency, mix = figures["efficiency"], figures["mix"]
    if efficiency * figures["delta"] < 0 < mix * figures["delta"]:
        cause = ("a mix shift: campaigns became cheaper per conversion, but conversions moved toward costlier ones"
                 if figures["delta"] > 0 else
                 "a mix shift: campaigns became dearer per conversion, but conversions moved toward cheaper ones")
    elif abs(efficiency) >= abs(mix):
        cause = (f"mostly campaigns getting {'more expensive' if efficiency > 0 else 'cheaper'} per conversion")
    else:
        cause = (f"mostly conversions shifting toward {'costlier' if mix > 0 else 'cheaper'} campaigns")
    text = (f"**Efficiency versus mix:** efficiency {currency} {number(efficiency, True)}, mix "
            f"{currency} {number(mix, True)} per conversion, so the change is {cause}.")
    lead = what_if_campaign(figures)
    if lead:
        text += (f" If {lead['name']} had kept its baseline cost per conversion, Search CPA would be "
                 f"{currency} {number(lead['held_cpa'])} instead of {currency} {number(figures['current']['cpa'])}.")
    if tracking:
        text += (" A conversion tracking change falls inside these weeks, so part of the efficiency term may be "
                 "how conversions are counted rather than what they cost.")
    return text


def what_if_campaign(figures):
    """The campaign whose own efficiency change moved account CPA most, if that move is material."""
    lead = max(figures["contributions"], key=lambda item: abs(item["efficiency"]), default=None)
    return lead if lead and abs(lead["efficiency"]) >= .005 and lead["baseline"]["conversions"] else None


DEVICE_GAP = 20.0  # Points by which a device's CPA change must differ from the account's to be noticed.


def device_observations(figures):
    """Devices with at least 10% of current spend whose CPA moved unlike the account's: noticed, not causes."""
    rows = []
    for item in figures.get("devices", []):
        a, b = item["baseline"], item["current"]
        share = b["cost"] / figures["current"]["cost"] if b["cost"] and figures["current"]["cost"] else 0
        before = a["cost"] / a["conversions"] if a["conversions"] else None
        after = b["cost"] / b["conversions"] if b["conversions"] else None
        change = percent_change(before, after) if before and after is not None else None
        rows.append(dict(device=item["device"], share=share, before=before, after=after, change=change,
                         unusual=share >= .1 and change is not None
                         and abs(change - figures["percent"]) >= DEVICE_GAP and abs(change) >= DEVICE_GAP))
    return rows


def device_line(figures, currency):
    rows = device_observations(figures)
    label = lambda row: row["device"].replace("_", " ").title()
    unusual = [row for row in rows if row["unusual"]]
    if unusual:
        return ("**Also noticed (an observation, not a tested cause):** " + "; ".join(
            f"{label(row)} CPA {'rose' if row['change'] > 0 else 'fell'} {abs(row['change']):.0f}% "
            f"({currency} {number(row['before'])} → {currency} {number(row['after'])}, "
            f"{row['share']*100:.0f}% of spend)" for row in unusual)
            + f", against {number(figures['percent'], True)}% for the account.")
    measured = [row for row in rows if row["change"] is not None]
    if not measured:
        return None
    return ("**Also checked:** device CPA moved in line with the account ("
            + ", ".join(f"{label(row)} {number(row['change'], True)}%" for row in measured)
            + f" against {number(figures['percent'], True)}%).")


def noise_line(figures):
    noise = figures["noise"]
    counts = f"{number(figures['baseline']['conversions'])} and {number(figures['current']['conversions'])} conversions"
    if noise["beyond"]:
        return (f"**Noise check:** with {counts}, chance alone moves weekly CPA by about ±{noise['band']:.0f}%; "
                "this change is larger than that. The range assumes conversions vary at random and ignores "
                "day-of-week and lag effects.")
    return (f"**Noise check:** with {counts}, chance alone moves weekly CPA by about ±{noise['band']:.0f}%, "
            "so this change could be normal week-to-week variation. The range assumes conversions vary at random "
            "and ignores day-of-week and lag effects.")


def number(value, signed=False):
    if value is None:
        return "unavailable"
    if abs(value)<1e-9:
        value=0
    return format(value,"+,.2f" if signed else ",.2f")


def cite(*ids):
    return " ".join("["+key+"]" for key in ids)


def value_text(value):
    if value is None:
        return "null"
    if isinstance(value, (bool, str)):
        return display_safe(str(value))  # Sandbox output is shown in the answer too.
    if isinstance(value, int):
        return format(value, ",")
    text = format(value, ",.4f").rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def analysis_line(run, key):
    """Render a sandboxed result straight from the stored tool output."""
    item = run.evidence[key]
    query, result = item["query"], item["figures"]["result"]
    inputs = []
    for selection in query["selections"]:
        filters = ", ".join(f"{k}={'/'.join(map(str, v)) if isinstance(v, list) else v}"
                            for k, v in selection["filters"].items())
        inputs.append(f"{selection['dataset']} {selection['start'] or 'first date'} to "
                      f"{selection['end'] or 'last date'}" + (f" where {filters}" if filters else "")
                      + f" ({selection['row_count']} rows)")
    if isinstance(result, dict):
        shown = "; ".join(f"{k} {value_text(v)}" for k, v in result.items())
    else:
        shown = " | ".join(", ".join(f"{k} {value_text(v)}" for k, v in row.items()) for row in result[:10])
        if len(result) > 10:
            shown += f" | {len(result) - 10} more rows in the cited evidence"
    question = (query["question"] or "Analysis").rstrip(".?") + "."
    return (f"**Custom analysis (sandboxed code)** · {question} "
            f"Result: {shown}. Inputs: {'; '.join(inputs) or 'no rows selected'}. "
            f"Executed code, filters and row IDs are in the cited evidence; display rounds to 4 decimals. {cite(key)}")


def edit_message(run, review):
    """The client message for an edit whose effect the timing check cannot settle."""
    edit = review["event"]
    label = EDIT_LABELS.get(edit["change_type"], edit["change_type"].lower().replace("_", " "))
    text = (f"The {label} change on {edit['resource_name']} ({short_day(review['event_day'])}) fits the timing, "
            "but the data can't show what effect it had.")
    windows = [run.evidence[key] for key in review["before_after"]]
    if len(windows) == 2 and not any(missing_query_dates(item) for item in windows):
        before, after = (item["figures"]["total"]["cpa"] for item in windows)
        if before is not None and after is not None:
            currency = run.scope.currency
            text += (f" Its cost per conversion was {currency} {number(before)} before and "
                     f"{currency} {number(after)} after.")
    return text


def zero_conversion_note(figures):
    """Name the week(s) whose CPA is undefined because no Search conversions were recorded."""
    weeks = [name for name in ("baseline", "current") if not figures[name]["conversions"]]
    if not weeks:
        return "At least one period has no recorded conversions."
    which = "Both weeks" if len(weeks) == 2 else f"The {weeks[0]} week"
    return (f"{which} recorded 0 Search conversions, so cost per conversion is undefined "
            f"and the change cannot be measured.")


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
                  else zero_conversion_note(figures))
        return dict(headline="Search CPA comparison unavailable", detail=detail+" "+sources,
                    takeaway=unavailable_message(figures)+" "+sources,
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
    held = what_if_campaign(figures)
    if held and held is lead and (change is None or abs(change) >= MATERIAL_PERCENT):
        detail = (f"{lead['name']} added {currency} {number(lead['contribution'], True)} per conversion; "
                  f"at its old CPA, Search CPA would be {currency} {number(held['held_cpa'])}. {sources}")
    takeaway = client_message(run, None) + " " + sources
    notes = getattr(run, "notes", {}) or {}
    # A wrong premise is corrected first, in its own field, so the finding's own detail line stays intact.
    premise = f"**Premise check:** {notes['premise']} {sources}" if notes.get("premise") else None
    if notes.get("measurement"):
        finding = notes["measurement"][0]
        detail = (f"**Tracking change — {finding['verdict']}:** "
                  f"{describe_edit(finding['event'], run.scope.timezone)}. The weeks are not counted the same way. "
                  + cite(notes["timeline"], *run.comparison["source_ids"]))
    if notes.get("edit") and not review:
        detail = notes["edit"]
    if review:
        event_source = cite(review["evidence"][0])
        verdict = review["verdict"]
        edit = review["event"]
        detail = f"**Edit verdict: {verdict}.** {edit['resource_name']}, {review['event_day']}. {event_source}"
        takeaway = (edit_message(run, review) if verdict == "cannot be determined"
                    else review["reason"]) + " " + cite(*review["evidence"])
    question = message.lower()
    focus_labels = (("keyword", ("**Keyword/device detail",)), ("landing", ("**Landing page detail",)),
                    ("device", ("**Device detail",)), ("outage", ("**Public context", "• **Platform outage")),
                    ("tracking", ("**Tracking change inside", "• **Conversion tracking")),
                    ("lag", ("• **Conversion lag",)), ("season", ("• **Seasonality",)))
    selected = next((labels for term,labels in focus_labels if term in question), ())
    blocks = full_answer.split("\n\n")
    focus = next((line for label in selected for line in blocks if line.startswith(label)), None)
    focus = focus or next((line for line in blocks if line.startswith("**Custom analysis")), None)
    return dict(headline=headline, detail=detail, takeaway=takeaway, periods=periods, focus=focus, premise=premise)


EDIT_GROUPS = (
    ("Bidding changes", lambda e: "BID" in e["change_type"]),
    ("Budget changes", lambda e: "BUDGET" in e["change_type"] or "BUDGET" in e["resource_type"]),
    ("Keyword and ad edits", lambda e: any(t in e["change_type"] for t in ("KEYWORD", "AD_COPY"))),
    ("Final URL edits", lambda e: "URL" in e["change_type"]),
)


def cause_ledger(run, timeline, ga, review, drilldowns, public):
    """Every plausible cause with a label and the evidence behind it, whatever the question asked."""
    figures = run.comparison["figures"]
    ads = tuple(run.comparison["source_ids"])
    tz = run.scope.timezone
    events = run.evidence[timeline]["rows"]
    weeks = f"{run.periods[0][0]} and {run.periods[1][1]}"
    causes = []

    def add(cause, label, reason, sources):
        causes.append(dict(cause=cause, label=label, reason=reason, sources=list(dict.fromkeys(sources))))

    if figures["delta"] is None:
        add("Campaign mix", "cannot be determined",
            "A period has missing Search dates or zero conversions, so contributions cannot be measured.", ads)
    else:
        lead = figures["contributions"][0]
        own = (f" (its own cost per conversion {number(lead['efficiency'], True)}, conversion shift "
               f"{number(lead['mix'], True)})" if lead["baseline"]["conversions"] else "")
        add("Campaign mix", "supported",
            f"{lead['name']} contributed {run.scope.currency} {number(lead['contribution'], True)} per conversion"
            f"{own}; campaign contributions and the stated remainder add up to the measured change.", ads)
    reviewed = review["event"]["change_event_id"] if review else None
    grouped = set()
    for name, test in EDIT_GROUPS:
        matched = [e for e in events if test(e) and not is_measurement_edit(e)]
        grouped.update(e["change_event_id"] for e in matched)
        if not matched:
            add(name, "ruled out", f"No such edit is recorded between {weeks}.", (timeline,))
            continue
        listed = "; ".join(describe_edit(e, tz) for e in matched[:3]) + ("; …" if len(matched) > 3 else "")
        own = next((e for e in matched if e["change_event_id"] == reviewed), None)
        if own:
            add(name, review["verdict"], f"Cause Review of {describe_edit(own, tz)}: {review['reason']}",
                review["evidence"])
        else:
            add(name, "cannot be determined",
                f"Recorded: {listed}. Edit timing alone cannot establish an effect; open one in Cause Review "
                "for a before-and-after check.", (timeline,))
    findings = run.notes["measurement"]
    if findings:
        finding = findings[0]
        add("Conversion tracking", finding["verdict"],
            f"The {describe_edit(finding['event'], tz)} changes how conversions are counted; see the tracking finding above.",
            (timeline, *ads, *ga))
    else:
        trend = run.notes.get("gap")
        signal = ("" if not trend else
                  " The Ads-to-GA4 conversion gap moved {}%, a signal to check tagging first.".format(
                      number(trend["shift"], True)) if trend["moved"] else
                  " The Ads-to-GA4 conversion gap held steady ({}%), which argues against a tracking break "
                  "but cannot rule one out.".format(number(trend["shift"], True)))
        add("Conversion tracking", "cannot be determined",
            "No tracking edit is recorded in Google Ads, but GA4 tagging and site changes do not appear in this "
            "history. The Ads and GA4 difference alone cannot identify one." + signal, (timeline, *ads, *ga))
    data_end = run.tools.read(run.scope.client_id, "meta").get("data_end")
    if data_end and run.periods[1][1] >= data_end:
        add("Conversion lag", "cannot be determined",
            f"The current week ends on the last day of data ({data_end}). Conversions reported late would "
            "be added to it and lower its CPA.", ads)
    add("Platform outage", "cannot be determined",
        ("Public search returned the results listed above; an incident would still need a confirmed overlap "
         "with this account." if public else
         "No incident data is in the client records. Ask for a public search to check status pages."), (*ads, *ga))
    add("Seasonality or market", "cannot be determined",
        "A matched prior-year comparison or an external market signal would be needed.", ads)
    return causes


def edit_request_line(note, timeline, timezone):
    """Answer a question about a specific edit that the edit history does not contain."""
    asked = note["asked"] or "edit"
    when = (f" on {note['weekday']}, {note['day']}" if note.get("day") else
            f" on {note['weekday']}" if note.get("weekday") else " in the current week")
    if note["matches"] > 1:
        return (f"**Several edits match “{asked}”{when}.** Choose one from the edit timeline to review it. "
                f"{cite(timeline)}")
    others = note["day_events"]
    listed = "; ".join(describe_edit(event, timezone) for event in others)
    return (f"**No {asked} recorded{when} — ruled out as a cause.** "
            + (f"The edits recorded that day were: {listed}. " if listed else
               "No other edits were recorded that day. " if note.get("weekday") else "")
            + cite(timeline))


def data_checks(run):
    """Consistency rules over both compared weeks, run on every answer before any figure is trusted."""
    ids = run.pair("source_medium") + run.pair("landing")
    rows = [run.evidence[key]["rows"] for key in ids]
    campaign = [row for key in run.comparison["source_ids"] for row in run.evidence[key]["rows"]]
    issues = consistency(campaign, rows[0] + rows[1], rows[2] + rows[3])
    return dict(issues=issues, landing=bool(rows[2] or rows[3]), sources=[*run.comparison["source_ids"], *ids])


def data_check_line(checks):
    if not checks["issues"]:
        return ("**Data checks passed** in both weeks: "
                + ("GA4 landing pages add up to source/medium, and " if checks["landing"] else
                   "no GA4 landing-page rows to check against source/medium; ")
                + "Ads clicks never exceed impressions.")
    ads = any(issue["source"] == "Ads" for issue in checks["issues"])
    return ("**Data check failed:** " + "; ".join(
        f"{issue['problem']} in {issue['count']} place{'s' if issue['count'] != 1 else ''} "
        f"(first: {issue['example']})" for issue in checks["issues"])
        + (". An Ads row breaks a basic rule, so check the export before relying on the CPA figures." if ads else
           ". The Ads CPA figures do not use these rows; treat the GA4 cross-check with care."))


def render(run, timeline, ga, review, drilldowns, public=None, message="", analyses=(), edit_note=None,
           rejected=()):
    checks = data_checks(run)
    verify(run.evidence,run.comparison)
    current = run.comparison["figures"]
    run.notes = dict(premise=premise_note(message, current), edit=None, timeline=timeline,
                     measurement=measurement_findings(run, timeline, ga), gap=gap_trend(run, ga))
    if review:
        # One verdict per edit: a tracking edit's review carries the Ads-versus-GA4 test.
        finding = next((item for item in run.notes["measurement"]
                        if item["event"]["change_event_id"] == review["event"]["change_event_id"]), None)
        if finding:
            review["verdict"] = finding["verdict"]
            review["reason"] = ("This edit changes how conversions are counted. "
                                + ("Ads conversions moved against GA4 paid key events in the direction it pushes counts, "
                                   "so it likely contributed; the size cannot be separated from daily totals."
                                   if finding["verdict"] == "supported" else
                                   "The Ads and GA4 totals cannot isolate its effect."))
            review["what_would_change"] = ("Conversions recounted under one setting for both weeks, or "
                                           "per-conversion-action data before and after the edit.")
    prior,new = current["baseline"],current["current"]
    ads = run.comparison["source_ids"]
    currency = run.scope.currency
    baseline,latest = [" to ".join(period) for period in run.periods]
    lines = [f"**Search CPA | {latest} versus {baseline}**"]
    if run.notes["premise"]:
        lines.append(f"**Premise check:** {run.notes['premise']} {cite(*ads)}")
    if any(current["coverage"]):
        missing_dates = ", ".join(day for window in current["coverage"] for day in window)
        lines.append(f"**Comparison unavailable:** Search records are missing for {missing_dates}. {cite(*ads)}")
    else:
        cpa = lambda total: (f"{currency} {number(total['cpa'])}" if total["cpa"] is not None
                             else "undefined (0 conversions)")
        lines.append(f"{cpa(prior)} → {cpa(new)}. "
                     f"Spend {number(prior['cost'])} → {number(new['cost'])}; "
                     f"Ads conversions {number(prior['conversions'])} → {number(new['conversions'])}. {cite(*ads)}")
    if current["delta"] is None and not any(current["coverage"]):
        lines.append(f"**Cannot be determined:** {zero_conversion_note(current)} {cite(*ads)}")
    elif current["delta"] is not None:
        stable = current["percent"] is not None and abs(current["percent"]) < MATERIAL_PERCENT
        lines.extend([f"**Measured change:** {currency} {number(current['delta'],True)} "
                      f"({number(current['percent'],True)}%)."
                      + (f" This is below the {percent_label()} threshold for a material weekly move." if stable else "")
                      + f" {cite(*ads)}",
                      "**Supported — measured campaign contributions**"])
        for item in current["contributions"]:
            a,b=item["baseline"],item["current"]
            split = (f"efficiency {number(item['efficiency'],True)}, mix {number(item['mix'],True)}"
                     if a["conversions"] else "all mix: no baseline conversions")
            lines.append(f"• {item['name']}: {currency} {number(item['contribution'],True)} per conversion "
                         f"({split}). Spend {number(a['cost'])} → {number(b['cost'])}; "
                         f"conversions {number(a['conversions'])} → {number(b['conversions'])}. {cite(*ads)}")
        lines.append(f"Unexplained arithmetic remainder: {currency} {number(current['remainder'])}. "
                     f"Values are rounded for display. {cite(*ads)}")
        if not stable:
            lines.append(split_line(current, currency, bool(run.notes["measurement"])) + " " + cite(*ads))
        lines.append(noise_line(current) + " " + cite(*ads))
        devices = device_line(current, currency)
        if devices:
            lines.append(devices + " " + cite(*ads))
    lines.append(data_check_line(checks) + " " + cite(*checks["sources"]))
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
        trend = run.notes["gap"]
        if trend:
            before, after = (f"{share:.0f}%" for share in trend["shares"])
            lines.append(f"**Ads and GA4 gap:** GA4 paid key events were {before} of Ads Search conversions in the "
                         f"baseline week and {after} in the current week ({number(trend['shift'], True)}%). "
                         + ("The gap moved by more than {:g}%, so check conversion tracking before relying on the "
                            "CPA change.".format(GAP_SHIFT) if trend["moved"] else
                            "The gap held steady, so both systems appear to have counted the same way in both weeks.")
                         + f" {cite(*ads, *ga)}")
    tz = run.scope.timezone
    for finding in run.notes["measurement"]:
        edit = finding["event"]
        parts = [f"**Tracking change inside the comparison — {finding['verdict']}.** "
                 f"{describe_edit(edit, tz)[0].upper()}{describe_edit(edit, tz)[1:]}. Conversions on either side of this edit "
                 "are not counted the same way, so part of the CPA change may be measurement rather than performance."]
        if finding["ads_change"] is not None and finding["ga_change"] is not None:
            parts.append(f"Ads Search conversions changed {number(finding['ads_change'],True)}%, while GA4 paid "
                         f"Google key events, which this Ads setting does not affect, changed {number(finding['ga_change'],True)}%.")
        parts.append("The gap runs in the direction this edit pushes conversion counts, so it likely contributed; "
                     "its exact size cannot be separated from daily totals." if finding["verdict"] == "supported" else
                     "These totals cannot isolate this edit's effect.")
        if finding["overlaps"]:
            parts.append("Overlapping edits in the same week, whose effects cannot be separated from it: "
                         + "; ".join(describe_edit(other, tz) for other in finding["overlaps"]) + ".")
        lines.append(" ".join(parts) + " " + cite(timeline, *ads, *ga))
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
    if rejected:
        accepted = "; the revised analysis was accepted" if analyses else "; no analysis was published"
        lines.append(f"**Verification:** {len(rejected)} sandboxed analysis run(s) rejected before publishing{accepted}. "
                     + " ".join(f"Reason: {item['reason']}" for item in rejected))
    lines.extend(analysis_line(run, key) for key in analyses)
    if edit_note:
        run.notes["edit"] = edit_request_line(edit_note, timeline, tz)
        lines.append(run.notes["edit"])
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
    if public:
        lines.append("**Public context** · "+public["status"]+" Query: "+public["query"])
        lines.extend(f"• {item['title']} — {item['link']}" for item in public["results"])
    run.causes = cause_ledger(run, timeline, ga, review, drilldowns, public)
    lines.append("**Causes checked**")
    lines.extend(f"• **{item['cause']} — {item['label']}.** {item['reason']} {cite(*item['sources'])}"
                 for item in run.causes)
    lines.append("**What to tell the client**")
    if current["delta"] is None:
        lines.append(f"{unavailable_message(current)} {cite(*ads)}")
    else:
        lines.append(client_message(run, timeline) + " " + cite(*ads, timeline))
    return "\n\n".join(lines)


def short_day(iso):
    day = date.fromisoformat(iso)
    return f"{day:%b} {day.day}"


def change_words(before, after, noun):
    """'spend up 12%' / 'conversions down 20%' / 'spend flat', from verified aggregates."""
    change = percent_change(before, after)
    if change is None:
        return None
    if abs(change) < 1:
        return f"{noun} flat"
    return f"{noun} {'up' if change > 0 else 'down'} {abs(change):.0f}%"


def unavailable_message(figures):
    """What to tell the client when the CPA comparison is withheld."""
    missing = [day for window in figures["coverage"] for day in window]
    if missing:
        shown = [short_day(day) for day in missing[:3]] + (["other days"] if len(missing) > 3 else [])
        days = shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]
        reason = f"Search data is missing for {days}"
    else:
        note = zero_conversion_note(figures).split(",")[0].rstrip(".")
        reason = note[0].lower() + note[1:]
    return (f"We can't give a reliable cost-per-conversion comparison yet: {reason}. "
            "We'll share the comparison once the data is complete.")


EDIT_WORDS = {"Bidding changes": "bidding", "Budget changes": "budget",
              "Keyword and ad edits": "keyword or ad", "Final URL edits": "landing-page URL"}


def client_message(run, timeline):
    """The message for the client, in plain words, built only from verified figures and findings."""
    figures = run.comparison["figures"]
    currency = run.scope.currency
    old, new, percent = figures["baseline"]["cpa"], figures["current"]["cpa"], figures["percent"]
    if percent is not None and abs(percent) < MATERIAL_PERCENT:
        return (f"Search cost per conversion was steady: {currency} {number(new)}, against {currency} "
                f"{number(old)} the week before ({number(percent, True)}%). That is under the {percent_label()} "
                "we treat as a material weekly move, so there is no material change to explain.")
    verb = "rose" if figures["delta"] > 0 else "fell"
    moved = (f"Search cost per conversion {verb} {abs(percent):.0f}%, from {currency} {number(old)} "
             f"to {currency} {number(new)}.")
    if not figures["noise"]["beyond"]:
        moved += (f" With this few conversions, a move this size can be normal week-to-week variation "
                  f"(about ±{figures['noise']['band']:.0f}%).")
    tracking = run.notes["measurement"]
    if tracking:
        edit = tracking[0]["event"]
        label = EDIT_LABELS.get(edit["change_type"], "conversion tracking")
        return (f"{moved} The two weeks are not measured the same way: {label} changed on "
                f"{short_day(event_day(edit, run.scope.timezone))}, so part of this may be how conversions "
                "are counted, not performance. We'll confirm a like-for-like figure first.")
    lead = figures["contributions"][0]
    share = lead["contribution"] / figures["delta"] if figures["delta"] else 0
    a, b = lead["baseline"], lead["current"]
    if not a["cost"] and not a["conversions"]:
        how = "a campaign that started this week"
    elif not b["cost"] and not b["conversions"]:
        how = "a campaign that stopped running"
    else:
        how = ", ".join(part for part in (change_words(a["cost"], b["cost"], "spend"),
                                             change_words(a["conversions"], b["conversions"], "conversions")) if part)
    driver = (f"{'Most' if share >= .5 else 'The largest share'} of the {'rise' if verb == 'rose' else 'drop'} "
              f"came from {lead['name']}" + (f": {how}." if how else "."))
    edits = [EDIT_WORDS[c["cause"]] for c in run.causes
             if c["cause"] in EDIT_WORDS and c["label"] != "ruled out"]
    if edits:
        kinds = edits[0] if len(edits) == 1 else ", ".join(edits[:-1]) + " and " + edits[-1]
        context = f"{kinds[0].upper() + kinds[1:]} edits fall in the same weeks; the data can't yet show if they caused it."
    else:
        context = "No bidding, budget, keyword or URL edits were made in these weeks."
    held = what_if_campaign(figures) if timeline else None
    what_if = (f" Had {held['name']} kept its earlier cost per conversion, Search CPA would be "
               f"{currency} {number(held['held_cpa'])}." if held else "")
    return f"{moved} {driver}{what_if} {context}"
