#!/usr/bin/env python3
"""
Scrapes LinkedIn Jobs for Easy Apply listings via the unauthenticated guest
API — no Playwright, no stored session needed.  Called by listener.py on the
Mac mini, whose residential IP is not rate-limited by LinkedIn.

Usage:
    python3 scrape_linkedin_jobs.py --keywords "service desk" --location "" --max 50

Prints JSON array to stdout: [{job_id, title, company, location, url}, ...]
On error prints {"error": "..."} and exits 0 (listener treats this as a soft fail).
"""

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

ENDPOINT    = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
PAGE_SIZE   = 25
REQ_TIMEOUT = 20
PAUSE_S     = 2.0   # between pages

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-NZ,en;q=0.9",
    "Referer": "https://www.linkedin.com/jobs/search/",
}

GEO_IDS = {
    "new zealand":    "105490917",
    "nz":             "105490917",
    "united kingdom": "101165590",
    "uk":             "101165590",
    "singapore":      "102454443",
    "sg":             "102454443",
}
DEFAULT_GEO_IDS = ["105490917", "101165590", "102454443"]  # NZ, UK, Singapore

# f_WT values: 1=on-site, 2=remote, 3=hybrid. Empty list = no filter (all types).
GEO_WORK_TYPES = {
    "105490917": [],    # NZ — all three
    "101165590": ["2"], # UK — remote only
    "102454443": ["2"], # Singapore — remote only
}


def fail(reason: str) -> None:
    print(json.dumps({"error": reason}))
    sys.exit(0)


def resolve_geo_ids(location: str) -> list[str]:
    loc = location.strip().strip("'\"")
    if not loc:
        return DEFAULT_GEO_IDS
    result = []
    for part in [p.strip() for p in loc.split(",") if p.strip()]:
        if part.isdigit():
            result.append(part)
        else:
            geo = GEO_IDS.get(part.lower())
            if not geo:
                fail(f"unknown location {part!r} — pass a numeric LinkedIn geoId "
                     f"or one of: {', '.join(GEO_IDS)}")
            result.append(geo)
    return result


# ── HTML card parser ──────────────────────────────────────────────────────────

class CardParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.jobs: list[dict] = []
        self._cur: dict = {}
        self._in_title = self._in_company = self._in_location = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "div" and "base-search-card" in a.get("class", ""):
            m = re.search(r"jobPosting:(\d+)", a.get("data-entity-urn", ""))
            if m:
                self._cur = {"job_id": m.group(1)}
        if tag == "h3" and "base-search-card__title" in a.get("class", ""):
            self._in_title = True
        if tag == "h4" and "base-search-card__subtitle" in a.get("class", ""):
            self._in_company = True
        if tag == "span" and "job-search-card__location" in a.get("class", ""):
            self._in_location = True

    def handle_data(self, data):
        data = data.strip()
        if not data:
            return
        if self._in_title:
            self._cur["title"] = data
            self._in_title = False
        if self._in_company:
            self._cur.setdefault("company", data)
            self._in_company = False
        if self._in_location:
            self._cur["location"] = data
            self._in_location = False

    def handle_endtag(self, tag):
        if tag == "div" and self._cur.get("job_id") and self._cur.get("title"):
            jid = self._cur["job_id"]
            self._cur.setdefault("url", f"https://www.linkedin.com/jobs/view/{jid}/")
            self._cur.setdefault("company", "")
            self._cur.setdefault("location", "")
            self.jobs.append(self._cur.copy())
            self._cur = {}


# ── Network ───────────────────────────────────────────────────────────────────

def _fetch_page(keywords: str, geo_id: str, start: int, work_types: list) -> str:
    params: dict = {
        "keywords": keywords,
        "geoId":    geo_id,
        "f_LF":     "f_AL",   # Easy Apply only
        "sortBy":   "DD",
        "start":    start,
        "count":    PAGE_SIZE,
    }
    if work_types:
        params["f_WT"] = work_types  # repeated params via doseq=True
    query = urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(f"{ENDPOINT}?{query}", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keywords", default="service desk")
    parser.add_argument("--location", default="")
    parser.add_argument("--max", type=int, default=50)
    args = parser.parse_args()

    geo_ids  = resolve_geo_ids(args.location)
    all_jobs: dict[str, dict] = {}

    try:
        for geo_id in geo_ids:
            work_types = GEO_WORK_TYPES.get(geo_id, [])
            start = 0
            while True:
                html = _fetch_page(args.keywords, geo_id, start, work_types)
                p = CardParser()
                p.feed(html)

                for j in p.jobs:
                    if j["job_id"] not in all_jobs:
                        if work_types == ["2"]:
                            loc = j.get("location", "").lower()
                            has_type = any(t in loc for t in ["(remote)", "(on-site)", "(hybrid)"])
                            if has_type and "(remote)" not in loc:
                                continue
                        all_jobs[j["job_id"]] = j

                print(f"geoId={geo_id} start={start}: {len(p.jobs)} cards "
                      f"(total: {len(all_jobs)})", file=sys.stderr)

                if len(p.jobs) < PAGE_SIZE or (args.max > 0 and start + PAGE_SIZE >= args.max):
                    break
                start += PAGE_SIZE
                time.sleep(PAUSE_S)

    except Exception as e:
        fail(str(e))

    print(json.dumps(list(all_jobs.values())))


if __name__ == "__main__":
    main()
