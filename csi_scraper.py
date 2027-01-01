"""Collects the figures for the Global supply board (global.criticalto.ca).

Writes two files the page reads:
  csi_data_latest.json   the newest figure from each source, with its date
  csi_data_series.json   the history behind the charts

Most sources need no key. Exchange rates (Open Exchange Rates) and radar (Global Fishing
Watch) do. Second counts for the sea passages are checked by hand in passage_checks.json.
If a source cannot be read, its last good figure stays, with its own date, and the
page shows how old it is. A missing reading is never reported as normal.
"""
import csv
import io
import json
import os
import re
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

import requests

HERE = Path(__file__).resolve().parent
LATEST, SERIES = HERE / "csi_data_latest.json", HERE / "csi_data_series.json"
WEB = requests.Session()
WEB.headers["User-Agent"] = "CriticalTO Global supply (info@criticalto.ca)"

# The sea passages, matched by a word in the IMF's own name for each
PASSAGES = {"hormuz": "Hormuz", "bab": "Mandeb", "suez": "Suez", "panama": "Panama",
            "malacca": "Malacca", "cape": "Good Hope"}
PORTWATCH = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
             "Daily_Chokepoints_Data/FeatureServer/0/query")
CURRENCIES = ("BDT", "BOB", "CLP", "ETB", "KES", "MXN", "NPR", "PEN")
PINK = {"urea": "urea", "dap": "dap", "gas_europe": "natural gas, europe"}


def get(url, **kw):
    r = WEB.get(url, timeout=60, **kw)
    r.raise_for_status()
    return r


def fresh(day, limit, today):
    if (today - day).days > limit:
        raise ValueError(f"newest figure is from {day}")


# ---- Ships through each passage: IMF PortWatch ---------------------------------------
# The full table as one file. The IMF's query service has been slow since October 2026 and
# refuses anything that takes it more than about ten seconds, so it is only the second choice.
PORT_FILE = "https://hub.arcgis.com/api/download/v1/items/3da2b9ca97684916b75c4013f95d18ab/csv"
PORT_IDS = {"Suez": 1, "Panama": 2, "Mandeb": 4, "Malacca": 5, "Hormuz": 6, "Good Hope": 7}


def port_rows():
    """Every row of the IMF file since 2022, as (name, day, ships)."""
    for wait in (0, 15, 30):            # the file is sometimes still being prepared
        time.sleep(wait)
        r = get(PORT_FILE, params={"redirect": "true", "layers": "0"})
        text = r.content.decode("utf-8-sig", "replace")
        if "portname" in text[:2000].lower():
            break
    else:
        raise ValueError(f"no table in the file: {text[:80]!r}")
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        row = {(k or "").strip().lower(): v for k, v in row.items()}
        try:
            if row.get("year") and row.get("month") and row.get("day"):
                day = date(int(float(row["year"])), int(float(row["month"])), int(float(row["day"])))
            else:
                day = date(*map(int, re.match(r"(\d{4})[-/](\d\d?)[-/](\d\d?)", row["date"]).groups()))
            if day.year >= 2022:
                out.append((row["portname"], day, float(row["n_total"])))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    if len(out) < 5000:
        raise ValueError(f"only {len(out)} rows read from the file")
    return out


def port_query(word, today):
    """The same figures from the query service, a year at a time to keep each request short."""
    days = {}
    for year in range(2022, today.year + 1):
        body = get(PORTWATCH, params={
            "where": f"portid='chokepoint{PORT_IDS[word]}' AND year={year}",
            "outFields": "portname,year,month,day,n_total", "resultRecordCount": 1000, "f": "json"}).json()
        if "error" in body:
            raise ValueError(body["error"].get("message", "query refused"))
        for a in (f["attributes"] for f in body.get("features", [])):
            if word not in str(a["portname"]):
                raise ValueError(f"asked for {word}, got {a['portname']}")
            if a.get("n_total") is not None:
                days[date(int(a["year"]), int(a["month"]), int(a["day"]))] = float(a["n_total"])
    return days


