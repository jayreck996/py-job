#!/usr/bin/env python3
"""
py-job listener — the Mac mini automation side for LinkedIn job search
and Easy Apply (mirrors the py-asis listener pattern).

Endpoints:
  GET  /scrape?keywords=service+desk&location=&max=50
       → runs scrape_linkedin_jobs.py (Playwright, persisted session)
         returns JSON array: [{job_id, title, company, location, url}]

  POST /apply   body: {"job_id": "...", "url": "...", "phone": "..."}
       → runs apply_linkedin_job.py (Playwright, Easy Apply form flow)
         returns JSON: {"status": "applied"|"needs-review", "notes": "..."}

  POST /check   body: {"job_id": "...", "url": "..."}
       → runs check_applied.py (Playwright, visits job page, checks Applied badge)
         returns JSON: {"status": "applied"|"needs-review", "notes": "..."}

Auth: X-Listener-Secret header + Cloudflare Access (same pattern as py-asis).
Requests are serialized — one browser session at a time.

Deploy next to scrape_linkedin_jobs.py, apply_linkedin_job.py, check_applied.py.
Requires .env with LISTENER_SHARED_SECRET (and optionally ANTHROPIC_API_KEY
for Claude-assisted screening question answers — see apply_linkedin_job.py).
See com.py-job.listener.plist.template for launchd setup.
"""

from application_tasks import ApplicationTasks

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
LOG_FILE = HERE / "listener.log"
_VENV_PY = HERE / ".venv" / "bin" / "python3"
PYTHON = str(_VENV_PY) if _VENV_PY.exists() else sys.executable
LISTEN_PORT = 8789          # 8787=py-redwolf, 8788=py-asis
SCRAPE_TIMEOUT_SECONDS = 120
APPLY_TIMEOUT_SECONDS  = 900    # Easy Apply multi-step form can take several minutes
MAX_BODY_BYTES = 10_000_000  # 10 MB — covers base64-encoded resume PDF (~500 KB → ~700 KB b64)

_run_lock = threading.Lock()
TASKS = ApplicationTasks(HERE / ".application-tasks")


def load_env(path: Path) -> dict:
    env = {}
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


