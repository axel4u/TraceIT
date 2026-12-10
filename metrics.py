from dataclasses import dataclass
from datetime import date, timedelta, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from collections import defaultdict
from decimal import Decimal
import json
from math import exp, isfinite, log, sqrt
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
DIMENSIONS = {
    "campaign": ("campaign_id", "device"),
    "keyword": ("campaign_id", "ad_group", "keyword", "match_type", "device"),
    "source_medium": ("session_source", "session_medium"),
    "landing": ("session_source", "session_medium", "landing_page"),
}


class FixtureValidationError(ValueError):
    pass


def campaign_type(value):
    """Exports differ in case and spacing ("Search", "Performance Max"); compare one canonical form."""
    return "_".join(value.upper().replace("-", " ").split())


CITATION_SHAPE = re.compile(r"\[([0-9a-f]{12})\]")
KEEP_RAW = ("row_id", "change_event_id", "date", "timestamp_utc")


def display_safe(text):
    """Data text is shown inside answers, so it must not be able to pose as answer structure: a line
    break could start a fake section, '**' a fake bold cause label, and '[0123456789ab]' a fake citation.
    Numbers and IDs are never changed; only the characters that carry that structure are neutralised."""
    if not isinstance(text, str) or not any(mark in text for mark in ("*", "\n", "\r", "[")):
        return text
    text = " ".join(text.replace("*", "\u2217").splitlines())
    return CITATION_SHAPE.sub(r"(\1)", text)


def safe_row(row):
    changed = {key: display_safe(value) for key, value in row.items()
               if key not in KEEP_RAW and isinstance(value, str) and display_safe(value) != value}
    return dict(row, **changed) if changed else row


def fixture_date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Dates must use YYYY-MM-DD.")
    return value


def validate_rows(dataset, records):
    filename = FILES[dataset] + ".json"
    if not isinstance(records, list):
        raise FixtureValidationError(f"{filename}: expected a rows array.")
    identifiers, grains = set(), set()
    id_key = "change_event_id" if dataset == "changes" else "row_id"
    for index, row in enumerate(records, 1):
        try:
            if not isinstance(row, dict):
                raise ValueError("expected a row object")
            row_id = row.get(id_key)
            if not isinstance(row_id, str) or not row_id.strip() or row_id in identifiers:
                raise ValueError(f"missing or duplicate {id_key}")
            identifiers.add(row_id)
            if dataset == "changes":
                timestamp = datetime.fromisoformat(row["timestamp_utc"])
                if timestamp.utcoffset() != timedelta(0):
                    raise ValueError("expected a UTC change timestamp")
                if any(not isinstance(row.get(field), str) or not row[field].strip()
                       for field in ("resource_name", "resource_type", "change_type")):
                    raise ValueError("missing change resource or type")
                if not all(field in row for field in ("old_value", "new_value")):
                    raise ValueError("missing original or updated value")
                continue
            day = fixture_date(row.get("date"))
            for field in DIMENSIONS[dataset]:
                value = row.get(field)
                if field == "campaign_id" and type(value) is int:
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"invalid {field}")
            grain = (day, *(row[field] for field in DIMENSIONS[dataset]))
            if grain in grains:
                raise ValueError("duplicate row at the declared dataset grain")
            grains.add(grain)
            for field in {"campaign": ("campaign_type", "campaign_name"), "keyword": ("campaign_name",)}.get(dataset, ()):
                if not isinstance(row.get(field), str) or not row[field].strip():
                    raise ValueError(f"missing {field}")
            fields = ADS_FIELDS if dataset in ("campaign", "keyword") else GA_FIELDS
            for field in fields:
                value = row.get(field)
                if type(value) not in (int, float) or not isfinite(value):
                    raise ValueError(f"{field} must be a finite number")
                if field != "purchase_revenue" and value < 0:
                    raise ValueError(f"{field} must be nonnegative")
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise FixtureValidationError(f"{filename}, row {index}: {error}.") from error


@dataclass(frozen=True)
class Scope:
    client_id: str
    google_ads_customer_id: str
    ga4_property: str
    currency: str
    timezone: str