def passage(word, today, rows=None):
    """Average ships a day for each week since January 2022, newest week last."""
    days = {d: n for name, d, n in rows or [] if word in name} or port_query(word, today)
    if len(days) < 400:
        raise ValueError(f"only {len(days)} days returned")
    last = max(days)
    fresh(last, 45, today)
    base = [v for d, v in days.items() if d.year == 2022]
    if len(base) < 350:
        raise ValueError("2022 is incomplete")
    base, weeks, end = sum(base) / len(base), [], last
    while end >= date(2022, 1, 7):
        week = [days[d] for d in (end - timedelta(days=i) for i in range(7)) if d in days]
        if len(week) >= 5:
            weeks.append([end.isoformat(), round(sum(week) / len(week), 1)])
        end -= timedelta(days=7)
    weeks.reverse()
    now = weeks[-1][1]
    return {"date": last.isoformat(), "ships": now, "ships_2022": round(base, 1),
            "change": round((now / base - 1) * 100)}, weeks


# ---- World food prices: FAO ----------------------------------------------------------
def food(today):
    page = "https://www.fao.org/worldfoodsituation/foodpricesindex/en/"
    html = get(page).text
    links = [urljoin(page, h.replace("&amp;", "&")) for h in re.findall(r'href="([^"]+)"', html)]
    errors = []
    for ext in (".csv", ".xlsx"):
        for link in [h for h in links if ext in h.lower() and "ndices" in h]:
            try:
                raw = get(link).content
                rows = (list(csv.reader(io.StringIO(raw.decode("utf-8-sig", "replace")))) if ext == ".csv"
                        else next(r for n, r in workbook(raw) if "month" in n.lower()))
                pts = food_rows(rows)
                fresh(date.fromisoformat(pts[-1][0] + "-01"), 100, today)
                return pts
            except Exception as e:
                errors.append(str(e)[:80])
    # No table: read the newest month from the sentence at the top of the page
    m = re.search(r"averaged\s+([\d.]+)\s+points\s+in\s+(\w+\s+\d{4})", re.sub(r"<[^>]+>", " ", html))
    if not m:
        raise ValueError("; ".join(errors) or "no table and no sentence found")
    month = datetime.strptime(m[2], "%B %Y").date()
    fresh(month, 100, today)
    return [[month.strftime("%Y-%m"), float(m[1])]]


def food_rows(rows):
    pts = []
    for r in rows:
        if len(r) < 2:
            continue
        m, d = str(r[0]).strip(), None
        if re.match(r"\d{4}-\d\d", m):
            d = m[:7]
        elif re.fullmatch(r"\d{1,2}/\d{4}", m):
            d = f"{m[-4:]}-{int(m.split('/')[0]):02d}"
        elif re.fullmatch(r"\d{5}(\.0)?", m):          # a spreadsheet date
            d = (date(1899, 12, 30) + timedelta(days=int(float(m)))).strftime("%Y-%m")
        try:
            v = float(r[1])
        except (TypeError, ValueError):
            continue
        if d and d >= "2018-01" and 40 < v < 300:
            pts.append([d, round(v, 1)])
    pts.sort()
    if len(pts) < 24:
        raise ValueError(f"only {len(pts)} months read")
    return pts


# ---- Fertilizer and gas: World Bank "Pink Sheet" -------------------------------------
def pink_sheet(today):
    page = "https://www.worldbank.org/en/research/commodity-markets"
    m = re.search(r'href="([^"]*Historical-Data-Monthly[^"]*\.xlsx)"', get(page).text, re.I)
    if not m:
        raise ValueError("no link to the monthly file")
    rows = next(r for n, r in workbook(get(urljoin(page, m[1])).content) if "monthly prices" in n.lower())
    clean = lambda c: re.sub(r"[\s*]+", " ", str(c or "")).strip().lower()
    head = next(r for r in rows if "urea" in [clean(c) for c in r])
    out = {}
    for key, name in PINK.items():
        col = [clean(c) for c in head].index(name)
        pts = []
        for r in rows:
            d = re.fullmatch(r"(\d{4})M(\d\d)", str(r[0] if r else "").strip())
            if d and d[1] >= "2019" and len(r) > col:
                try:
                    pts.append([f"{d[1]}-{d[2]}", round(float(r[col]), 2)])
                except (TypeError, ValueError):
                    pass
        if len(pts) < 24:
            raise ValueError(f"only {len(pts)} months of {name}")
        fresh(date.fromisoformat(pts[-1][0] + "-01"), 100, today)
        out[key] = pts
    return out