ENV = load_env(ENV_FILE)
SHARED_SECRET = ENV.get("LISTENER_SHARED_SECRET")


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def run_scrape(keywords: str, location: str, max_results: int) -> tuple:
    try:
        proc = subprocess.run(
            [PYTHON, str(HERE / "scrape_linkedin_jobs.py"),
             "--keywords", keywords,
             "--location", location,
             "--max", str(max_results)],
            cwd=str(HERE),
            capture_output=True,
            text=True,
            timeout=SCRAPE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        log(f"scrape TIMEOUT after {SCRAPE_TIMEOUT_SECONDS}s")
        return 504, json.dumps({"error": "scrape_linkedin_jobs.py timed out"})

    if proc.returncode != 0:
        log(f"scrape exited {proc.returncode}: {proc.stderr[-500:]}")
        return 502, json.dumps({"error": "scrape_linkedin_jobs.py failed", "stderr": proc.stderr[-300:]})

    output = proc.stdout.strip()
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        log(f"scrape non-JSON stdout: {output[:300]!r}")
        return 502, json.dumps({"error": "scrape_linkedin_jobs.py did not return valid JSON"})

    if isinstance(parsed, dict) and "error" in parsed:
        log(f"scrape error: {parsed['error']}")
        return 502, output

    log(f"scrape OK — {len(parsed)} jobs")
    return 200, output


def run_apply(job_id: str, url: str, phone: str, resume_b64: str, max_pages: int = 6, profile: dict | None = None) -> tuple:
    env = dict(os.environ)
    for key in ("ANTHROPIC_API_KEY",):
        if ENV.get(key):
            env[key] = ENV[key]
    if profile is not None:
        env["PYJOB_PROFILE_JSON"] = json.dumps(profile, ensure_ascii=False)

    # Write resume to a temp file so apply_linkedin_job.py can upload it via Playwright
    tmp_resume = None
    resume_args = []
    if resume_b64:
        try:
            pdf_bytes = base64.b64decode(resume_b64)
            tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            tmp.write(pdf_bytes)
            tmp.close()
            tmp_resume = tmp.name
            resume_args = ["--resume", tmp_resume]
        except Exception as e:
            log(f"apply job_id={job_id} could not decode resume: {e}")

    try:
        proc = subprocess.run(
            [PYTHON, str(HERE / "apply_linkedin_job.py"),
             "--job-id",    job_id,
             "--url",       url,
             "--phone",     phone,
             "--max-pages", str(max_pages),
             *resume_args],
            cwd=str(HERE),
            env=env,
            capture_output=True,
            text=True,
            timeout=APPLY_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        log(f"apply job_id={job_id} TIMEOUT after {APPLY_TIMEOUT_SECONDS}s")
        return 200, json.dumps({"status": "needs-review", "notes": "apply timed out"})
    finally:
        if tmp_resume:
            try:
                os.unlink(tmp_resume)
            except OSError:
                pass

    if proc.returncode != 0:
        log(f"apply job_id={job_id} exited {proc.returncode}: {proc.stderr[-500:]}")
        return 200, json.dumps({"status": "needs-review", "notes": proc.stderr[-300:]})

    output = proc.stdout.strip()
    try:
        result = json.loads(output)
    except json.JSONDecodeError:
        return 200, json.dumps({"status": "needs-review", "notes": "non-JSON output from apply script"})

    if not isinstance(result, dict) or result.get('status') not in ('applied', 'needs-review', 'archived'):
        status_repr = result.get('status') if isinstance(result, dict) else type(result).__name__
        return 200, json.dumps({"status": "needs-review", "notes": f"unexpected apply result (status={status_repr})"})

    log(f"apply job_id={job_id} → {result.get('status')}")
    return 200, output


def run_check(job_id: str, url: str) -> tuple:
    try:
        proc = subprocess.run(
            [PYTHON, str(HERE / "check_applied.py"),
             "--job-id", job_id,
             "--url",    url],
            cwd=str(HERE),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        log(f"check job_id={job_id} TIMEOUT")
        return 200, json.dumps({"status": "needs-review", "notes": "check timed out — submission unconfirmed"})

    if proc.returncode != 0:
        log(f"check job_id={job_id} exited {proc.returncode}: {proc.stderr[-300:]}")
        return 200, json.dumps({"status": "needs-review", "notes": "check script error — submission unconfirmed"})

    output = proc.stdout.strip()
    try:
        result = json.loads(output)
    except json.JSONDecodeError:
        return 200, json.dumps({"status": "needs-review", "notes": "non-JSON output from check script"})

    log(f"check job_id={job_id} → {result.get('status')}")
    return 200, output


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, body: str):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def _check_secret(self) -> bool:
        if SHARED_SECRET and self.headers.get("X-Listener-Secret") != SHARED_SECRET:
            self._send_json(401, '{"error": "unauthorized"}')
            return False
        return True

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.removeprefix("/py-job/linkedin") != "/scrape":
            self.send_response(404)
            self.end_headers()
            return
        if not self._check_secret():
            return

        qs = parse_qs(parsed.query)
        keywords   = qs.get("keywords", ["service desk"])[0]
        location   = qs.get("location",  [""])[0]
        max_results = int(qs.get("max", ["50"])[0])

        log(f"scrape request keywords={keywords!r} location={location!r} max={max_results}")
        with _run_lock:
            status, body = run_scrape(keywords, location, max_results)
        self._send_json(status, body)

    def do_POST(self):
        path = urlparse(self.path).path.removeprefix("/py-job/linkedin")
        if path not in ("/apply", "/check"):
            self.send_response(404)
            self.end_headers()
            return
        if not self._check_secret():
            return

        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY_BYTES:
            self._send_json(400, '{"error": "body missing or too large"}')
            return
        try:
            body = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self._send_json(400, '{"error": "not valid JSON"}')
            return

        if path == "/apply" and body.get("task_id"):
            task = TASKS.get(str(body["task_id"]))
            self._send_json(200 if task else 404, json.dumps(task or {"error": "Unknown task"}))
            return

        if path == "/apply" and body.get("async"):
            if not body.get("job_id") or not body.get("url") or not body.get("request_key"):
                self._send_json(400, '{"error": "job_id, url and request_key required"}')
                return
            def execute():
                with _run_lock:
                    _, output = run_apply(
                        str(body["job_id"]), str(body["url"]), body.get("phone", ""),
                        body.get("resume_b64", ""), int(body.get("max_pages", 6)), body.get("profile"))
                return json.loads(output)
            task = TASKS.submit(str(body["job_id"]), str(body["request_key"]), execute)
            self._send_json(202, json.dumps(task))
            return

        job_id = body.get("job_id", "")
        url    = body.get("url",    "")
        if not job_id or not url:
            self._send_json(400, '{"error": "job_id and url are required"}')
            return

        if path == "/check":
            log(f"check request job_id={job_id}")
            with _run_lock:
                status, out = run_check(job_id, url)
        else:
            phone      = body.get("phone",      "")
            resume_b64 = body.get("resume_b64", "")
            max_pages  = int(body.get("max_pages", 6))
            log(f"apply request job_id={job_id} resume={'yes' if resume_b64 else 'no'} max_pages={max_pages}")
            with _run_lock:
                status, out = run_apply(job_id, url, phone, resume_b64, max_pages, body.get("profile"))

        self._send_json(status, out)

    def log_message(self, fmt, *args):
        pass


def main():
    if not SHARED_SECRET:
        log("WARNING: LISTENER_SHARED_SECRET not set in .env — relying on Cloudflare Access alone")
    server = ThreadingHTTPServer(("127.0.0.1", LISTEN_PORT), Handler)
    log(f"listening on 127.0.0.1:{LISTEN_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    sys.exit(main())
