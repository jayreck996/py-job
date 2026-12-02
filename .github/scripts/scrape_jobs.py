#!/usr/bin/env python3
"""
Called by .github/workflows/ (daily cron or dispatch).

Calls LinkedIn's unauthenticated guest job search API directly — no Mac mini,
no Playwright, no stored session needed.  Appends new Easy Apply jobs to the
XLS jobs CSV with status=pending.  Already-seen jobs are left untouched.

Env vars consumed:
  JOBS_CSV          path to jobs.csv inside the XLS checkout
  SEARCH_KEYWORDS   e.g. "software engineer"  (default: service desk)
  SEARCH_LOCATION   comma-separated names or geoIds; empty = NZ + UK + Singapore
  SEARCH_MAX        max jobs per location (default 50)
  RUN_LOG           path to LOG.log (optional)
"""

import csv
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

JOBS_CSV        = Path(os.environ["JOBS_CSV"])
SEARCH_KEYWORDS = os.environ.get("SEARCH_KEYWORDS", "service desk")
SEARCH_LOCATION = os.environ.get("SEARCH_LOCATION", "")
SEARCH_MAX      = int(os.environ.get("SEARCH_MAX", "50"))
RUN_LOG         = os.environ.get("RUN_LOG", "")

ENDPOINT        = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
PAGE_SIZE       = 25
REQUEST_TIMEOUT = 20
PAUSE_BETWEEN_PAGES = 2.5   # seconds between paginated requests (rate-limit buffer)
MAX_RETRIES     = 3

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
    "australia":      "101452733",
    "au":             "101452733",
}
DEFAULT_GEO_IDS = ["105490917", "101165590", "102454443"]  # NZ, UK, Singapore

LOG_FIELDS = ["run_at", "job", "type", "applied", "flagged", "confirmed", "requeued", "found", "new"]
FIELDNAMES = ["job_id", "title", "company", "location", "url", "status", "scraped_at", "applied_at", "notes"]


# ── HTML card parser ──────────────────────────────────────────────────────────

class CardParser(HTMLParser):
    """Extracts job cards from a LinkedIn guest API HTML fragment."""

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


# ── Network helpers ───────────────────────────────────────────────────────────

def _get(url: str) -> str:
    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 30 * attempt
                print(f"  429 rate-limited — waiting {wait}s (attempt {attempt}/{MAX_RETRIES})",
                      flush=True)
                time.sleep(wait)
            else:
                raise RuntimeError(f"HTTP {e.code} from LinkedIn guest API") from e
        except Exception as e:
            if attempt == MAX_RETRIES:
                raise RuntimeError(f"Request failed after {MAX_RETRIES} attempts: {e}") from e
            time.sleep(5 * attempt)
    raise RuntimeError("Exhausted retries")


def _fetch_page(keywords: str, geo_id: str, start: int) -> str:
    params = urllib.parse.urlencode({
        "keywords": keywords,
        "geoId":    geo_id,
        "f_LF":     "f_AL",   # Easy Apply only
        "sortBy":   "DD",     # most recent first
        "start":    start,
        "count":    PAGE_SIZE,
    })
    return _get(f"{ENDPOINT}?{params}")


# ── Core scrape ───────────────────────────────────────────────────────────────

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
                raise ValueError(
                    f"Unknown location {part!r} — use a numeric LinkedIn geoId "
                    f"or one of: {', '.join(GEO_IDS)}"
                )
            result.append(geo)
    return result


def fetch_jobs() -> list[dict]:
    geo_ids = resolve_geo_ids(SEARCH_LOCATION)
    all_jobs: dict[str, dict] = {}

    for geo_id in geo_ids:
        start = 0
        while True:
            html = _fetch_page(SEARCH_KEYWORDS, geo_id, start)
            parser = CardParser()
            parser.feed(html)
            new_this_page = [j for j in parser.jobs if j["job_id"] not in all_jobs]

            for j in new_this_page:
                all_jobs[j["job_id"]] = j

            print(f"  geoId={geo_id} start={start}: +{len(new_this_page)} "
                  f"(running total: {len(all_jobs)})", flush=True)

            if len(parser.jobs) < PAGE_SIZE or (SEARCH_MAX > 0 and start + PAGE_SIZE >= SEARCH_MAX):
                break

            start += PAGE_SIZE
            time.sleep(PAUSE_BETWEEN_PAGES)

    return list(all_jobs.values())


# ── CSV / log helpers ─────────────────────────────────────────────────────────

def append_log(path: str, row: dict):
    p = Path(path)
    write_header = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if write_header:
            w.writeheader()
        w.writerow(row)


def load_existing(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {row["job_id"]: row for row in csv.DictReader(f)}


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    existing = load_existing(JOBS_CSV)
    print(f"Existing jobs in CSV: {len(existing)}", flush=True)

    jobs = fetch_jobs()
    print(f"Jobs returned by API: {len(jobs)}", flush=True)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_count = 0
    for job in jobs:
        job_id = str(job.get("job_id", "")).strip()
        if not job_id or job_id in existing:
            continue
        existing[job_id] = {
            "job_id":     job_id,
            "title":      job.get("title", ""),
            "company":    job.get("company", ""),
            "location":   job.get("location", ""),
            "url":        job.get("url", ""),
            "status":     "pending",
            "scraped_at": now,
            "applied_at": "",
            "notes":      "",
        }
        new_count += 1

    print(f"New jobs added: {new_count}", flush=True)

    if RUN_LOG:
        append_log(RUN_LOG, {
            "run_at": now, "job": "PY-JOB/LINKEDIN", "type": "scrape",
            "found": len(jobs), "new": new_count,
            "applied": "", "flagged": "", "confirmed": "", "requeued": "",
        })

    if new_count == 0:
        print("No new jobs — CSV unchanged.")
        return

    JOBS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with JOBS_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(existing.values())

    print(f"CSV written: {JOBS_CSV} ({len(existing)} total rows)")


if __name__ == "__main__":
    sys.exit(main())