def workbook(raw):
    """Yield (sheet name, rows) from an .xlsx file, using only what Python ships with."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rid = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    z = zipfile.ZipFile(io.BytesIO(raw))
    words = []
    if "xl/sharedStrings.xml" in z.namelist():
        words = ["".join(t.text or "" for t in si.iter("{%s}t" % ns["m"]))
                 for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)]
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    for sheet in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", ns):
        target = rels[sheet.get(rid)].lstrip("/")
        rows = []
        for row in ET.fromstring(z.read(target if target.startswith("xl/") else "xl/" + target)).iter("{%s}row" % ns["m"]):
            cells = []
            for c in row.findall("m:c", ns):
                col = 0
                for ch in re.match(r"[A-Z]+", c.get("r"))[0]:
                    col = col * 26 + ord(ch) - 64
                v, inline = c.find("m:v", ns), c.find("m:is", ns)
                val = ("".join(t.text or "" for t in inline.iter("{%s}t" % ns["m"])) if inline is not None
                       else None if v is None else words[int(v.text)] if c.get("t") == "s" else v.text)
                cells += [None] * (col - 1 - len(cells)) + [val]
            rows.append(cells)
        yield sheet.get("name"), rows


# ---- Exchange rates ------------------------------------------------------------------
def rates():
    key = os.environ.get("OPENEXCHANGERATES_APP_ID", "")
    if not key:
        raise ValueError("no key set")
    # Never print this address: it holds the key
    try:
        r = WEB.get("https://openexchangerates.org/api/latest.json", params={"app_id": key}, timeout=60)
    except requests.RequestException:
        raise ValueError("no answer") from None
    if not r.ok:
        raise ValueError(f"refused with code {r.status_code}")
    body = r.json()
    day = datetime.fromtimestamp(body["timestamp"], timezone.utc).date().isoformat()
    return day, {c: round(float(body["rates"][c]), 4) for c in CURRENCIES if c in body["rates"]}


# ---- Food prices in shops, by country: FAO consumer price indices ---------------------
SHOPS = {"Kenya": "KEN", "Peru": "PER", "Bangladesh": "BGD", "Bolivia (Plurinational State of)": "BOL", "Jamaica": "JAM", "Canada": "CAN"}
SHOP_FILES = ["https://bulks-faostat.fao.org/production/ConsumerPriceIndices_E_All_Data_(Normalized).zip",
              "https://fenixservices.fao.org/faostat/static/bulkdownloads/ConsumerPriceIndices_E_All_Data_(Normalized).zip"]


def shop_rows(raw):
    """Yearly change in shop food prices since 2019, from the zip file."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = max((n for n in z.namelist() if n.lower().endswith(".csv")), key=lambda n: z.getinfo(n).file_size)
        with z.open(name) as f:
            for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace")):
                code = SHOPS.get((row.get("Area") or "").strip())
                if not code or (row.get("Item") or "").strip().lower() != "food price inflation":
                    continue
                try:
                    month = datetime.strptime(row["Months"].strip()[:3], "%b").month
                    year, value = int(row["Year"]), float(row["Value"])
                except (KeyError, ValueError):
                    continue
                if year >= 2019 and -50 < value < 500:
                    out.setdefault(code, {})[f"{year}-{month:02d}"] = round(value, 1)
    return {c: sorted(map(list, p.items())) for c, p in out.items()}


def shop_food(today):
    error = None
    for url in SHOP_FILES:
        try:
            found = shop_rows(get(url).content)
            if len(found) < 3:
                raise ValueError(f"only {len(found)} countries found")
            newest = max(p[-1][0] for p in found.values())
            fresh(date.fromisoformat(newest + "-28"), 300, today)
            return found
        except Exception as e:
            error = e
    raise error


# ---- Ebola: European Centre for Disease Prevention and Control -----------------------
def ebola(today):
    page = "https://www.ecdc.europa.eu/en/public-health-events/2026-eip-00026"
    html = get(page).text
    days = sorted(set(re.findall(r"2026-eip-00026/(\d{4}-\d\d-\d\d)", html)))
    if days:
        page += "/" + days[-1]
        html = get(page).text
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html).replace("&nbsp;", " "))
    m = re.search(r"As of (\d{1,2} \w+ \d{4}), the Democratic Republic of the Congo.{0,120}?total of ([\d ,]+?) confirmed cases, "
                  r"including ([\d ,]+?) related deaths", text)
    if not m:
        raise ValueError("the usual sentence was not found")
    day = datetime.strptime(m[1], "%d %B %Y").date()
    fresh(day, 60, today)
    n = lambda s: int(re.sub(r"\D", "", s))
    return {"date": day.isoformat(), "cases": n(m[2]), "deaths": n(m[3]), "url": page}


