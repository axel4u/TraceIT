from dataclasses import dataclass
from datetime import date, timedelta, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from collections import defaultdict
from decimal import Decimal
import json
import re

FILES = {
    "campaign": "ads_campaign_daily",
    "keyword": "ads_keyword_daily",
    "changes": "ads_change_history",
    "source_medium": "ga4_source_medium",
    "landing": "ga4_landing_page",
}
ADS_FIELDS = ("cost", "conversions", "clicks", "impressions")
GA_FIELDS = ("sessions", "key_event_conversions", "purchase_revenue")


@dataclass(frozen=True)
class Scope:
    client_id: str
    google_ads_customer_id: str
    ga4_property: str
    currency: str
    timezone: str


class FixtureTools:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def folder(self, client_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", client_id):
            raise PermissionError("Invalid client scope.")
        folder = (self.root / client_id).resolve()
        if folder.parent != self.root or folder.name != client_id:
            raise PermissionError("Invalid client scope.")
        return folder

    def read(self, client_id, name):
        folder = self.folder(client_id)
        path = (folder / (name + ".json")).resolve()
        if path.parent != folder or path.name != name + ".json":
            raise PermissionError("Invalid fixture path.")
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def bind(self, client_id):
        metadata = self.read(client_id, "meta")
        if metadata["client_id"] != client_id:
            raise PermissionError("Client metadata mismatch.")
        return Scope(**{key: metadata[key] for key in Scope.__annotations__})

    def query(self, scope, *, client_id, google_ads_customer_id, ga4_property,
              dataset, start, end, campaign_id=None, search_only=True,
              source=None, medium=None):
        if (client_id, google_ads_customer_id, ga4_property) != (
            scope.client_id, scope.google_ads_customer_id, scope.ga4_property
        ):
            raise PermissionError("Cross-client or cross-account tool request refused.")
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("Invalid date range.")
        document = self.read(client_id, FILES[dataset])
        account_field = "ga4_property" if dataset in ("source_medium", "landing") else "google_ads_customer_id"
        if document["client_id"] != client_id or document[account_field] != getattr(scope, account_field):
            raise PermissionError("Fixture dataset scope mismatch.")
        rows = []
        for row in document["rows"]:
            day = row.get("date")
            if dataset == "changes":
                day = event_day(row, scope.timezone)
            if not start <= day <= end:
                continue
            if dataset == "campaign" and search_only and row["campaign_type"] != "SEARCH":
                continue
            if campaign_id is not None and row.get("campaign_id") != campaign_id:
                continue
            if source is not None and row.get("session_source") != source:
                continue
            if medium is not None and row.get("session_medium") != medium:
                continue
            rows.append(row)
        query = dict(dataset=dataset, file=FILES[dataset]+".json", client_id=client_id,
                     account_field=account_field, account_id=document[account_field],
                     start=start, end=end, timezone=scope.timezone, campaign_id=campaign_id,
                     campaign_type="SEARCH" if dataset=="campaign" and search_only else None,
                     session_source=source, session_medium=medium)
        result = dict(query=query, rows=rows, figures=calculate(dataset, rows))
        return result


def event_day(row, timezone):
    return datetime.fromisoformat(row["timestamp_utc"]).astimezone(ZoneInfo(timezone)).date().isoformat()


def aggregate(rows, fields):
    if not rows:
        return {field: None for field in fields}
    return {
        field: float(sum(Decimal(str(row[field])) for row in rows))
        if all(row.get(field) is not None for row in rows) else None
        for field in fields
    }


def divide(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def calculate(dataset, rows):
    if dataset == "changes":
        return {}
    fields = GA_FIELDS if dataset in ("source_medium", "landing") else ADS_FIELDS
    dimensions = {
        "campaign": ("campaign_id", "device"),
        "keyword": ("campaign_id", "ad_group", "keyword", "match_type", "device"),
        "source_medium": ("session_source", "session_medium"),
        "landing": ("session_source", "session_medium", "landing_page"),
    }[dataset]
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[key] for key in dimensions)].append(row)

    def metrics(records):
        values = aggregate(records, fields)
        if fields == ADS_FIELDS:
            values.update(cpa=divide(values["cost"], values["conversions"]),
                          cpc=divide(values["cost"], values["clicks"]),
                          cvr=divide(values["conversions"], values["clicks"]))
        return values

    return dict(total=metrics(rows), groups=[
        dict(dimensions=dict(zip(dimensions, key)), values=metrics(records),
             row_ids=[r["row_id"] for r in records])
        for key, records in groups.items()
    ])


def daterange(period):
    first, last = map(date.fromisoformat, period)
    return {(first + timedelta(days=i)).isoformat() for i in range((last-first).days+1)}


def compare(left, right, periods):
    totals = [calculate("campaign", rows)["total"] for rows in (left, right)]
    old, new = totals
    result = dict(baseline=old, current=new, contributions=[], delta=None, percent=None,
                  remainder=None, coverage=[sorted(daterange(p)-{r["date"] for r in rows})
                                            for p, rows in zip(periods, (left,right))])
    if any(not t["conversions"] or t["cpa"] is None for t in totals) or any(result["coverage"]):
        return result
    result["delta"] = new["cpa"]-old["cpa"]
    result["percent"] = divide(100*result["delta"],old["cpa"])
    for cid in sorted({r["campaign_id"] for r in left+right}):
        before, after = [[r for r in rows if r["campaign_id"]==cid] for rows in (left,right)]
        a, b = [aggregate(rows, ADS_FIELDS) if rows else dict.fromkeys(ADS_FIELDS,0)
                for rows in (before,after)]
        contribution = ((b["cost"]-a["cost"])-old["cpa"]*(b["conversions"]-a["conversions"]))/new["conversions"]
        result["contributions"].append(dict(campaign_id=cid, name=(after or before)[0]["campaign_name"],
            contribution=contribution, baseline=a, current=b,
            row_ids=[[r["row_id"] for r in rows] for rows in (before,after)]))
    result["contributions"].sort(key=lambda item: abs(item["contribution"]), reverse=True)
    result["remainder"] = result["delta"]-sum(item["contribution"] for item in result["contributions"])
    return result


def verify(evidence, comparison=None):
    for item in evidence.values():
        if item["figures"] != calculate(item["query"]["dataset"], item["rows"]):
            raise ValueError("Verifier rejected query figures.")
    if comparison:
        left,right = [evidence[key] for key in comparison["source_ids"]]
        periods = [(item["query"]["start"],item["query"]["end"]) for item in (left,right)]
        if comparison["figures"] != compare(left["rows"],right["rows"],periods):
            raise ValueError("Verifier rejected comparison figures.")
