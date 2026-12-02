#!/usr/bin/env python3
"""
Called by .github/workflows/scrape-jobs.yml (daily cron).

Calls the Mac mini GET /scrape endpoint, receives a JSON array of Easy Apply
job listings, and appends new ones (deduped by job_id) to the XLS jobs CSV
with status=pending. Already-seen jobs are left untouched regardless of their
current status.
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRAPE_URL       = os.environ["SCRAPE_URL"]
SHARED_SECRET    = os.environ.get("SHARED_SECRET", "")
CF_ACCESS_CLIENT_ID     = os.environ.get("CF_ACCESS_CLIENT_ID", "")
CF_ACCESS_CLIENT_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
JOBS_CSV         = Path(os.environ["JOBS_CSV"])
SEARCH_KEYWORDS  = os.environ.get("SEARCH_KEYWORDS", "service desk")
SEARCH_LOCATION  = os.environ.get("SEARCH_LOCATION", "")
SEARCH_MAX       = int(os.environ.get("SEARCH_MAX", "50"))
RUN_LOG          = os.environ.get("RUN_LOG", "")
REQUEST_TIMEOUT  = 120

LOG_FIELDS = ["run_at", "job", "type", "applied", "flagged", "confirmed", "requeued", "found", "new"]


def append_log(path: str, row: dict):
    p = Path(path)
    write_header = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if write_header:
            w.writeheader()
        w.writerow(row)

FIELDNAMES = [
    "job_id", "title", "company", "location", "url",
    "status", "scraped_at", "applied_at", "notes",
]


def load_existing(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {row["job_id"]: row for row in csv.DictReader(f)}


def _auth_headers() -> dict:
    """Headers for the Cloudflare-tunnelled listener.

    Default Python-urllib User-Agent trips Cloudflare error 1010, so send a
    neutral one. CF Access service-token headers are added only when the
    secrets are set (unset GitHub secrets expand to empty strings).
    """
    headers = {"User-Agent": "py-job-actions/1.0"}
    if SHARED_SECRET:
        headers["X-Listener-Secret"] = SHARED_SECRET
    if CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET:
        headers["CF-Access-Client-Id"] = CF_ACCESS_CLIENT_ID
        headers["CF-Access-Client-Secret"] = CF_ACCESS_CLIENT_SECRET
    return headers


def fetch_jobs() -> list:
    qs = urllib.parse.urlencode({
        "keywords": SEARCH_KEYWORDS,
        "location": SEARCH_LOCATION,
        "max":      SEARCH_MAX,
    })
    url = f"{SCRAPE_URL}?{qs}"
    headers = _auth_headers()
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Scrape endpoint returned HTTP {e.code}: {body}") from e

    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(f"Scraper returned error: {data['error']}")
    if not isinstance(data, list):
        raise RuntimeError(f"Expected JSON array from scraper, got: {type(data).__name__}")
    return data


def main():
    existing = load_existing(JOBS_CSV)
    print(f"Existing jobs in CSV: {len(existing)}", flush=True)

    jobs = fetch_jobs()
    print(f"Jobs returned by scraper: {len(jobs)}", flush=True)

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
        append_log(RUN_LOG, {"run_at": now, "job": "PY-JOB/LINKEDIN", "type": "scrape",
                             "found": len(jobs), "new": new_count,
                             "applied": "", "flagged": "", "confirmed": "", "requeued": ""})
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