# ---- Radar: Global Fishing Watch -----------------------------------------------------
# Radar sees a ship whether or not its radio signal is on. Satellites pass only every few
# days, so this cannot count crossings. It can show what share of ships had no signal.
# Radar results leave out the first kilometre from shore, so the canals cannot be covered.
RADAR = "https://gateway.api.globalfishingwatch.org/v3/4wings/report"
RADAR_LAST = "https://gateway.api.globalfishingwatch.org/v3/4wings/last-report"
RADAR_BOX = {"hormuz": (55.6, 25.7, 57.2, 27.0), "bab": (42.6, 12.2, 43.8, 13.6),
             "malacca": (100.6, 1.9, 102.6, 3.6)}


def radar_count(box, matched, first, last, big_only=True):
    """How many sightings radar made in a box between two days."""
    w, s, e, n = box
    head = {"Authorization": "Bearer " + os.environ["GFW_API_KEY"].strip()}
    want = f"matched='{matched}'" + (" AND neural_vessel_type='Likely non-fishing'" if big_only else "")
    ask = {"spatial-resolution": "LOW", "temporal-resolution": "ENTIRE", "datasets[0]": "public-global-sar-presence:latest",
           "date-range": f"{first},{last}", "format": "JSON", "filters[0]": want}
    area = {"geojson": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}}
    r = WEB.post(RADAR, params=ask, json=area, headers=head, timeout=130)
    for _ in range(4):                  # one report at a time, and a slow one is collected later
        if r.status_code == 429:
            time.sleep(45)
            r = WEB.post(RADAR, params=ask, json=area, headers=head, timeout=130)
        elif r.status_code in (502, 503, 504, 524):
            time.sleep(45)
            r = WEB.get(RADAR_LAST, headers=head, timeout=130)
        else:
            break
    if r.status_code != 200:
        raise ValueError(f"answered {r.status_code}: {r.text[:120]}")
    body = r.json()
    if "entries" not in body:
        raise ValueError(f"no entries: {str(body)[:120]}")
    rows = [x for part in body["entries"] or [] if part for v in part.values() for x in (v or [])]
    if rows and not any("detections" in x for x in rows):
        raise ValueError(f"no detections in the answer: {sorted(rows[0])}")
    return sum(int(x.get("detections") or 0) for x in rows)


def radar(today):
    """The past 30 days, up to a week ago, and the same days a year earlier."""
    last = today - timedelta(days=8)
    out, big = {}, True
    for key, box in RADAR_BOX.items():
        got = {}
        for name, end in (("now", last), ("year_ago", last - timedelta(days=364))):
            days = (end - timedelta(days=29)).isoformat(), end.isoformat()
            try:
                off, on = (radar_count(box, m, *days, big) for m in ("false", "true"))
            except ValueError as e:
                if not big or out or got or "answered 4" not in str(e) or re.search("answered 40[13]", str(e)):
                    raise
                big = False             # the ship-type filter was refused, so count every ship
                off, on = (radar_count(box, m, *days, big) for m in ("false", "true"))
            got[name] = {"from": days[0], "to": days[1], "no_signal": off, "seen": off + on}
        out[key] = got
    if not sum(p["now"]["seen"] for p in out.values()):
        raise ValueError("radar saw no ships anywhere, which cannot be right")
    return {"checked": today.isoformat(), "without_fishing_boats": big, "places": out}


# ---- St. Lawrence Seaway monthly traffic ---------------------------------------------
def pair(text, label):
    """Two years' totals and their difference, from a line such as '32 499 34 553 2054 6.32%'."""
    m = re.search(re.escape(label) + r"([\s\d,.%-]+)", text)
    words = re.findall(r"-?\d+", m[1].split("%")[0].replace(",", "")) if m else []
    for i in range(1, 3):
        for j in range(i + 1, i + 3):
            for k in range(j + 1, j + 3):
                try:
                    a, b, c = (int("".join(words[x:y])) for x, y in ((0, i), (i, j), (j, k)))
                except ValueError:
                    continue
                if a > 100 and abs(b - a - c) <= 1:
                    return a, b
    raise ValueError(f"could not read {label}")


