"""Turn files people actually have into a TraceIT client: fixture JSON, or Google Ads and GA4 exports.

The rule is "exact or refused": a file either converts to exactly the figures it contains, or the
import stops and names the problem. Nothing is guessed.

- Columns are matched by their Google names only. A missing or unrecognised required column stops the
  import and names the column.
- Number formats are detected per file. "1,234.56" and "1.234,56" both work; a file whose numbers could
  be read either way is refused.
- Dates are ISO, "Dec 1, 2026", or day/month numbers whose order the file itself makes certain.
- Google Ads "Total" rows are used as a checksum: the imported rows must add up to one of them.
- Currency codes in the export must match the client's currency.
- Change history text is classified into TraceIT's edit types; anything else is kept as OTHER, never
  dropped.

This follows the export layouts Google documents. It has not been tried on a real export.
"""

import base64
import codecs
import csv
from datetime import datetime, date
import io
import json
import re
from zoneinfo import ZoneInfo

FIXTURE_FILES = ("meta", "ads_campaign_daily", "ads_keyword_daily", "ads_change_history", "ga4_source_medium",
                 "ga4_landing_page")
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 12


class ImportRefused(ValueError):
    """The file cannot be converted exactly. The message says what to change."""


# ---- Reading the bytes ---------------------------------------------------------------------------------

def decode(data, name):
    """Google Ads offers UTF-8 CSV and UTF-16 "Excel" CSV; GA4 exports UTF-8."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRefused(f"{name}: not UTF-8 or UTF-16 text. Export it again as CSV.") from None


def table(text, name, required_any):
    """The header row and data rows, skipping report titles, GA4 '#' comments and blank lines."""
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if not lines:
        raise ImportRefused(f"{name}: the file is empty.")
    sample = "\n".join(lines[:20])
    delimiter = max((",", ";", "\t"), key=sample.count)
    rows = list(csv.reader(lines, delimiter=delimiter))
    for index, row in enumerate(rows[:15]):
        cells = [cell.strip() for cell in row]
        if all(any(alias in cells for alias in aliases) for aliases in required_any):
            return cells, [[cell.strip() for cell in r] for r in rows[index + 1:] if any(c.strip() for c in r)]
    return None, None


def column(header, aliases):
    return next((header.index(alias) for alias in aliases if alias in header), None)


# ---- Numbers, dates, labels ------------------------------------------------------------------------------

def number_style(cells, name):
    """'point' (1,234.56) or 'comma' (1.234,56), decided by the file's own cells."""
    point = comma = False
    for cell in cells:
        value = re.sub(r"[^\d.,]", "", cell)
        if re.search(r"\d\.\d{1,2}$|\d\.\d{4,}$|\d,\d{3}\.\d", value):
            point = True
        if re.search(r"\d,\d{1,2}$|\d,\d{4,}$|\d\.\d{3},\d", value):
            comma = True
    if point and comma:
        raise ImportRefused(f"{name}: numbers are written in two different formats (1,234.56 and 1.234,56).")
    if comma:
        return "comma"
    if not point and any(re.search(r"\d[.,]\d{3}(\D|$)", re.sub(r"[^\d.,]", "", c)) for c in cells):
        # Only "1,234"-style cells: thousands or decimals cannot be told apart.
        raise ImportRefused(f"{name}: numbers like 1,234 could be read two ways. Export with decimals shown, "
                            "or in another number format.")
    return "point"


def parse_number(cell, style, name, field):
    raw = cell.strip()
    if raw in ("", "--", "-", "—"):
        return 0.0
    if raw.startswith(("<", ">")):
        return None  # Google shows "< 10%" when impression share is below what it reports.
    negative = raw.startswith("-") or raw.startswith("(")
    digits = re.sub(r"[^\d.,]", "", raw)
    digits = digits.replace(",", "") if style == "point" else digits.replace(".", "").replace(",", ".")
    try:
        value = float(digits)
    except ValueError:
        raise ImportRefused(f"{name}: {field} value {cell!r} is not a number.") from None
    if raw.endswith("%"):
        value /= 100
    return -value if negative else value


MONTHS = "%b %d, %Y", "%B %d, %Y", "%a, %b %d, %Y", "%d %b %Y"


