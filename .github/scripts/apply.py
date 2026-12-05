#!/usr/bin/env python3
"""
Called by apply-jobs.yml when run_mode=applied.

Re-visits each job marked 'applied' and asks the Mac mini to confirm the
application is registered on LinkedIn. False positives (Easy Apply button
still active) are downgraded to needs-review.
"""

import base64
import csv
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from pull_log import append as append_pull_record

APPLY_URL      = os.environ["APPLY_URL"]
# /apply → /check  (same base, different endpoint)
CHECK_URL      = APPLY_URL[: APPLY_URL.rfind("/")] + "/check"
SHARED_SECRET  = os.environ.get("SHARED_SECRET", "")
CF_ACCESS_CLIENT_ID     = os.environ.get("CF_ACCESS_CLIENT_ID", "")
CF_ACCESS_CLIENT_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
JOBS_CSV       = Path(os.environ["JOBS_CSV"])
CHECK_CAP      = int(os.environ.get("APPLY_CAP", "0"))
RUN_LOG        = os.environ.get("RUN_LOG", "")
PULL_WORKFLOW   = os.environ.get("PULL_WORKFLOW", "applied")
REQUEST_TIMEOUT = 90
XLS_PAT        = os.environ.get("XLS_PAT", "")
XLS_REPO       = os.environ.get("XLS_REPO", "")
XLS_CHECKOUT   = os.environ.get("XLS_CHECKOUT", "XLS")

LOG_FIELDS = ["run", "type", "pending", "flagged", "applied", "found"]


def _remap_old_row(r: dict, existing_fields: list) -> dict:
    if "run" in existing_fields:
        return {f: r.get(f, "") for f in LOG_FIELDS}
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

FIELDNAMES = [
    "job_id", "title", "company", "location", "url",
    "status", "scraped_at", "applied_at", "notes",
]

_GH_RETRY_DELAYS = [10, 30, 60, 120, 180]


def fetch_latest_jobs() -> list | None:
    if not XLS_PAT or not XLS_REPO:
        print("ERROR: XLS_PAT / XLS_REPO not set.", flush=True)
        return None
    rel = str(JOBS_CSV)
    prefix = XLS_CHECKOUT + "/"
    if rel.startswith(prefix):
        rel = rel[len(prefix):]
    url = f"https://api.github.com/repos/{XLS_REPO}/contents/{rel}"
    headers = {
        "Authorization":        f"Bearer {XLS_PAT}",
        "Accept":               "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent":           "py-job-actions/1.0",
    }
    max_attempts = len(_GH_RETRY_DELAYS) + 1
    for attempt in range(1, max_attempts + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                print(f"ERROR: GitHub auth failed ({e.code}) — check XLS_PAT.", flush=True)
                return None
            if e.code == 404:
                print(f"ERROR: CSV path not found in GitHub: {url}", flush=True)
                return None
            delay = _GH_RETRY_DELAYS[min(attempt - 1, len(_GH_RETRY_DELAYS) - 1)]
            print(f"[attempt {attempt}/{max_attempts}] HTTP {e.code} — retrying in {delay}s", flush=True)
            time.sleep(delay)
            continue
        except Exception as e:
            delay = _GH_RETRY_DELAYS[min(attempt - 1, len(_GH_RETRY_DELAYS) - 1)]
            print(f"[attempt {attempt}/{max_attempts}] Network error: {e} — retrying in {delay}s", flush=True)
            time.sleep(delay)
            continue
        try:
            data = json.loads(raw)
        except Exception as e:
            print(f"ERROR: GitHub API returned non-JSON: {e}", flush=True)
            return None
        if not isinstance(data, dict) or "content" not in data:
            print(f"ERROR: Unexpected GitHub API response shape.", flush=True)
            return None
        try:
            content = base64.b64decode(data["content"]).decode("utf-8")
        except Exception as e:
            print(f"ERROR: Could not decode CSV content: {e}", flush=True)
            return None
        try:
            rows = list(csv.DictReader(io.StringIO(content)))
        except Exception as e:
            print(f"ERROR: Could not parse CSV: {e}", flush=True)
            return None
        if rows and not {"job_id", "status"}.issubset(rows[0].keys()):
            print(f"ERROR: CSV missing expected columns. Found: {list(rows[0].keys())}", flush=True)
            return None
        print(f"Live CSV fetched from GitHub: {len(rows)} rows", flush=True)
        return rows
    print(f"ERROR: GitHub CSV fetch failed after {max_attempts} attempts — aborting.", flush=True)
    return None


def save_jobs(rows_by_id: dict):
    with JOBS_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows_by_id.values())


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

    for attempt in range(1, 3):
        req = urllib.request.Request(CHECK_URL, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                result = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:200]
            if e.code in (502, 503) and attempt < 2:
                print(f"  [retry] check endpoint HTTP {e.code} — retrying in 10s", flush=True)
                time.sleep(10)
                continue
            return {"status": "pending", "notes": f"check HTTP {e.code}: {body}"}
        except Exception as e:
            if attempt < 2:
                print(f"  [retry] check endpoint error: {e} — retrying in 10s", flush=True)
                time.sleep(10)
                continue
            return {"status": "pending", "notes": f"check request failed: {str(e)[:200]}"}

        if not isinstance(result, dict):
            return {"status": "pending", "notes": "unexpected check response"}
        return result
    return {"status": "pending", "notes": "check endpoint unreachable after retry"}