def seaway(today):
    from pypdf import PdfReader
    month = today.replace(day=1)
    for _ in range(3):
        posted, month = month, (month - timedelta(days=1)).replace(day=1)
        r = WEB.get(f"https://greatlakes-seaway.com/wp-content/uploads/{posted:%Y/%m}/tonnage{month:%Y_%m}_en.pdf", timeout=60)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            text = " ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.content)).pages)
            (a, b), (c, d) = pair(text, "Total Cargo"), pair(text, "Total Transits")
            out = {"month": f"{month:%Y-%m}", "cargo": b, "cargo_before": a, "ships": d, "ships_before": c, "url": r.url}
            try:  # what the ships carried; left out if any line cannot be read
                both = {k: pair(text, name) for k, name in (
                    ("grain", "All Grain"), ("iron_ore", "Iron Ore"), ("coal", "Coal"), ("dry_bulk", "Dry Bulk"),
                    ("liquid_bulk", "Liquid Bulk"), ("general", "General Cargo"))}
                mix, before = ({k: v[i] for k, v in both.items()} for i in (1, 0))
                if abs(sum(mix.values()) - b) <= b * 0.01:
                    out["mix"], out["mix_before"] = mix, before
            except ValueError as e:
                print(f"  note  Seaway cargo types: {e}")
            return out
    raise ValueError("no monthly report found")


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main(today=None):
    today = today or datetime.now(timezone.utc).date()
    old, series = read(LATEST), read(SERIES)
    now = {k: old.get(k, {}) for k in ("passages", "ebola", "radar", "seaway")}
    failed = []

    def attempt(name, work):
        try:
            work()
            print(f"  ok    {name}")
        except Exception as e:
            failed.append(name)
            print(f"  FAIL  {name}: {type(e).__name__} {str(e)[:160]}")

    def ships(key, word):
        reading, weeks = passage(word, today, rows)
        now["passages"][key] = reading
        series.setdefault("ships", {})[key] = weeks

    def prices():
        pts = food(today)
        merged = dict(map(tuple, series.get("food", [])))
        merged.update(dict(map(tuple, pts)))
        series["food"] = sorted(map(list, merged.items()))

    def outbreak():
        found = ebola(today)
        if found["cases"] < now["ebola"].get("cases", 0):
            raise ValueError(f"total fell to {found['cases']}, so it was not used")
        now["ebola"] = found

    def money():
        day, r = rates()
        for c, v in r.items():
            pts = dict(map(tuple, series.setdefault("money", {}).get(c, [])))
            pts[day] = v
            series["money"][c] = sorted(map(list, pts.items()))

    rows = []
    try:
        rows = port_rows()
        print(f"  ok    IMF ship file, {len(rows)} rows")
    except Exception as e:
        print(f"  note  IMF ship file: {type(e).__name__} {str(e)[:160]}. Trying the query service.")
    for key, word in PASSAGES.items():
        attempt(f"Ships, {word}", lambda: ships(key, word))
    attempt("Food prices", prices)
    attempt("Fertilizer and gas", lambda: series.update(pink_sheet(today)))
    attempt("Exchange rates", money)
    # a large file that changes every few months, so once a week is enough
    if series.get("food_shops_checked", "") < (today - timedelta(days=6)).isoformat():
        attempt("Shop food prices by country",
                lambda: series.update(food_shops=shop_food(today), food_shops_checked=today.isoformat()))
    attempt("Ebola", outbreak)
    attempt("Seaway traffic", lambda: now.update(seaway=max(now["seaway"], seaway(today), key=lambda x: x.get("month", ""))))
    if not os.environ.get("GFW_API_KEY", "").strip():
        print("  note  Radar: no GFW_API_KEY yet, so it was skipped")
    elif now["radar"].get("checked", "") < (today - timedelta(days=6)).isoformat():
        attempt("Radar", lambda: now.update(radar=radar(today)))

    now["meta"] = {"generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "not_updated": failed}
    LATEST.write_text(json.dumps(now, indent=1), encoding="utf-8")
    SERIES.write_text(json.dumps(series, separators=(",", ":")), encoding="utf-8")
    print(f"{len(failed)} source(s) not updated" if failed else "Everything updated")


if __name__ == "__main__":
    main()
    sys.exit(0)
