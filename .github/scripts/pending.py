#!/usr/bin/env python3
"""
Called by .github/workflows/apply-jobs.yml (daily cron, runs after scrape).

Reads pending jobs from the XLS jobs CSV, calls the Mac mini POST /apply
endpoint for each one (up to the per-run cap), and updates the CSV rows
with the returned status: applied | failed | needs-review.
"""

import base64
import csv
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

APPLY_URL      = os.environ["APPLY_URL"]
SHARED_SECRET  = os.environ.get("SHARED_SECRET", "")
CF_ACCESS_CLIENT_ID     = os.environ.get("CF_ACCESS_CLIENT_ID", "")
CF_ACCESS_CLIENT_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
JOBS_CSV       = Path(os.environ["JOBS_CSV"])
_resume_env    = os.environ.get("RESUME_PDF", "")
RESUME_PDF     = Path(_resume_env) if _resume_env else None
APPLY_CAP      = int(os.environ.get("APPLY_CAP", "10"))
PHONE          = os.environ.get("PHONE", "")
RUN_LOG        = os.environ.get("RUN_LOG", "")
RUN_MODE       = "pending"
REQUEST_TIMEOUT = 300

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


def load_jobs(path: Path) -> list:
    if not path.exists():
        print(f"No CSV found at {path} — nothing to apply to.")
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_jobs(path: Path, rows: list):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)


def load_resume_b64() -> str:
    if RESUME_PDF and RESUME_PDF.is_file():
        return base64.b64encode(RESUME_PDF.read_bytes()).decode()
    return ""


def apply_one(job: dict, resume_b64: str) -> dict:
    payload = json.dumps({
        "job_id":     job["job_id"],
        "url":        job["url"],
        "phone":      PHONE,
        "resume_b64": resume_b64,
    }).encode()
    headers = _auth_headers()
    headers["Content-Type"] = "application/json"

    req = urllib.request.Request(APPLY_URL, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            result = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        return {"status": "needs-review", "notes": f"HTTP {e.code}: {body}"}
    except Exception as e:
        return {"status": "needs-review", "notes": str(e)[:300]}

    if not isinstance(result, dict):
        return {"status": "needs-review", "notes": "unexpected response from apply endpoint"}
    # coerce any "failed" the Mac mini returns into needs-review so CSV stays clean
    if result.get("status") == "failed":
        result["status"] = "needs-review"
    return result


def main():
    rows = load_jobs(JOBS_CSV)
    if not rows:
        return

    target_status = "needs-review" if RUN_MODE == "needs-review" else "pending"
    pending = [r for r in rows if r.get("status") == target_status]
    print(f"Mode: {RUN_MODE} | {target_status} jobs: {len(pending)}, applying up to {APPLY_CAP}", flush=True)

    to_apply = pending if APPLY_CAP <= 0 else pending[:APPLY_CAP]
    rows_by_id = {r["job_id"]: r for r in rows}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    applied = flagged = 0
    resume_b64 = load_resume_b64()

    for job in to_apply:
        label = f"{job['title']} @ {job['company']} ({job['job_id']})"
        print(f"Applying: {label}", flush=True)

        result = apply_one(job, resume_b64)
        status = result.get("status", "needs-review")
        notes  = result.get("notes", "")

        rows_by_id[job["job_id"]]["status"] = status
        rows_by_id[job["job_id"]]["notes"]  = notes[:500]
        if status == "applied":
            rows_by_id[job["job_id"]]["applied_at"] = now
            applied += 1
            print(f"  → applied", flush=True)
        else:
            flagged += 1
            print(f"  → needs-review: {notes[:100]}", flush=True)

    print(f"\nResults: {applied} applied, {flagged} needs-review")
    save_jobs(JOBS_CSV, list(rows_by_id.values()))
    print(f"CSV updated: {JOBS_CSV}")
    if RUN_LOG:
        append_log(RUN_LOG, {"run_at": now, "job": "PY-JOB/LINKEDIN", "type": "pending",
                             "applied": applied, "flagged": flagged,
                             "confirmed": "", "requeued": "", "found": "", "new": ""})


if __name__ == "__main__":
    sys.exit(main())