def main():
    rows = fetch_latest_jobs()
    if rows is None:
        print("ERROR: Could not fetch live CSV from GitHub — aborting.", flush=True)
        sys.exit(1)
    if not rows:
        print("No jobs in CSV.", flush=True)
        return
    print(f"Loaded live CSV from GitHub ({len(rows)} rows)", flush=True)

    applied = [r for r in rows if r.get("status") == "applied"]
    to_check = applied if CHECK_CAP <= 0 else applied[:CHECK_CAP]
    print(f"Mode: check | applied jobs: {len(applied)}, checking up to {CHECK_CAP or 'all'}", flush=True)

    rows_by_id = {r["job_id"]: r for r in rows}
    confirmed = flagged = 0

    for job in to_check:
        # Re-check live status before dispatching to Mac mini
        if rows_by_id.get(job["job_id"], {}).get("status") != "applied":
            print(f"  Skip {job['job_id']} — status no longer applied", flush=True)
            continue

        label = f"{job['title']} @ {job['company']} ({job['job_id']})"
        print(f"Checking: {label}", flush=True)

        check_started = time.time()
        append_pull_record("check-start", workflow=PULL_WORKFLOW, job_id=job["job_id"],
                           job_title=job.get("title", ""), company=job.get("company", ""), state="running")
        result = check_one(job)
        status = result.get("status", "needs-review")
        notes  = result.get("notes", "")
        if status not in ("applied", "pending", "needs-review"):
            status, notes = "needs-review", "invalid check response — submission unconfirmed"

        if status in ("pending", "needs-review"):
            rows_by_id[job["job_id"]]["status"] = status
            rows_by_id[job["job_id"]]["notes"]  = notes[:500]
            rows_by_id[job["job_id"]]["applied_at"] = ""
            flagged += 1
            print(f"  → {status}: {notes[:100]}", flush=True)
        else:
            confirmed += 1
            print(f"  → confirmed applied", flush=True)

        append_pull_record("check-result", workflow=PULL_WORKFLOW, job_id=job["job_id"], state=status,
                           job_title=job.get("title", ""), company=job.get("company", ""),
                           elapsed_seconds=max(0, int(time.time() - check_started)))

        save_jobs(rows_by_id)

    print(f"\nResults: {confirmed} confirmed applied, {flagged} re-queued")
    save_jobs(rows_by_id)
    print(f"CSV updated: {JOBS_CSV}")
    if RUN_LOG:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        all_rows = list(rows_by_id.values())
        append_log(RUN_LOG, {
            "run":     now,
            "type":    "applied",
            "pending": 0,
            "flagged": 0,
            "applied": sum(1 for r in all_rows if r.get("status") == "applied"),
        })


if __name__ == "__main__":
    sys.exit(main())