def date_parser(cells, name):
    """A date reader for this file. Slash dates are read only when some value fixes their order."""
    values = [c for c in cells if c]
    if all(re.fullmatch(r"\d{8}", v) for v in values):
        return lambda v: f"{v[:4]}-{v[4:6]}-{v[6:]}"
    if all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) for v in values):
        return lambda v: date.fromisoformat(v).isoformat()
    slash = [re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", v) for v in values]
    if all(slash):
        first_big = any(int(m.group(1)) > 12 for m in slash)
        second_big = any(int(m.group(2)) > 12 for m in slash)
        if first_big == second_big:
            raise ImportRefused(f"{name}: dates like {values[0]} could be day/month or month/day. Export with "
                                "dates as YYYY-MM-DD.")
        order = (3, 2, 1) if first_big else (3, 1, 2)
        return lambda v: (lambda m: date(int(m.group(order[0])), int(m.group(order[1])),
                                         int(m.group(order[2]))).isoformat())(
            re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", v))

    def by_month_name(v):
        for pattern in MONTHS:
            try:
                return datetime.strptime(v, pattern).date().isoformat()
            except ValueError:
                pass
        raise ImportRefused(f"{name}: date {v!r} is in a format TraceIT does not read. Use YYYY-MM-DD.")
    return by_month_name


def upper_label(value):
    return "_".join(value.upper().replace("-", " ").split())


DEVICES = {"COMPUTERS": "DESKTOP", "DESKTOP": "DESKTOP", "MOBILE_PHONES": "MOBILE", "MOBILE": "MOBILE",
           "MOBILE_DEVICES_WITH_FULL_BROWSERS": "MOBILE", "TABLETS": "TABLET", "TABLET": "TABLET",
           "TABLETS_WITH_FULL_BROWSERS": "TABLET", "TV_SCREENS": "CONNECTED_TV", "CONNECTED_TV": "CONNECTED_TV",
           "OTHER": "OTHER"}
MATCH = {"EXACT": "EXACT", "EXACT_MATCH": "EXACT", "PHRASE": "PHRASE", "PHRASE_MATCH": "PHRASE",
         "BROAD": "BROAD", "BROAD_MATCH": "BROAD", "EXACT_MATCH_(CLOSE_VARIANT)": "EXACT",
         "PHRASE_MATCH_(CLOSE_VARIANT)": "PHRASE"}


def mapped(table_, value, name, field):
    key = upper_label(value)
    if key not in table_:
        raise ImportRefused(f"{name}: {field} {value!r} is not a value TraceIT knows.")
    return table_[key]


# ---- Google Ads campaign and keyword reports -----------------------------------------------------------

ADS_METRICS = {"impressions": ["Impr.", "Impressions"], "clicks": ["Clicks"], "cost": ["Cost"],
               "conversions": ["Conversions"], "conversions_value": ["Conv. value", "Conversion value"]}
CAMPAIGN = {"date": ["Day", "Date"], "campaign_name": ["Campaign"], "campaign_id": ["Campaign ID"],
            "campaign_type": ["Campaign type"], "device": ["Device"], **ADS_METRICS}
KEYWORD = {"date": ["Day", "Date"], "campaign_name": ["Campaign"], "campaign_id": ["Campaign ID"],
           "ad_group": ["Ad group"], "keyword": ["Keyword", "Search keyword"],
           "match_type": ["Match type", "Search keyword match type", "Keyword match type"], "device": ["Device"],
           **ADS_METRICS}
SHARES = {"search_impression_share": ["Search impr. share"],
          "search_budget_lost_impression_share": ["Search lost IS (budget)"],
          "search_rank_lost_impression_share": ["Search lost IS (rank)"]}
CHANGES = {"timestamp": ["Date & time", "Date and time", "Date & Time"], "user": ["User"],
           "campaign": ["Campaign"], "changes": ["Changes", "Change"]}
GA4_BASE = {"date": ["Date"], "sessions": ["Sessions"], "key_event_conversions": ["Key events", "Conversions"],
            "purchase_revenue": ["Purchase revenue", "Total revenue"]}
GA4_OPTIONAL = {"total_users": ["Total users", "Users"], "engaged_sessions": ["Engaged sessions"]}
SOURCE_MEDIUM = [["Session source / medium"], ["Session source"]]
LANDING = ["Landing page + query string", "Landing page"]


def kind_of(header):
    """Which of TraceIT's files this export is, from its columns."""
    if header is None:
        return None
    has = lambda aliases: any(a in header for a in aliases)
    if has(CHANGES["timestamp"]) and has(CHANGES["changes"]):
        return "ads_change_history"
    if has(["Session source / medium", "Session source"]):
        return "ga4_landing_page" if has(LANDING) else "ga4_source_medium"
    if has(KEYWORD["keyword"]):
        return "ads_keyword_daily"
    if has(["Campaign"]) and has(["Cost"]):
        return "ads_campaign_daily"
    return None


def ads_rows(name, kind, header, body, meta):
    spec = CAMPAIGN if kind == "ads_campaign_daily" else KEYWORD
    missing = [aliases[0] for aliases in spec.values() if column(header, aliases) is None]
    if missing:
        raise ImportRefused(f"{name}: add the column(s) {', '.join(missing)} in Google Ads before exporting.")
    at = {field: column(header, aliases) for field, aliases in spec.items()}
    shares = {field: column(header, aliases) for field, aliases in SHARES.items()} if kind == "ads_campaign_daily" else {}
    currency_at = column(header, ["Currency code", "Currency"])
    totals, data = [], []
    for row in body:
        row = row + [""] * (len(header) - len(row))
        if row[0].lower().startswith("total"):
            totals.append(row)
        else:
            data.append(row)
    if not data:
        raise ImportRefused(f"{name}: no data rows under the header.")
    numeric = [row[i] for row in data + totals for f, i in at.items() if f in ADS_METRICS]
    style = number_style(numeric, name)
    read_date = date_parser([row[at["date"]] for row in data], name)
    rows = []
    for row in data:
        if currency_at is not None and row[currency_at] and row[currency_at] != meta["currency"]:
            raise ImportRefused(f"{name}: rows are in {row[currency_at]}, but the client's currency is "
                                f"{meta['currency']}.")
        try:
            campaign_id = int(re.sub(r"\D", "", row[at["campaign_id"]]))
        except ValueError:
            raise ImportRefused(f"{name}: Campaign ID {row[at['campaign_id']]!r} is not a number.") from None
        item = dict(date=read_date(row[at["date"]]), campaign_id=campaign_id, campaign_name=row[at["campaign_name"]],
                    device=mapped(DEVICES, row[at["device"]], name, "device"))
        for field in ADS_METRICS:
            value = parse_number(row[at[field]], style, name, field)
            if value is None or value < 0:
                raise ImportRefused(f"{name}: {field} value {row[at[field]]!r} cannot be used.")
            item[field] = value
        if kind == "ads_campaign_daily":
            item["campaign_type"] = upper_label(row[at["campaign_type"]])
            for field, index in shares.items():
                # "--" means Google reports no share (for example, not a Search campaign): unknown, not 0.
                item[field] = (parse_number(row[index], style, name, field)
                               if index is not None and row[index].strip() not in ("", "--") else None)
        else:
            item.update(ad_group=row[at["ad_group"]], keyword=row[at["keyword"]].strip("[]\"+ "),
                        match_type=mapped(MATCH, row[at["match_type"]], name, "match type"))
        rows.append(item)
    check_totals(name, rows, totals, at, style)
    from sources import _merge  # Same grain rule as live data: duplicate grains are summed.
    grain = ("date", "campaign_id", "device") if kind == "ads_campaign_daily" else \
        ("date", "campaign_id", "ad_group", "keyword", "match_type", "device")
    rows = _merge(rows, grain, tuple(ADS_METRICS))
    tag = "camp" if kind == "ads_campaign_daily" else "kw"
    for index, row in enumerate(rows):
        row["row_id"] = f"{meta['client_id']}-imp{tag}-{index:06d}"
    return rows


def check_totals(name, rows, totals, at, style):
    """Google Ads ends a report with Total rows; the imported rows must add up to one of them."""
    if not totals:
        return
    sums = {field: sum(row[field] for row in rows) for field in ("cost", "conversions", "clicks", "impressions")}
    slack = {"cost": 0.005 * len(rows) + 0.01, "conversions": 0.005 * len(rows) + 0.01, "clicks": 0.5,
             "impressions": 0.5}
    differences = []
    for total in totals:
        values = {field: parse_number(total[at[field]], style, name, field) for field in sums}
        gaps = {field: values[field] - sums[field] for field in sums if values[field] is not None}
        if all(abs(gap) <= slack[field] for field, gap in gaps.items()):
            return
        differences.append((total[0], gaps))
    label, gaps = min(differences, key=lambda item: sum(abs(g) for g in item[1].values()))
    worst = max(gaps, key=lambda field: abs(gaps[field]) / (slack[field] or 1))
    raise ImportRefused(f"{name}: the rows do not add up to the export's own '{label}' row ({worst} differs by "
                        f"{gaps[worst]:,.2f}). Re-export the full report without filters.")


# ---- Google Ads change history -------------------------------------------------------------------------

CHANGE_RULES = [
    (r"bid strategy(?: type)? changed from (.+?) to (.+)", "CAMPAIGN", "BIDDING_STRATEGY"),
    (r"target (?:cpa|roas)[^:]*? changed from (.+?) to (.+)", "CAMPAIGN", "BIDDING_STRATEGY_TARGET"),
    (r"budget[^:]*? changed from (.+?) to (.+)", "CAMPAIGN_BUDGET", "DAILY_BUDGET"),
    (r"max\.? cpc[^:]*? changed from (.+?) to (.+)", "AD_GROUP", "CPC_BID"),
    (r"final url[^:]*? changed from (.+?) to (.+)", "AD", "FINAL_URL"),
    (r"(?:count|counting)[^:]*? changed from (.+?) to (.+)", "CONVERSION_ACTION", "COUNTING_TYPE"),
    (r"attribution model[^:]*? changed from (.+?) to (.+)", "CONVERSION_ACTION", "ATTRIBUTION_MODEL"),
    (r"(?:headline|description)[^:]*? changed from (.+?) to (.+)", "AD", "AD_COPY"),
    (r"status changed from enabled to paused", "KEYWORD", "KEYWORD_PAUSED"),
]


def classify(text):
    lower = text.lower()
    if "negative keyword" in lower and "added" in lower:
        return "NEGATIVE_KEYWORD", "KEYWORD_ADDED", "", text
    if "keyword" in lower and "added" in lower:
        return "KEYWORD", "KEYWORD_ADDED", "", text
    for pattern, resource, change in CHANGE_RULES:
        match = re.search(pattern, text, re.I)
        if match:
            old, new = (match.group(1), match.group(2)) if match.groups() else ("ENABLED", "PAUSED")
            return resource, change, old.strip(" .\"'"), new.strip(" .\"'")
    return "OTHER", "OTHER", "", text


STAMPS = ("%b %d, %Y, %I:%M:%S %p", "%b %d, %Y %I:%M:%S %p", "%b %d, %Y, %H:%M:%S", "%Y-%m-%d %H:%M:%S",
          "%Y-%m-%dT%H:%M:%S", "%b %d, %Y, %I:%M %p", "%Y-%m-%d %H:%M")


def change_rows(name, header, body, meta):
    missing = [aliases[0] for field, aliases in CHANGES.items() if field != "user" and column(header, aliases) is None]
    if missing:
        raise ImportRefused(f"{name}: change history needs the column(s) {', '.join(missing)}.")
    at = {field: column(header, aliases) for field, aliases in CHANGES.items()}
    zone, rows = ZoneInfo(meta["timezone"]), []
    for index, row in enumerate(body):
        row = row + [""] * (len(header) - len(row))
        stamp = row[at["timestamp"]].replace(" ", " ")
        local = next((datetime.strptime(stamp, pattern) for pattern in STAMPS if _fits(stamp, pattern)), None)
        if local is None:
            raise ImportRefused(f"{name}: time {stamp!r} is in a format TraceIT does not read.")
        resource, change, old, new = classify(row[at["changes"]])
        rows.append(dict(change_event_id=f"{meta['client_id']}-impchg-{index:06d}",
                         timestamp_utc=local.replace(tzinfo=zone).astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                         user_email=row[at["user"]] if at["user"] is not None else "",
                         resource_type=resource, resource_name=row[at["campaign"]] or "Account",
                         change_type=change, old_value=old, new_value=new))
    return rows


def _fits(value, pattern):
    try:
        datetime.strptime(value, pattern)
        return True
    except ValueError:
        return False


# ---- GA4 ------------------------------------------------------------------------------------------------

def ga4_rows(name, kind, header, body, meta):
    missing = [aliases[0] for aliases in GA4_BASE.values() if column(header, aliases) is None]
    if kind == "ga4_landing_page" and column(header, LANDING) is None:
        missing.append(LANDING[0])
    combined = column(header, ["Session source / medium"])
    split = (column(header, ["Session source"]), column(header, ["Session medium"]))
    if combined is None and None in split:
        missing.append("Session source / medium")
    if missing:
        hint = " Add Date as a secondary dimension." if "Date" in missing else ""
        raise ImportRefused(f"{name}: add the column(s) {', '.join(missing)} in GA4 before exporting.{hint}")
    at = {field: column(header, aliases) for field, aliases in {**GA4_BASE, **GA4_OPTIONAL}.items()}
    warnings = []
    if header[at["purchase_revenue"]] == "Total revenue":
        warnings.append(f"{name}: uses Total revenue, which includes non-purchase revenue, as purchase revenue. "
                        "It is shown in the GA4 cross-check only; CPA does not use it.")
    data = [row + [""] * (len(header) - len(row)) for row in body]
    dimension = combined if combined is not None else split[0]
    data = [row for row in data if row[dimension] and row[dimension].lower() not in ("total", "grand total")
            and row[at["date"]]]
    numeric = [row[i] for row in data for f, i in at.items() if f != "date" and i is not None]
    style = number_style(numeric, name)
    read_date = date_parser([row[at["date"]] for row in data], name)
    rows = []
    for index, row in enumerate(data):
        if combined is not None:
            source, _, medium = row[combined].partition(" / ")
        else:
            source, medium = row[split[0]], row[split[1]]
        item = dict(row_id=f"{meta['client_id']}-imp{'lp' if kind == 'ga4_landing_page' else 'sm'}-{index:06d}",
                    date=read_date(row[at["date"]]), session_source=source.strip(), session_medium=medium.strip())
        if kind == "ga4_landing_page":
            item["landing_page"] = row[column(header, LANDING)]
        for field in (*GA4_BASE, *GA4_OPTIONAL):
            if field == "date":
                continue
            item[field] = parse_number(row[at[field]], style, name, field) if at[field] is not None else None
        rows.append(item)
    return rows, warnings


# ---- Putting a client together --------------------------------------------------------------------------

def convert(files, meta):
    """files: [(filename, bytes)]. Returns ({fixture name: document}, notes, warnings).

    Fixture JSON (by filename) and Google exports (recognised by their columns) can be mixed. Every one of
    the five data files must be present exactly once."""
    if len(files) > MAX_FILES:
        raise ImportRefused(f"Upload at most {MAX_FILES} files at a time.")
    documents, notes, warnings = {}, {}, []
    for filename, data in files:
        if len(data) > MAX_FILE_BYTES:
            raise ImportRefused(f"{filename}: larger than {MAX_FILE_BYTES // 2**20} MB.")
        stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if stem.endswith(".json"):
            name = stem[:-5]
            if name not in FIXTURE_FILES:
                raise ImportRefused(f"{stem}: not one of TraceIT's file names ({', '.join(FIXTURE_FILES)}).")
            try:
                document = json.loads(decode(data, stem))
            except json.JSONDecodeError:
                raise ImportRefused(f"{stem}: not valid JSON.") from None
            if name == "meta":
                meta = {**document, **{k: v for k, v in meta.items() if v}}
                continue
            put(documents, notes, name, document, f"{stem} (TraceIT JSON)")
            continue
        text = decode(data, stem)
        header, body = table(text, stem, [["Cost", "Sessions", "Changes", "Change"]])
        kind = kind_of(header)
        if kind is None:
            raise ImportRefused(f"{stem}: not recognised as a Google Ads campaign, keyword or change history "
                                "report, or a GA4 source/medium or landing-page report.")
        put(documents, notes, kind, None, f"{stem} (Google export)")
        documents[kind] = (stem, header, body)
    missing = [n for n in FIXTURE_FILES[1:] if n not in documents]
    if missing:
        raise ImportRefused("Still needed: " + ", ".join(n + ".json or its export" for n in missing) + ".")
    for field in ("client_id", "client_name", "currency", "timezone", "google_ads_customer_id", "ga4_property"):
        if not str(meta.get(field) or "").strip():
            raise ImportRefused(f"Client details: {field.replace('_', ' ')} is required.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", meta["client_id"]):
        raise ImportRefused("Client ID may use letters, numbers, '-' and '_' only.")
    try:
        ZoneInfo(meta["timezone"])
    except Exception:
        raise ImportRefused(f"Timezone {meta['timezone']!r} is not an IANA timezone such as Europe/London.") from None
    header_ads = {k: meta[k] for k in ("client_id", "client_name", "currency", "timezone", "google_ads_customer_id")}
    header_ga = {k: meta[k] for k in ("client_id", "client_name", "currency", "timezone", "ga4_property")}
    for name, value in list(documents.items()):
        if not isinstance(value, tuple):
            continue
        stem, header, body = value
        if name in ("ads_campaign_daily", "ads_keyword_daily"):
            rows = ads_rows(stem, name, header, body, meta)
        elif name == "ads_change_history":
            rows = change_rows(stem, header, body, meta)
        else:
            rows, extra = ga4_rows(stem, name, header, body, meta)
            warnings.extend(extra)
        documents[name] = dict(header_ga if name.startswith("ga4") else header_ads, rows=rows)
    for name, document in documents.items():
        if document.get("client_id") != meta["client_id"]:
            document["client_id"] = meta["client_id"]  # JSON from another folder name: bind to this client.
    dates = sorted(r["date"] for r in documents["ads_campaign_daily"].get("rows", []))
    if not dates:
        raise ImportRefused("The campaign data has no rows.")
    meta = {**{k: meta[k] for k in ("client_id", "client_name", "currency", "timezone", "google_ads_customer_id",
                                    "ga4_property")},
            "data_start": meta.get("data_start") or dates[0], "data_end": meta.get("data_end") or dates[-1]}
    documents["meta"] = meta
    unknown = sum(r["change_type"] == "OTHER" for r in documents["ads_change_history"].get("rows", []))
    if unknown:
        warnings.append(f"{unknown} change history entries are kept as Other changes: TraceIT could not tell "
                        "which kind of edit they are.")
    return documents, notes, warnings


def put(documents, notes, name, document, note):
    if name in documents:
        raise ImportRefused(f"Two files provide {name}: {notes[name]} and {note}. Keep one.")
    documents[name] = document
    notes[name] = note


def from_upload(items):
    """[{name, content (base64)}] from the browser, with zips expanded safely."""
    import zipfile
    files = []
    for item in items:
        try:
            data = base64.b64decode(item["content"], validate=True)
        except (KeyError, ValueError):
            raise ImportRefused(f"{item.get('name', 'a file')}: the upload was damaged. Try again.") from None
        name = str(item.get("name", ""))
        if name.lower().endswith(".zip"):
            try:
                archive = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                raise ImportRefused(f"{name}: not a valid zip file.") from None
            members = [m for m in archive.infolist() if not m.is_dir() and not m.filename.startswith("__MACOSX")]
            if len(members) > MAX_FILES:
                raise ImportRefused(f"{name}: holds more than {MAX_FILES} files; zip one client at a time.")
            for member in members:
                if member.file_size > MAX_FILE_BYTES:
                    raise ImportRefused(f"{member.filename}: larger than {MAX_FILE_BYTES // 2**20} MB.")
                # Only the base name is used; paths inside the zip are never written anywhere.
                files.append((member.filename.rsplit("/", 1)[-1], archive.read(member)))
        else:
            files.append((name, data))
    return files
