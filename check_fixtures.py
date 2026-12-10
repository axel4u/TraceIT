"""Check a fixture folder before starting TraceIT, and say what "last week" will mean for each client.

    python check_fixtures.py C:\\review\\fixtures

Runs the same validation the app runs on every question, so a file that passes here will load in the app.
Exits 1 if any client has a problem.
"""
from collections import Counter
from datetime import date
from pathlib import Path
import os
import sys

from metrics import FILES, FixtureTools, campaign_type, consistency, daterange
from investigation import last_full_weeks

ALL_DATES = dict(start="0001-01-01", end="9999-12-31")


def check(tools, client_id):
    scope = tools.bind(client_id)
    ids = dict(client_id=scope.client_id, google_ads_customer_id=scope.google_ads_customer_id,
               ga4_property=scope.ga4_property)
    rows = {dataset: tools.query(scope, **ids, dataset=dataset, search_only=False, **ALL_DATES)["rows"]
            for dataset in FILES}
    campaign = rows["campaign"]
    if not campaign:
        raise ValueError("ads_campaign_daily.json has no rows.")
    end_day = tools.read(client_id, "meta").get("data_end")
    try:
        date.fromisoformat(end_day)
        source = "meta.json data_end"
    except (TypeError, ValueError):
        end_day, source = max(r["date"] for r in campaign), "latest campaign date (no valid data_end)"
    baseline, current = last_full_weeks(end_day)
    lines = [f"  {scope.currency}, {scope.timezone}; " + ", ".join(f"{len(v)} {k}" for k, v in rows.items()) + " rows",
             f"  Campaign types: " + ", ".join(f"{kind} ×{n}" for kind, n in
                                               sorted(Counter(campaign_type(r["campaign_type"]) for r in campaign).items())),
             f"  Last week: {current[0]} to {current[1]} vs {baseline[0]} to {baseline[1]} (from {source})"]
    warnings = []
    search = [r for r in campaign if campaign_type(r["campaign_type"]) == "SEARCH"]
    if not search:
        warnings.append("no SEARCH campaign rows, so no Search CPA can be calculated")
    for name, period in (("baseline", baseline), ("current", current)):
        week = [r for r in search if period[0] <= r["date"] <= period[1]]
        missing = sorted(daterange(period) - {r["date"] for r in week})
        if missing:
            warnings.append(f"{name} week is missing Search dates {', '.join(missing)}; the CPA comparison will be withheld")
        elif not sum(r["conversions"] for r in week):
            warnings.append(f"{name} week has 0 Search conversions; CPA is undefined and will be withheld")
    paid = [r for r in rows["source_medium"] if (r["session_source"], r["session_medium"]) == ("google", "cpc")]
    if not paid:
        warnings.append("no google / cpc rows in ga4_source_medium.json, so there is no GA4 cross-check")
    # Over every row, not only the compared weeks; keyword spend is checked against all campaign rows.
    for issue in consistency(campaign, rows["source_medium"], rows["landing"], rows["keyword"]):
        warnings.append(f"{issue['problem']} in {issue['count']} place(s), first {issue['example']}")
    return lines + [f"  Warning: {text}." for text in warnings]


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else os.getenv("FIXTURES_DIR", "fixtures"))
    clients = sorted(p.name for p in root.iterdir() if (p / "meta.json").is_file()) if root.is_dir() else []
    if not clients:
        sys.exit(f"No client folders with meta.json under {root.resolve()}. Pass the parent of the client folders.")
    tools, failed = FixtureTools(root), 0
    for client_id in clients:
        try:
            report = check(tools, client_id)
            print(f"OK    {client_id}", *report, sep="\n")
        except Exception as error:  # Report every client, not just the first broken one.
            failed += 1
            print(f"FAIL  {client_id}\n  {type(error).__name__}: {error}")
    print(f"\n{len(clients) - failed}/{len(clients)} clients ready. Start TraceIT with FIXTURES_DIR={root.resolve()}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
