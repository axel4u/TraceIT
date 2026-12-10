"""A standalone script that recomputes an answer's headline figures from the rows it cited.

It needs only Python: no TraceIT, no LLM, no network. Anyone can run it and see the same numbers,
or see exactly which one differs.
"""

import json
import re

FIELDS = ("row_id", "date", "campaign_id", "campaign_name", "cost", "conversions")

TEMPLATE = '''"""Reproduce TraceIT's Search CPA answer for {client}: {label}.

Run: python {filename}
Uses only the Ads campaign rows the answer cited (embedded below) and plain arithmetic.
Exit code 0 means every published figure matched; 1 means at least one did not.
"""

import json
import re
import sys

BASELINE_ROWS = json.loads({baseline!r})
CURRENT_ROWS = json.loads({current!r})
PUBLISHED = json.loads({published!r})
sys.stdout.reconfigure(errors="replace")  # Campaign names may hold characters a console cannot show.


def totals(rows):
    return sum(r["cost"] for r in rows), sum(r["conversions"] for r in rows)


def by_campaign(rows):
    groups = {{}}
    for row in rows:
        groups.setdefault(row["campaign_id"], []).append(row)
    return groups


old_cost, old_conv = totals(BASELINE_ROWS)
new_cost, new_conv = totals(CURRENT_ROWS)
old_cpa, new_cpa = old_cost / old_conv, new_cost / new_conv
checks = [("Baseline Search CPA", old_cpa, PUBLISHED["baseline_cpa"]),
          ("Current Search CPA", new_cpa, PUBLISHED["current_cpa"]),
          ("Change in CPA", new_cpa - old_cpa, PUBLISHED["delta"])]
before, after = by_campaign(BASELINE_ROWS), by_campaign(CURRENT_ROWS)
for campaign in PUBLISHED["campaigns"]:
    a_cost, a_conv = totals(before.get(campaign["campaign_id"], []))
    b_cost, b_conv = totals(after.get(campaign["campaign_id"], []))
    # Contribution: (spend change - baseline account CPA x conversion change) / current conversions.
    contribution = ((b_cost - a_cost) - old_cpa * (b_conv - a_conv)) / new_conv
    # Efficiency: current cost beyond what current conversions cost at the campaign's own old CPA.
    efficiency = (b_cost - a_cost / a_conv * b_conv) / new_conv if a_conv else 0.0
    checks += [(campaign["name"] + " contribution", contribution, campaign["contribution"]),
               (campaign["name"] + " efficiency", efficiency, campaign["efficiency"]),
               (campaign["name"] + " mix", contribution - efficiency, campaign["mix"])]
checks.append(("Contributions add up to the change",
               sum(c["contribution"] for c in PUBLISHED["campaigns"]), new_cpa - old_cpa))

failed = 0
for name, mine, theirs in checks:
    ok = abs(mine - theirs) <= 0.005
    failed += not ok
    print(f"{{'OK  ' if ok else 'DIFF'}} {{name}}: recomputed {{mine:,.4f}}, published {{theirs:,.4f}}")
print(f"\\n{{len(checks) - failed}}/{{len(checks)}} figures reproduced from {{len(BASELINE_ROWS) + len(CURRENT_ROWS)}} rows.")
sys.exit(1 if failed else 0)
'''


def script(snapshot, client, filename="reproduce.py"):
    """Return the script for this session's comparison, or None when there is no CPA change to check."""
    comparison = snapshot.get("comparison") or {}
    figures = comparison.get("figures") or {}
    keys = comparison.get("source_ids") or []
    if figures.get("delta") is None or len(keys) != 2:
        return None
    rows = [[{field: row[field] for field in FIELDS} for row in snapshot["evidence"][key]["rows"]] for key in keys]
    periods = [snapshot["evidence"][key]["query"] for key in keys]
    published = dict(baseline_cpa=figures["baseline"]["cpa"], current_cpa=figures["current"]["cpa"],
                     delta=figures["delta"],
                     campaigns=[{field: item[field] for field in ("campaign_id", "name", "contribution",
                                                                   "efficiency", "mix")}
                                for item in figures["contributions"]])
    label = (f"{periods[1]['start']} to {periods[1]['end']} against {periods[0]['start']} to "
             f"{periods[0]['end']}, cited sources [{keys[0]}] and [{keys[1]}]")
    client = re.sub(r"[^\w.-]", "_", str(client))
    return TEMPLATE.format(client=client, label=label, filename=filename,
                           baseline=json.dumps(rows[0], ensure_ascii=False),
                           current=json.dumps(rows[1], ensure_ascii=False),
                           published=json.dumps(published, ensure_ascii=False))
