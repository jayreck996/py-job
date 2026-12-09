"""Serve py-job dashboard locally using the signed-in GitHub CLI — full worker replica."""
import base64
import csv
import io
import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent / ".github" / "scripts"))
from history_snapshot import record as record_snapshot

PORT = 8080
DOC = Path(__file__).resolve().parent / "docs" / "index.html"
OWNER = "jayreck996"
PY_JOB = f"repos/{OWNER}/py-job"
FEEDS = {
    "/api/jobs": f"repos/{OWNER}/XLS/contents/PY-JOB/LINKEDIN/jobs.csv",
    "/api/logs": f"repos/{OWNER}/CSV/contents/PY-JOB/LINKEDIN/CSV.csv",
}
JOBS_ENDPOINT = f"repos/{OWNER}/XLS/contents/PY-JOB/LINKEDIN/jobs.csv"
VALID_WORKFLOWS = {"scrape.yml", "pending.yml", "applied.yml", "review.yml"}


def _gh(path, method="GET", body=None):
    cmd = ["gh", "api", path, "-X", method]
    kwargs = {"stderr": subprocess.DEVNULL, "timeout": 30}
    if body is not None:
        cmd += ["--input", "-"]
        kwargs["input"] = json.dumps(body).encode()
    raw = subprocess.check_output(cmd, **kwargs)
    return json.loads(raw) if raw.strip() else {}


SNAPSHOT_QUEUE = Path(__file__).resolve().parent / ".snapshot-pending.json"


def _recover_snapshots():
    if not SNAPSHOT_QUEUE.exists():
        return
    tasks = json.loads(SNAPSHOT_QUEUE.read_text())
    for task in list(tasks):
        record_snapshot(_gh, JOBS_ENDPOINT, FEEDS["/api/logs"], **task)
        tasks.remove(task)
        SNAPSHOT_QUEUE.write_text(json.dumps(tasks))


def _save_snapshot(kind, event_id, deleted):
    tasks = json.loads(SNAPSHOT_QUEUE.read_text()) if SNAPSHOT_QUEUE.exists() else []
    tasks.append(dict(kind=kind, event_id=event_id, deleted=deleted))
    SNAPSHOT_QUEUE.write_text(json.dumps(tasks))
    try:
        _recover_snapshots()
        return False
    except Exception:
        return True


def _read_file(endpoint):
    if endpoint == FEEDS["/api/logs"]:
        _recover_snapshots()
    data = _gh(endpoint)
    content = data.get("content", "")
    if not content:
        raise ValueError("empty content")
    return base64.b64decode(content.replace("\n", "")).decode("utf-8"), data["sha"]


class Dashboard(BaseHTTPRequestHandler):

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        return self.headers.get("Host") in {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}

    def _read_body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n)) if n else {}

    def do_GET(self):
        if not self._host_ok():
            self.send_error(403)
            return
        parsed = urlsplit(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)

        if path in {"/", "/index.html"}:
            page = DOC.read_text(encoding="utf-8")
            page = page.replace('<script src="local-config.js" onerror=""></script>', "")
            # Seed sessionId so triggerWorkflow's `if (!sessionId) return` doesn't bail
            page = page.replace(
                "<body>",
                "<body><script>sessionStorage.setItem('py-job-session','local');</script>",
            )
            page = page.replace(
                "const API_URL = 'https://py-job.jayreck996.workers.dev';",
                "const API_URL = '';",
            )
            page = page.replace(
                "</body>",
                "<script>document.addEventListener('DOMContentLoaded',()=>openDashboard());</script></body>",
            )
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/api/session":
            self._json({"authenticated": True})

        elif path in FEEDS:
            try:
                text, sha = _read_file(FEEDS[path])
                self._json({"text": text, "sha": sha})
            except Exception:
                self._json({"error": "GitHub feed unavailable"}, 502)

        elif path == "/api/workflows":
            workflow = qs.get("workflow", [None])[0]
            if workflow not in VALID_WORKFLOWS:
                self._json({"error": "Unknown workflow."}, 400)
                return
            try:
                self._json(_gh(f"{PY_JOB}/actions/workflows/{workflow}/runs?per_page=5"))
            except Exception:
                self._json({"error": "GitHub unavailable"}, 502)

        elif path == "/api/workflow-run":
            run_id = qs.get("run_id", [None])[0] or ""
            if not run_id.isdigit():
                self._json({"error": "Invalid run ID."}, 400)
                return
            try:
                self._json(_gh(f"{PY_JOB}/actions/runs/{run_id}"))
            except Exception:
                self._json({"error": "GitHub unavailable"}, 502)

        else:
            self.send_error(404)

    def do_POST(self):
        if not self._host_ok():
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        try:
            body = self._read_body()
        except (json.JSONDecodeError, ValueError):
            self._json({"error": "Invalid JSON."}, 400)
            return

        if path == "/api/workflows/dispatch":
            workflow = body.get("workflow", "")
            if workflow not in VALID_WORKFLOWS:
                self._json({"error": "Unknown workflow."}, 400)
                return
            try:
                _gh(f"{PY_JOB}/actions/workflows/{workflow}/dispatches", "POST", {"ref": "main"})
                self._json({"ok": True})
            except Exception:
                self._json({"error": "Dispatch failed."}, 502)

        elif path in ("/api/jobs/delete", "/api/jobs/archive"):
            ids = body.get("job_ids", [])
            if not ids or not isinstance(ids, list) or len(ids) > 500:
                self._json({"error": "Invalid job_ids."}, 400)
                return
            to_delete = {str(i) for i in ids}
            try:
                for _ in range(5):
                    text, sha = _read_file(JOBS_ENDPOINT)
                    rows = list(csv.reader(io.StringIO(text)))
                    if not rows:
                        self._json({"error": "Empty CSV."}, 422)
                        return
                    try:
                        id_idx = rows[0].index("job_id")
                    except ValueError:
                        self._json({"error": "No job_id column."}, 422)
                        return
                    action = "archive" if path.endswith("archive") else "delete"
                    if action == "archive":
                        status_idx = rows[0].index("status")
                        kept = [list(r) for r in rows]
                        changed = 0
                        for row in kept[1:]:
                            if row[id_idx] in to_delete and row[status_idx] != "archived":
                                row[status_idx] = "archived"
                                changed += 1
                    else:
                        kept = [rows[0]] + [r for r in rows[1:] if r[id_idx] not in to_delete]
                        changed = len(rows) - len(kept)
                    if not changed:
                        self._json({"error": "No matching jobs found."}, 404)
                        return
                    buf = io.StringIO()
                    csv.writer(buf, quoting=csv.QUOTE_ALL).writerows(kept)
                    content = base64.b64encode(buf.getvalue().encode()).decode()
                    saved = _gh(JOBS_ENDPOINT, "PUT", {
                        "message": f"chore(jobs): {action} selected job(s)",
                        "content": content, "sha": sha,
                    })
                    snapshot_pending = _save_snapshot(action, saved["commit"]["sha"], changed if action == "delete" else 0)
                    self._json({"ok": True, "archived" if action == "archive" else "deleted": changed,
                                "snapshot_pending": snapshot_pending})
                    return
                self._json({"error": "CSV conflict, refresh and retry."}, 409)
            except Exception as e:
                self._json({"error": str(e)}, 502)

        else:
            self.send_error(404)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    print(f"Dashboard → http://localhost:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Dashboard).serve_forever()
