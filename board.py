"""All clients at a glance, and the Monday digest built from it.

Each row is the same offline investigation a chat answer runs (verified figures, data checks, tracking
edits, noise), so the board never shows a number the chat would not. No LLM is called.

    python -m board                       # print the digest
    python -m board --output digest.md    # write it to a file
"""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys

from investigation import MATERIAL_PERCENT, Investigation, data_checks, number, render
from metrics import FixtureTools, display_safe

QUESTION = "Why did Search cost per conversion rise last week?"
CITATION = re.compile(r"\s*\[[0-9a-f]{12}\]")
# Lower sorts first: what needs a person before anything else can be trusted.
URGENCY = {"Fix data first": 0, "Check tracking": 1, "Investigate": 2, "Cannot compare": 3, "Watch": 4, "Steady": 5}


def clients(tools):
    root = tools.root
    return sorted(p.name for p in root.iterdir() if (p / "meta.json").is_file()) if root.is_dir() else []


def client_row(tools, client_id):
    """One client's verified week-on-week Search CPA status."""
    try:
        scope = tools.bind(client_id)
        meta = tools.read(client_id, "meta")
        run = Investigation(tools, scope, {}, QUESTION)
        run.search()
        ga = run.pair("source_medium", source="google", medium="cpc")
        timeline = run.query("changes", (run.periods[0][0], run.periods[1][1]))
        text = render(run, timeline, ga, None, {}, message=QUESTION)
    except (ValueError, KeyError, TypeError, OSError) as error:
        return dict(client_id=client_id, name=client_id, status="Fix data first", urgency=0,
                    reason=f"The files did not load: {error}", takeaway=None, percent=None)
    figures = run.comparison["figures"]
    checks = data_checks(run)
    tracking = run.notes["measurement"]
    edits = run.evidence[timeline]["rows"]
    percent = figures["percent"]
    lead = figures["contributions"][0] if figures["contributions"] and figures["delta"] else None
    if checks["issues"] or any(figures["coverage"]):
        status = "Fix data first"
        reason = ("Search rows are missing for " + ", ".join(d for w in figures["coverage"] for d in w)
                  if any(figures["coverage"]) else
                  f"{checks['issues'][0]['problem']} in {checks['issues'][0]['count']} place(s)")
    elif tracking:
        status, reason = "Check tracking", "Conversion counting changed between the weeks, so they are not like for like"
    elif figures["delta"] is None:
        status, reason = "Cannot compare", "Zero Search conversions in one of the weeks"
    elif abs(percent) < MATERIAL_PERCENT:
        status, reason = "Steady", f"Under the {MATERIAL_PERCENT:g}% threshold for a material weekly move"
    elif not figures["noise"]["beyond"]:
        status = "Watch"
        reason = f"Within normal variation for this many conversions (about ±{figures['noise']['band']:.0f}%)"
    else:
        status = "Investigate"
        reason = (f"{lead['name']} {'added' if lead['contribution'] > 0 else 'cut'} {scope.currency} "
                  f"{number(abs(lead['contribution']))} per conversion" if lead else "Beyond normal variation")
    takeaway = CITATION.sub("", text.rsplit("**What to tell the client**", 1)[-1]).strip()
    return dict(
        client_id=client_id, name=display_safe(str(meta.get("client_name") or client_id)), currency=scope.currency,
        periods=[list(p) for p in run.periods], baseline_cpa=figures["baseline"]["cpa"],
        current_cpa=figures["current"]["cpa"], percent=percent,
        beyond_noise=bool(figures.get("noise", {}).get("beyond")) if figures["delta"] is not None else None,
        lead=dict(name=lead["name"], contribution=lead["contribution"]) if lead else None,
        edits=len(edits), tracking_edits=len(tracking), data_issues=len(checks["issues"]),
        status=status, urgency=URGENCY[status], reason=reason, takeaway=takeaway)


def board(tools):
    rows = [client_row(tools, client) for client in clients(tools)]
    rows.sort(key=lambda row: (row["urgency"], -abs(row["percent"] or 0)))
    return rows


def digest(rows, now=None):
    """The Monday digest: which clients need attention first, why, and what to tell each."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    counts = {status: sum(row["status"] == status for row in rows) for status in URGENCY}
    summary = ", ".join(f"{count} {status.lower()}" for status, count in counts.items() if count)
    lines = ["# Monday digest: Search cost per conversion", "",
             f"Generated {stamp} from the local fixtures, with no AI. {len(rows)} clients: {summary}.",
             "Every figure is recomputed and verified the same way as a TraceIT chat answer; open the client "
             "in TraceIT for the cited rows behind it.", "",
             "| Client | Status | Week | Search CPA | Change | Why it is here |", "|---|---|---|---|---|---|"]
    for row in rows:
        cpa = (f"{row['currency']} {number(row['baseline_cpa'])} → {number(row['current_cpa'])}"
               if row.get("baseline_cpa") is not None and row.get("current_cpa") is not None else "—")
        change = f"{number(row['percent'], True)}%" if row.get("percent") is not None else "—"
        week = " to ".join(row["periods"][1]) if row.get("periods") else "—"
        lines.append(f"| {row['name']} (`{row['client_id']}`) | {row['status']} | {week} | {cpa} | {change} | "
                     f"{row['reason']} |")
    for row in rows:
        lines += ["", f"## {row['name']}: {row['status']}", "", row["reason"] + "."]
        if row.get("takeaway"):
            lines += ["", "**What to tell the client:** " + row["takeaway"]]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fixtures", type=Path, default=Path(os.getenv("FIXTURES_DIR", "fixtures")))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    text = digest(board(FixtureTools(args.fixtures)))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}")
    else:
        sys.stdout.reconfigure(errors="replace")
        print(text)


if __name__ == "__main__":
    main()
