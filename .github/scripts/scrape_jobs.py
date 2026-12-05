#!/usr/bin/env python3
"""
Called by .github/workflows/ (daily cron or dispatch).

Calls the Mac mini GET /scrape endpoint, receives a JSON array of Easy Apply
job listings, and appends new ones (deduped by job_id) to the XLS jobs CSV
with status=pending. Already-seen jobs are left untouched regardless of their
current status.
"""

import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from pull_log import append as append_pull_record

SCRAPE_URL              = os.environ["SCRAPE_URL"]
SHARED_SECRET           = os.environ.get("SHARED_SECRET", "")
CF_ACCESS_CLIENT_ID     = os.environ.get("CF_ACCESS_CLIENT_ID", "")
CF_ACCESS_CLIENT_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
JOBS_CSV                = Path(os.environ["JOBS_CSV"])
SEARCH_KEYWORDS         = os.environ.get("SEARCH_KEYWORDS", "service desk")
SEARCH_LOCATION         = os.environ.get("SEARCH_LOCATION", "")
SEARCH_MAX              = int(os.environ.get("SEARCH_MAX", "50"))
RUN_LOG                 = os.environ.get("RUN_LOG", "")
PULL_WORKFLOW           = os.environ.get("PULL_WORKFLOW", "scrape")
REQUEST_TIMEOUT         = 180

LOG_FIELDS = ["run", "type", "pending", "flagged", "applied", "found"]
FIELDNAMES = [
    "job_id", "title", "company", "location", "url",
    "status", "scraped_at", "applied_at", "notes",
]


def _remap_old_row(r: dict, existing_fields: list) -> dict:
    # Modern schema (has "run") — just carry values over, filling new fields with ""
    if "run" in existing_fields:
        return {f: r.get(f, "") for f in LOG_FIELDS}
    # Very old schema (run_at, job, new, confirmed, requeued…) — remap column names
    typ = "applied" if r.get("type") == "check" else r.get("type", "")
    run = r.get("run_at", "")
    if typ == "scrape":
        pending, flagged, applied = r.get("new", ""), r.get("flagged", ""), ""
    elif typ == "pending":
        pending, flagged, applied = r.get("applied", ""), r.get("flagged", ""), ""
    elif typ == "applied":
        pending, flagged, applied = r.get("requeued", ""), r.get("flagged", ""), r.get("confirmed", "")
    else:
        pending = flagged = applied = ""
    return {"run": run, "type": typ, "pending": pending, "flagged": flagged, "applied": applied, "found": r.get("found", "")}


def append_log(path: str, row: dict):
    p = Path(path)
    write_header = True
    old_rows: list = []
    if p.exists():
        with p.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            existing = list(reader.fieldnames or [])
            old_rows = list(reader)
        if existing == LOG_FIELDS:
            write_header = False
        else:
            old_rows = [_remap_old_row(r, existing) for r in old_rows]
            p.unlink()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if write_header:
            w.writeheader()
            for old_row in old_rows:
                w.writerow(old_row)
        w.writerow(row)


def load_existing(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {row["job_id"]: row for row in csv.DictReader(f)}


def _auth_headers() -> dict:
    headers = {"User-Agent": "py-job-actions/1.0"}
    if SHARED_SECRET:
        headers["X-Listener-Secret"] = SHARED_SECRET
    if CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET:
        headers["CF-Access-Client-Id"]     = CF_ACCESS_CLIENT_ID
        headers["CF-Access-Client-Secret"] = CF_ACCESS_CLIENT_SECRET
    return headers


_SCRAPE_RETRY_DELAYS = [15, 30, 60]  # seconds; retry on 502/503/429/network errors


def fetch_jobs() -> list:
    qs = urllib.parse.urlencode({
        "keywords": SEARCH_KEYWORDS,
        "location": SEARCH_LOCATION,
        "max":      SEARCH_MAX,
    })
    url = f"{SCRAPE_URL}?{qs}"
    max_attempts = len(_SCRAPE_RETRY_DELAYS) + 1
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(url, headers=_auth_headers())
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:500]
            if e.code in (429, 502, 503) and attempt < max_attempts:
                delay = _SCRAPE_RETRY_DELAYS[attempt - 1]
                print(f"[attempt {attempt}/{max_attempts}] HTTP {e.code} — retrying in {delay}s", flush=True)
                time.sleep(delay)
                continue
            raise RuntimeError(f"Scrape endpoint returned HTTP {e.code}: {body}") from e
        except Exception as e:
            if attempt < max_attempts:
                delay = _SCRAPE_RETRY_DELAYS[attempt - 1]
                print(f"[attempt {attempt}/{max_attempts}] Network error: {e} — retrying in {delay}s", flush=True)
                time.sleep(delay)
                continue
            raise

        if isinstance(data, dict) and "error" in data:
            raise RuntimeError(f"Scraper returned error: {data['error']}")
        if not isinstance(data, list):
            raise RuntimeError(f"Expected JSON array from scraper, got: {type(data).__name__}")
        return data
    raise RuntimeError("fetch_jobs: exhausted retries (should not reach here)")


def main():
    existing = load_existing(JOBS_CSV)
    print(f"Existing jobs in CSV: {len(existing)}", flush=True)

    scrape_started = time.time()
    append_pull_record("scrape-start", workflow=PULL_WORKFLOW, state="running")
    try:
        jobs = fetch_jobs()
    except Exception as error:
        append_pull_record("scrape-result", workflow=PULL_WORKFLOW, state="failed", error_type=type(error).__name__)
        raise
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
        append_pull_record("scrape-job", workflow=PULL_WORKFLOW, job_id=job_id,
                           job_title=job.get("title", ""), company=job.get("company", ""),
                           location=job.get("location", ""), state="queued")
        new_count += 1

    print(f"New jobs added: {new_count}", flush=True)
    append_pull_record("scrape-result", workflow=PULL_WORKFLOW, state="completed",
                       found=len(jobs), new_jobs=new_count,
                       elapsed_seconds=max(0, int(time.time() - scrape_started)))

    if RUN_LOG:
        append_log(RUN_LOG, {"run": now, "type": "scrape",
                             "pending": new_count, "flagged": "", "applied": "", "found": len(jobs)})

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