class FixtureTools:
    def __init__(self, root, source=None, extra_roots=()):
        self.root = Path(root).resolve()
        # Imported clients live in their own folder beside the fixtures; a name is never in both.
        self.roots = [self.root] + [Path(extra).resolve() for extra in extra_roots]
        self.source = source  # None reads the fixture files; a source (sources.GoogleSource) reads live data.
        self._cache = {}  # path -> (mtime, size, document, validated): a changed file is read again.

    def folder(self, client_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", client_id):
            raise PermissionError("Invalid client scope.")
        for base in self.roots:
            folder = (base / client_id).resolve()
            if folder.parent != base or folder.name != client_id:
                raise PermissionError("Invalid client scope.")
            if folder.is_dir():
                return folder
        return (self.root / client_id).resolve()

    def clients(self):
        """Every client folder with a meta.json, across the fixture and import folders."""
        return sorted({folder.name for base in self.roots if base.is_dir()
                       for folder in base.iterdir() if (folder / "meta.json").is_file()})

    def read(self, client_id, name):
        folder = self.folder(client_id)
        if self.source is not None:
            # Same scope check, same validation and caching contract: only where the document comes from changes.
            document = self.source.read(client_id, name)
            key = ("source", client_id, name)
            if key not in self._cache or self._cache[key][2] is not document:
                self._cache[key] = (None, None, document, set())
            return document
        path = (folder / (name + ".json")).resolve()
        if path.parent != folder or path.name != name + ".json":
            raise PermissionError("Invalid fixture path.")
        stat = path.stat()
        cached = self._cache.get(path)
        if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise FixtureValidationError(f"{name}.json: invalid JSON or text encoding.") from error
        if not isinstance(document, dict):
            raise FixtureValidationError(f"{name}.json: expected a JSON object.")
        self._cache[path] = (stat.st_mtime_ns, stat.st_size, document, set())
        return document

    def validated(self, dataset, document):
        """Validate a document's rows once per load; later queries reuse the result."""
        entry = next((item for item in self._cache.values() if item[2] is document), None)
        if entry and dataset in entry[3]:
            return
        validate_rows(dataset, document.get("rows"))
        if entry:
            entry[3].add(dataset)

    def bind(self, client_id):
        metadata = self.read(client_id, "meta")
        if metadata.get("client_id") != client_id:
            raise PermissionError("Client metadata mismatch.")
        for key in Scope.__annotations__:
            if not isinstance(metadata.get(key), str) or not metadata[key].strip():
                raise FixtureValidationError(f"meta.json: missing or invalid {key}.")
        try:
            ZoneInfo(metadata["timezone"])
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise FixtureValidationError("meta.json: expected a valid IANA timezone.") from error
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
        if document.get("client_id") != client_id or document.get(account_field) != getattr(scope, account_field):
            raise PermissionError("Fixture dataset scope mismatch.")
        for field in ("currency", "timezone"):
            if document.get(field) != getattr(scope, field):
                raise FixtureValidationError(f"{FILES[dataset]}.json: {field} differs from meta.json.")
        self.validated(dataset, document)
        rows = []
        for row in document["rows"]:
            day = row.get("date")
            if dataset == "changes":
                day = event_day(row, scope.timezone)
            if not start <= day <= end:
                continue
            if dataset == "campaign":
                kind = campaign_type(row["campaign_type"])
                if search_only and kind != "SEARCH":
                    continue
                if kind != row["campaign_type"]:
                    row = dict(row, campaign_type=kind)
            if campaign_id is not None and row.get("campaign_id") != campaign_id:
                continue
            if source is not None and row.get("session_source") != source:
                continue
            if medium is not None and row.get("session_medium") != medium:
                continue
            rows.append(safe_row(row))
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
    dimensions = DIMENSIONS[dataset]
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
    for total, missing_days in zip(totals, result["coverage"]):
        if missing_days:
            total["cpa"] = None
    if any(not t["conversions"] or t["cpa"] is None for t in totals) or any(result["coverage"]):
        return result
    result["delta"] = new["cpa"]-old["cpa"]
    result["percent"] = divide(100*result["delta"],old["cpa"])
    for cid in sorted({r["campaign_id"] for r in left+right}, key=str):
        before, after = [[r for r in rows if r["campaign_id"]==cid] for rows in (left,right)]
        a, b = [aggregate(rows, ADS_FIELDS) if rows else dict.fromkeys(ADS_FIELDS,0)
                for rows in (before,after)]
        contribution = ((b["cost"]-a["cost"])-old["cpa"]*(b["conversions"]-a["conversions"]))/new["conversions"]
        # Efficiency: what this week's conversions cost beyond the campaign's own old CPA.
        # Mix: the shift of conversions toward a campaign dearer (or cheaper) than the old account CPA.
        # The two add up to the contribution by construction. Without baseline conversions there is no
        # old CPA to compare against, so the whole contribution is mix (a new or restarted campaign).
        if a["conversions"]:
            efficiency = (b["cost"]-a["cost"]/a["conversions"]*b["conversions"])/new["conversions"]
        else:
            efficiency = 0.0
        result["contributions"].append(dict(campaign_id=cid, name=(after or before)[0]["campaign_name"],
            contribution=contribution, efficiency=efficiency, mix=contribution-efficiency,
            held_cpa=new["cpa"]-efficiency, baseline=a, current=b,
            row_ids=[[r["row_id"] for r in rows] for rows in (before,after)]))
    result["contributions"].sort(key=lambda item: abs(item["contribution"]), reverse=True)
    result["remainder"] = result["delta"]-sum(item["contribution"] for item in result["contributions"])
    result["efficiency"] = sum(item["efficiency"] for item in result["contributions"])
    result["mix"] = sum(item["mix"] for item in result["contributions"])
    result["noise"] = noise_band(old["conversions"], new["conversions"], result["percent"])
    result["devices"] = [dict(device=device, baseline=aggregate([r for r in left if r["device"] == device], ADS_FIELDS),
                              current=aggregate([r for r in right if r["device"] == device], ADS_FIELDS))
                         for device in sorted({r["device"] for r in left+right})]
    return result


def consistency(campaign_rows=(), source_rows=None, landing_rows=None, keyword_rows=None, tolerance=0.01):
    """Rules the data must obey whatever its values. A broken rule is reported, never silently trusted.

    - GA4 landing-page rows add up to the source/medium rows for each date, source and medium.
    - Clicks never exceed impressions in an Ads row.
    - Keyword spend never exceeds its campaign's spend for a date and device.
    Ads conversions above clicks are not flagged: "every conversion" counting makes that legitimate."""
    issues = []
    if source_rows is not None and landing_rows:  # No landing rows means the file was not supplied.
        totals = defaultdict(lambda: [Decimal(0)] * len(GA_FIELDS))
        for sign, rows in ((1, source_rows), (-1, landing_rows)):
            for row in rows:
                key = (row["date"], row["session_source"], row["session_medium"])
                totals[key] = [t + sign * Decimal(str(row[f])) for t, f in zip(totals[key], GA_FIELDS)]
        broken = sorted((key, field, float(gap)) for key, gaps in totals.items()
                        for field, gap in zip(GA_FIELDS, gaps) if abs(gap) > tolerance)
        if broken:
            (day, source, medium), field, gap = broken[0]
            issues.append(dict(rule="landing pages add up to source/medium", source="GA4",
                               problem="GA4 landing pages do not add up to source/medium", count=len(broken),
                               example=f"{source} / {medium} on {day}: landing pages total {abs(gap):,.2f} "
                                       f"{'more' if gap < 0 else 'fewer'} {field.replace('_', ' ')}"))
    for name, rows in (("campaign", campaign_rows), ("keyword", keyword_rows or ())):
        over = [row["row_id"] for row in rows if row["clicks"] > row["impressions"]]
        if over:
            issues.append(dict(rule=f"clicks do not exceed impressions ({name} rows)", source="Ads",
                               problem=f"Ads {name} rows have more clicks than impressions", count=len(over),
                               example="row " + over[0]))
    if keyword_rows:
        spend = defaultdict(Decimal)
        for sign, rows in ((1, campaign_rows), (-1, keyword_rows)):
            for row in rows:
                spend[(row["date"], row["campaign_id"], row["device"])] += sign * Decimal(str(row["cost"]))
        over = sorted(key for key, gap in spend.items() if gap < -tolerance)
        if over:
            day, cid, device = over[0]
            issues.append(dict(rule="keyword spend does not exceed campaign spend", source="Ads",
                               problem="Ads keyword spend exceeds its campaign's spend", count=len(over),
                               example=f"campaign {cid}, {device}, {day}"))
    return issues


def noise_band(before, after, percent):
    """How far CPA moves from chance alone, treating conversion counts as Poisson and spend as fixed.

    The log of the CPA ratio then has a standard error of about sqrt(1/before + 1/after); the band is
    the 95% range of that as a percent. An approximation, stated as one: it ignores day-of-week and
    conversion lag, which widen the true range."""
    error = sqrt(1/before + 1/after)
    band = (exp(1.96*error)-1)*100
    return dict(band=band, beyond=abs(log(1+percent/100)) > 1.96*error)


def verify(evidence, comparison=None):
    for item in evidence.values():
        if item["query"]["dataset"] == "analysis":
            continue  # Verified when executed: two isolated runs plus a trusted replay of every selection.
        if item["figures"] != calculate(item["query"]["dataset"], item["rows"]):
            raise ValueError("Verifier rejected query figures.")
    if comparison:
        left,right = [evidence[key] for key in comparison["source_ids"]]
        periods = [(item["query"]["start"],item["query"]["end"]) for item in (left,right)]
        if comparison["figures"] != compare(left["rows"],right["rows"],periods):
            raise ValueError("Verifier rejected comparison figures.")
