#!/usr/bin/env python3
"""
Called by apply-jobs.yml when run_mode=applied.

Re-visits each job marked 'applied' and asks the Mac mini to confirm the
application is registered on LinkedIn. False positives (Easy Apply button
still active) are downgraded to needs-review.
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

APPLY_URL      = os.environ["APPLY_URL"]
# /apply → /check  (same base, different endpoint)
CHECK_URL      = APPLY_URL[: APPLY_URL.rfind("/")] + "/check"
SHARED_SECRET  = os.environ.get("SHARED_SECRET", "")
CF_ACCESS_CLIENT_ID     = os.environ.get("CF_ACCESS_CLIENT_ID", "")
CF_ACCESS_CLIENT_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
JOBS_CSV       = Path(os.environ["JOBS_CSV"])
CHECK_CAP      = int(os.environ.get("APPLY_CAP", "0"))
RUN_LOG        = os.environ.get("RUN_LOG", "")
REQUEST_TIMEOUT = 90

LOG_FIELDS = ["run", "type", "pending", "flagged", "applied"]


def append_log(path: str, row: dict):
    p = Path(path)
    write_header = True
    if p.exists():
        with p.open(newline="", encoding="utf-8") as f:
            existing = [h.strip() for h in f.readline().strip().split(",")]
        if existing == LOG_FIELDS:
            write_header = False
        else:
            p.unlink()  # schema changed — start fresh
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if write_header:
            w.writeheader()
        w.writerow(row)

FIELDNAMES = [
    "job_id", "title", "company", "location", "url",
    "status", "scraped_at", "applied_at", "notes",
]


def _auth_headers() -> dict:
    headers = {"User-Agent": "py-job-actions/1.0"}
    if SHARED_SECRET:
        headers["X-Listener-Secret"] = SHARED_SECRET
    if CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET:
        headers["CF-Access-Client-Id"] = CF_ACCESS_CLIENT_ID
        headers["CF-Access-Client-Secret"] = CF_ACCESS_CLIENT_SECRET
    return headers


def check_one(job: dict) -> dict:
    payload = json.dumps({"job_id": job["job_id"], "url": job["url"]}).encode()
    headers = _auth_headers()
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(CHECK_URL, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            result = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:200]
        return {"status": "pending", "notes": f"check HTTP {e.code}: {body}"}
    except Exception as e:
        return {"status": "pending", "notes": f"check request failed: {str(e)[:200]}"}

    if not isinstance(result, dict):
        return {"status": "pending", "notes": "unexpected check response"}
    return result


def main():
    if not JOBS_CSV.exists():
        print("No CSV found — nothing to check.")
        return

    with JOBS_CSV.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    applied = [r for r in rows if r.get("status") == "applied"]
    to_check = applied if CHECK_CAP <= 0 else applied[:CHECK_CAP]
    print(f"Mode: applied | checking {len(to_check)} applied jobs", flush=True)

    rows_by_id = {r["job_id"]: r for r in rows}
    confirmed = flagged = 0

    for job in to_check:
        label = f"{job['title']} @ {job['company']} ({job['job_id']})"
        print(f"Checking: {label}", flush=True)

        result = check_one(job)
        status = result.get("status", "applied")
        notes  = result.get("notes", "")

        if status in ("pending", "needs-review"):
            rows_by_id[job["job_id"]]["status"] = status
            rows_by_id[job["job_id"]]["notes"]  = notes[:500]
            if status == "pending":
                rows_by_id[job["job_id"]]["applied_at"] = ""
            flagged += 1
            print(f"  → {status}: {notes[:100]}", flush=True)
        else:
            confirmed += 1
            print(f"  → confirmed applied", flush=True)

    print(f"\nResults: {confirmed} confirmed applied, {flagged} re-queued (pending/needs-review)")

    with JOBS_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows_by_id.values())
    print(f"CSV updated: {JOBS_CSV}")
    if RUN_LOG:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        append_log(RUN_LOG, {"run": now, "type": "check",
                             "pending": flagged, "flagged": "", "applied": confirmed})


if __name__ == "__main__":
    sys.exit(main())
