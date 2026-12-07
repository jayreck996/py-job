#!/usr/bin/env python3
"""
Called by .github/workflows/apply-jobs.yml (daily cron, runs after scrape).

Reads pending jobs from the XLS jobs CSV, calls the Mac mini POST /apply
endpoint for each one (up to the per-run cap), and updates the CSV rows
with the returned status, including archived jobs and the configured note-based outcomes.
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
SHARED_SECRET  = os.environ.get("SHARED_SECRET", "")
CF_ACCESS_CLIENT_ID     = os.environ.get("CF_ACCESS_CLIENT_ID", "")
CF_ACCESS_CLIENT_SECRET = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
JOBS_CSV       = Path(os.environ["JOBS_CSV"])
_resume_env    = os.environ.get("RESUME_PDF", "")
RESUME_PDF     = Path(_resume_env) if _resume_env else None
APPLY_CAP      = int(os.environ.get("APPLY_CAP", "10"))
PHONE          = os.environ.get("PHONE", "")
RUN_LOG        = os.environ.get("RUN_LOG", "")
RUN_MODE       = os.environ.get("RUN_MODE", "pending")
STATUS_REPORT_URL = os.environ.get("STATUS_REPORT_URL", "")
STATUS_REPORT_TOKEN = os.environ.get("STATUS_REPORT_TOKEN", "")
PULL_WORKFLOW = os.environ.get("PULL_WORKFLOW", RUN_MODE)
MAX_PAGES      = int(os.environ.get("MAX_PAGES", "6"))
REQUEST_TIMEOUT = 300
APPLIED_NOTE_FRAGMENT = "easy apply button not found"
ARCHIVED_NOTE_FRAGMENT = "job no longer accepting applications"
XLS_PAT        = os.environ.get("XLS_PAT", "")
XLS_REPO       = os.environ.get("XLS_REPO", "")
XLS_CHECKOUT   = os.environ.get("XLS_CHECKOUT", "XLS")
PROFILE_JSON   = Path(os.environ.get("PROFILE_JSON", ""))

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


def _report_application_status(job_id: str, state: str, run_id: str, started_at: float):
    """Send sanitized progress to the dashboard Worker; reporting never blocks an application."""
    if not STATUS_REPORT_URL or not STATUS_REPORT_TOKEN:
        return
    payload = json.dumps({
        "job_id": job_id,
        "run_id": run_id,
        "state": state,
        "started_at": int(started_at * 1000),
        "updated_at": int(time.time() * 1000),
    }).encode()
    request = urllib.request.Request(STATUS_REPORT_URL, data=payload, method="POST", headers={
        "Authorization": f"Bearer {STATUS_REPORT_TOKEN}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status != 200:
                print(f"  [status] dashboard report returned HTTP {response.status}", flush=True)
    except Exception as error:
        print(f"  [status] dashboard report unavailable ({type(error).__name__})", flush=True)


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


def load_profile() -> dict:
    """Load the shared JSON profile checked out from jayreck996/JSON."""
    if not PROFILE_JSON.is_file():
        raise FileNotFoundError(f"Profile JSON not found: {PROFILE_JSON}")
    with PROFILE_JSON.open(encoding="utf-8") as f:
        profile = json.load(f)
    if not isinstance(profile, dict):
        raise ValueError("Profile JSON must contain an object")
    return profile


_GH_RETRY_DELAYS = [10, 30, 60, 120, 180]  # seconds; no retry on auth/404


def fetch_latest_jobs() -> list | None:
    """Fetch the live CSV directly from GitHub using XLS_PAT.

    Retries on transient errors (429, 5xx, network). Fails hard on auth/not-found.
    Returns validated rows, or None on unrecoverable failure.
    """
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
            # 429 / 5xx — transient, retry
            delay = _GH_RETRY_DELAYS[min(attempt - 1, len(_GH_RETRY_DELAYS) - 1)]
            print(f"[attempt {attempt}/{max_attempts}] HTTP {e.code} — retrying in {delay}s", flush=True)
            time.sleep(delay)
            continue
        except Exception as e:
            delay = _GH_RETRY_DELAYS[min(attempt - 1, len(_GH_RETRY_DELAYS) - 1)]
            print(f"[attempt {attempt}/{max_attempts}] Network error: {e} — retrying in {delay}s", flush=True)
            time.sleep(delay)
            continue

        # Validate API response shape
        try:
            data = json.loads(raw)
        except Exception as e:
            print(f"ERROR: GitHub API returned non-JSON: {e}", flush=True)
            return None
        if not isinstance(data, dict) or "content" not in data:
            print(f"ERROR: Unexpected GitHub API response shape: {list(data.keys()) if isinstance(data, dict) else type(data)}", flush=True)
            return None

        # Decode and validate CSV
        try:
            content = base64.b64decode(data["content"]).decode("utf-8")
        except Exception as e:
            print(f"ERROR: Could not base64-decode CSV content: {e}", flush=True)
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


def _classify_apply_result(result: dict) -> dict:
    if not isinstance(result, dict):
        return {"status": "needs-review", "notes": "unexpected result from apply task"}
    note = str(result.get("notes", "")).strip().casefold()
    if ARCHIVED_NOTE_FRAGMENT in note:
        result["status"] = "archived"
    elif APPLIED_NOTE_FRAGMENT in note:
        result["status"] = "applied"
    elif result.get("status") == "failed":
        result["status"] = "needs-review"
    return result


def _apply_reason_code(status: str, notes: str) -> str:
    """Map result notes to safe, compact polling-log reasons without copying page text."""
    if status == "applied":
        return "applied"
    if status == "archived":
        return "archived"
    note = str(notes or "").casefold()
    if "missing or invalid fields" in note:
        return "field_validation"
    if "stuck on form page" in note:
        return "stuck_page_validation"
    if "submit clicked without explicit submission confirmation" in note:
        return "submit_unconfirmed"
    if "no next/submit button found" in note:
        return "navigation_button_missing"
    if "form not completed after" in note:
        return "page_limit_reached"
    if "modal closed without success confirmation" in note:
        return "modal_closed_unconfirmed"
    if "timed out" in note or "timeout" in note:
        return "task_timeout"
    return "needs_review_unspecified" if status == "needs-review" else "apply_failed"


def apply_one(job: dict, resume_b64: str, profile: dict) -> dict:
    payload = json.dumps({
        "async": True,
        "request_key": os.environ.get("GITHUB_RUN_ID", "manual") + ":" + job["job_id"],
        "job_id":     job["job_id"],
        "url":        job["url"],
        "phone":      PHONE,
        "resume_b64": resume_b64,
        "max_pages":  MAX_PAGES,
        "profile":    profile,
    }).encode()
    headers = _auth_headers()
    headers["Content-Type"] = "application/json"

    for attempt in range(1, 3):
        req = urllib.request.Request(APPLY_URL, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                result = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            if e.code in (502, 503) and attempt < 2:
                print(f"  [retry] apply endpoint HTTP {e.code} — retrying in 10s", flush=True)
                time.sleep(10)
                continue
            return {"status": "needs-review", "notes": f"HTTP {e.code}: {body}"}
        except Exception as e:
            if attempt < 2:
                print(f"  [retry] apply endpoint error: {e} — retrying in 10s", flush=True)
                time.sleep(10)
                continue
            return {"status": "needs-review", "notes": str(e)[:300]}

        if not isinstance(result, dict):
            return {"status": "needs-review", "notes": "unexpected response from apply endpoint"}
        if result.get("task_id"):
            task_id = result["task_id"]
            run_id = os.environ.get("GITHUB_RUN_ID", "0")
            started_at = time.time()
            last_report = 0.0
            last_pull_log = 0.0
            reported_state = ""
            for poll in range(180):
                state = str(result.get("state", "queued"))
                if state == "completed":
                    result = _classify_apply_result(result.get("result", {}))
                    append_pull_record("task-complete", workflow=PULL_WORKFLOW, job_id=job["job_id"], task_id=task_id,
                                       job_title=job.get("title", ""), company=job.get("company", ""),
                                       state=str(result.get("status", "completed")),
                                       reason_code=_apply_reason_code(str(result.get("status", "needs-review")), result.get("notes", "")),
                                       elapsed_seconds=max(0, int(time.time() - started_at)))
                    _report_application_status(job["job_id"], str(result.get("status", "needs-review")), run_id, started_at)
                    break
                now_monotonic = time.monotonic()
                if state != reported_state or now_monotonic - last_pull_log >= 10:
                    append_pull_record("task-poll", workflow=PULL_WORKFLOW, job_id=job["job_id"], task_id=task_id,
                                       job_title=job.get("title", ""), company=job.get("company", ""),
                                       state=state, elapsed_seconds=max(0, int(time.time() - started_at)))
                    last_pull_log = now_monotonic
                if state != reported_state or now_monotonic - last_report >= 30:
                    _report_application_status(job["job_id"], state, run_id, started_at)
                    reported_state, last_report = state, now_monotonic
                time.sleep(10)
                request = urllib.request.Request(APPLY_URL,
                    data=json.dumps({"task_id": task_id}).encode(),
                    headers=headers, method="POST")
                try:
                    with urllib.request.urlopen(request, timeout=30) as response:
                        result = json.load(response)
                except (OSError, ValueError):
                    if time.monotonic() - last_pull_log >= 10:
                        append_pull_record("task-poll", workflow=PULL_WORKFLOW, job_id=job["job_id"], task_id=task_id,
                                           job_title=job.get("title", ""), company=job.get("company", ""),
                                           state="poll-error", elapsed_seconds=max(0, int(time.time() - started_at)))
                        last_pull_log = time.monotonic()
                    continue
            else:
                return {"status": "needs-review", "notes": f"Task {task_id} still pending; check before retrying"}
        return _classify_apply_result(result)
    return {"status": "needs-review", "notes": "apply endpoint unreachable after retry"}


def main():
    rows = fetch_latest_jobs()
    if rows is None:
        print("ERROR: Could not fetch live CSV from GitHub — aborting.", flush=True)
        sys.exit(1)
    if not rows:
        print("No jobs in CSV.", flush=True)
        return
    print(f"Loaded live CSV from GitHub ({len(rows)} rows)", flush=True)

    target_status = "needs-review" if RUN_MODE == "needs-review" else "pending"
    pending = [r for r in rows if r.get("status") == target_status]
    print(f"Mode: {RUN_MODE} | {target_status} jobs: {len(pending)}, applying up to {APPLY_CAP}", flush=True)

    requested = os.environ.get("REVIEW_JOB_IDS", "").strip()
    if requested and RUN_MODE == "needs-review":
        ids = {part.strip() for part in requested.split(",")}
        if not all(job_id.isdecimal() for job_id in ids):
            raise ValueError("Review job IDs must be comma-separated numbers")
        pending = [row for row in pending if row["job_id"] in ids]
    to_apply = pending if APPLY_CAP <= 0 else pending[:APPLY_CAP]
    rows_by_id = {r["job_id"]: r for r in rows}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    applied = archived = flagged = 0
    resume_b64 = load_resume_b64()
    try:
        profile = load_profile()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: could not load profile JSON: {error}", flush=True)
        return 1

    for job in to_apply:
        # Re-check CSV state before dispatching — another run may have updated it
        current_status = rows_by_id.get(job["job_id"], {}).get("status", "")
        if current_status != target_status:
            print(f"  Skip {job['job_id']} — status is now '{current_status}'", flush=True)
            continue

        label = f"{job['title']} @ {job['company']} ({job['job_id']})"
        print(f"Applying: {label}", flush=True)

        job_started = time.time()
        append_pull_record("job-start", workflow=PULL_WORKFLOW, job_id=job["job_id"],
                           job_title=job.get("title", ""), company=job.get("company", ""), state="queued")
        result = apply_one(job, resume_b64, profile)
        status = result.get("status", "needs-review")
        notes  = result.get("notes", "")
        diagnostics = result.get("diagnostics")
        if status == "needs-review" and PULL_WORKFLOW == "review" and isinstance(diagnostics, list):
            max_page = max((d.get("page", 0) for d in diagnostics), default=0)
            if 1 <= max_page <= 3:
                status = "pending"
        if isinstance(diagnostics, list):
            append_pull_record("answer-debug", workflow=PULL_WORKFLOW, job_id=job["job_id"],
                               job_title=job.get("title", ""), company=job.get("company", ""),
                               state=status, diagnostic_status="captured" if diagnostics else "no-fields",
                               notes=notes[:500], diagnostics=diagnostics)
        append_pull_record("job-result", workflow=PULL_WORKFLOW, job_id=job["job_id"], state=status,
                           job_title=job.get("title", ""), company=job.get("company", ""),
                           reason_code=_apply_reason_code(status, notes),
                           elapsed_seconds=max(0, int(time.time() - job_started)))

        rows_by_id[job["job_id"]]["status"] = status
        rows_by_id[job["job_id"]]["notes"]  = notes[:500]
        if status == "applied":
            rows_by_id[job["job_id"]]["applied_at"] = now
            applied += 1
            print(f"  → applied", flush=True)
        elif status == "archived":
            rows_by_id[job["job_id"]]["applied_at"] = ""
            archived += 1
            print(f"  → archived: {notes[:100]}", flush=True)
        else:
            rows_by_id[job["job_id"]]["applied_at"] = ""
            flagged += 1
            print(f"  → {status}: {notes[:100]}", flush=True)

        save_jobs(JOBS_CSV, list(rows_by_id.values()))

    print(f"\nResults: {applied} applied, {archived} archived, {flagged} needs-review")
    save_jobs(JOBS_CSV, list(rows_by_id.values()))
    print(f"CSV updated: {JOBS_CSV}")
    if RUN_LOG:
        all_rows = list(rows_by_id.values())
        nr_count  = sum(1 for r in all_rows if r.get("status") == "needs-review")
        app_count = sum(1 for r in all_rows if r.get("status") == "applied")
        if RUN_MODE == "needs-review":
            pending_count = 0
        else:
            pending_count = sum(1 for r in all_rows if r.get("status") == "pending")
        append_log(RUN_LOG, {
            "run":     now,
            "type":    RUN_MODE,
            "pending": pending_count,
            "flagged": nr_count,
            "applied": app_count,
        })


if __name__ == "__main__":
    sys.exit(main())
