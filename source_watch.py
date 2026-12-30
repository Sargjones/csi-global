"""Once a week, reads the pages our figures come from and looks for notices that a source
is about to pause, move or close. New notices become one GitHub issue, which GitHub emails
to anyone watching this repository.

Pages are listed in source_pages.json. What has been reported is kept in source_watch.json,
so the same notice is never sent twice. Run by hand with:  python source_watch.py --now
"""
import hashlib
import html
import json
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

import requests

HERE = Path(__file__).resolve().parent
STATE, PAGES = HERE / "source_watch.json", HERE / "source_pages.json"
NOTICE = re.compile(
    r"(temporarily|will be|has been|have been|been) suspended|\bupdates? .{0,30}(pause|paused|suspend)"
    r"|\bdiscontinu(e|ed|ing|ation)\b|\bdecommission|\bdeprecat|\bretiring\b|will be retired"
    r"|(will|is|are) (be )?(shut(ting)? down|clos(ed|ing) (down|permanently))|\bno longer (be )?(updated|available|maintained|supported|published)"
    r"|will no longer|end of (service|support|life)|service ends|new data provider|transition(ing)? to a new|will be replaced by"
    r"|is moving to a new|has moved to a new|migrat(e|ing) to a new", re.I)


def readable(raw):
    """The words on a page. Map-based sites (IMF PortWatch) keep theirs inside a coded block."""
    coded = re.findall(r'__SITE\s*=\s*"([^"]{200,})"', raw)
    raw += " ".join(unquote(c).replace('\\"', '"').replace("\\n", " ").replace("\\u003c", "<") for c in coded) if coded else ""
    raw = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", raw) if not coded else raw
    raw = re.sub(r"(?i)</?(p|div|li|br|h\d|td|tr|section|span)\b[^>]*>", " \n ", raw)
    return html.unescape(re.sub(r"<[^>]+>", " ", raw))


def notices(text):
    found = []
    for line in re.split(r"\n|(?<=[.!?])\s+", text):
        line = " ".join(line.split())
        if 25 <= len(line) and NOTICE.search(line):
            m = NOTICE.search(line)
            line = line if len(line) <= 280 else "…" + line[max(0, m.start() - 120):m.end() + 140] + "…"
            if line not in found:
                found.append(line)
    return found[:5]


def mark(*parts):
    return hashlib.sha1("|".join(parts).lower().encode()).hexdigest()[:12]


def overdue(today):
    """Our own signs of trouble: figures that have stopped, and hand checks that are due."""
    out = []
    try:
        ships = json.loads((HERE / "csi_data_latest.json").read_text(encoding="utf-8")).get("passages", {})
        newest = max(p["date"] for p in ships.values())
        if (today - date.fromisoformat(newest)).days > 14:
            out.append(("CSI-Global", "IMF PortWatch", "https://portwatch.imf.org/", f"No new ship counts since {newest}."))
    except (OSError, ValueError, KeyError):
        pass
    try:
        for key, p in json.loads((HERE / "passage_checks.json").read_text(encoding="utf-8")).items():
            for c in (p.get("counts", []) if isinstance(p, dict) else []):
                if (today - date.fromisoformat(c["to"])).days > c["good_for"]:
                    out.append(("CSI-Global", c["who"], "https://global.criticalto.ca/", f"Our second count for {key} ends {c['to']} and needs a fresh check."))
    except (OSError, ValueError, KeyError):
        pass
    return out


def main():
    today = date.today()
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if "--now" not in sys.argv and state.get("checked", "") > (today - timedelta(days=6)).isoformat():
        return print("Source check: done within the past week")
    seen, fails, new, unread = set(state.get("seen", [])), state.get("fails", {}), [], []
    web = requests.Session()
    web.headers["User-Agent"] = "CriticalTO source check (info@criticalto.ca)"
    for board, name, url, *_ in json.loads(PAGES.read_text(encoding="utf-8")):
        try:
            r = web.get(url, timeout=40)
            r.raise_for_status()
            if not re.search("html", r.headers.get("Content-Type", "html"), re.I):
                fails.pop(url, None)      # a data file or PDF: opening it is the check
                continue
            text = readable(r.text)
            fails.pop(url, None)
            if len(" ".join(text.split())) < 400:
                unread.append((board, name, url))
            for line in notices(text):
                if mark(url, line) not in seen:
                    new.append((board, name, url, line))
        except requests.RequestException as e:
            fails[url] = fails.get(url, 0) + 1
            print(f"  note  {name}: {type(e).__name__}")
            if fails[url] == 3:
                new.append((board, name, url, "This page has not opened for three weekly checks in a row."))
        time.sleep(1)
    new += [n for n in overdue(today) if mark(n[2], n[3]) not in seen]
    print(f"Source check: {len(new)} new notice(s), {len(unread)} page(s) a robot cannot read")
    if new:
        body = ["These are the exact words found on pages our boards rely on. Some will be harmless.\n"]
        body += [f"- **{b}: [{n}]({u})**\n  > {t.replace('@', '(at)')}" for b, n, u, t in new]
        if unread:
            body += ["\nThese pages show almost no text to a robot, so look at them yourself now and then:"]
            body += [f"- [{n}]({u})" for b, n, u in unread]
        repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
        if not (repo and token):
            return print("\n".join(body))
        r = requests.post(f"https://api.github.com/repos/{repo}/issues", timeout=40,
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                          json={"title": f"Source check, {today}: {len(new)} to read", "body": "\n".join(body)})
        if r.status_code != 201:
            return print(f"  FAIL  could not open the issue: {r.status_code}. It will try again next run.")
        seen |= {mark(u, t) for b, n, u, t in new}
    STATE.write_text(json.dumps({"checked": today.isoformat(), "seen": sorted(seen), "fails": fails,
                                 "cannot_read": [n for b, n, u in unread]}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
