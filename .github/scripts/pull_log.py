#!/usr/bin/env python3
"""Commit the latest workflow run's Mac mini pull/poll history to the LOG repo as JSON Lines.

Each event is committed directly to the LOG repo (jayreck996/LOG by default) using a
GitHub App installation token minted in-process. The dashboard reads the committed file
from GitHub; no Worker relay is involved in the pull-log path.
"""

import argparse
import base64
import json
import os
import urllib.error
import urllib.request
import time
import uuid
import jwt
from datetime import datetime, timezone
from pathlib import Path

PULL_APP_ID = os.environ.get("PULL_APP_ID", "")
PULL_APP_PRIVATE_KEY = os.environ.get("PULL_APP_PRIVATE_KEY", "")
PULL_LOG_REPO = os.environ.get("PULL_LOG_REPO", "jayreck996/LOG")
PULL_LOG_PATH = os.environ.get("PULL_LOG_PATH", "PY-JOB/PULL.log")
_github_token = ""
_github_token_expires = 0.0


def _github_json(url: str, token: str, method: str = "GET", body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "py-job-poll-log",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def _invalidate_token() -> None:
    global _github_token, _github_token_expires
    _github_token = ""
    _github_token_expires = 0.0


def _github_write_token() -> str:
    global _github_token, _github_token_expires
    if _github_token and _github_token_expires > time.time() + 60:
        return _github_token
    if not PULL_APP_ID or not PULL_APP_PRIVATE_KEY:
        raise RuntimeError("[pull-log] GitHub App credentials are not configured")
    now = int(time.time())
    app_jwt = jwt.encode(
        {"iat": now - 30, "exp": now + 540, "iss": PULL_APP_ID},
        PULL_APP_PRIVATE_KEY,
        algorithm="RS256",
    )
    repo_name = PULL_LOG_REPO.split("/")[-1]
    installation = _github_json(
        f"https://api.github.com/repos/{PULL_LOG_REPO}/installation", app_jwt
    )
    token = _github_json(
        f"https://api.github.com/app/installations/{installation['id']}/access_tokens",
        app_jwt,
        method="POST",
        body={"repositories": [repo_name], "permissions": {"contents": "write"}},
    )
    _github_token = token["token"]
    _github_token_expires = datetime.fromisoformat(
        token["expires_at"].replace("Z", "+00:00")
    ).timestamp()
    return _github_token


def _path() -> Path | None:
    value = os.environ.get("PULL_LOG", "").strip()
    return Path(value) if value else None


def _commit_record(row: dict) -> None:
    """Commit one event to the LOG repo, deduplicating by event_id and retrying on conflict."""
    url = f"https://api.github.com/repos/{PULL_LOG_REPO}/contents/{PULL_LOG_PATH}"
    line = json.dumps(row, separators=(",", ":"))
    detail = "unknown error"
    for attempt in range(5):
        token = _github_write_token()
        sha = ""
        current_text = ""
        try:
            current = _github_json(url, token)
            sha = current.get("sha", "")
            current_text = base64.b64decode(current.get("content", "")).decode("utf-8")
            for entry in current_text.splitlines():
                try:
                    if json.loads(entry).get("event_id") == row["event_id"]:
                        return  # already committed
                except ValueError:
                    continue
        except urllib.error.HTTPError as error:
            if error.code == 404:
                sha, current_text = "", ""
            elif error.code == 401:
                _invalidate_token()
                detail = "HTTP 401 reading LOG"
                continue
            else:
                detail = f"HTTP {error.code} reading LOG"
                time.sleep(attempt + 1)
                continue
        except (OSError, urllib.error.URLError) as error:
            detail = type(error).__name__
            time.sleep(attempt + 1)
            continue

        # A run-start event truncates the file so each run begins with a clean log.
        content = f"{line}\n" if row["event"] == "run-start" else f"{current_text}{line}\n"
        body = {
            "message": f"chore(log): {row['workflow']} {row['event']} ({row['run_id']})",
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        }
        if sha:
            body["sha"] = sha
        try:
            _github_json(url, token, method="PUT", body=body)
            return
        except urllib.error.HTTPError as error:
            if error.code in (409, 422):
                detail = f"HTTP {error.code} (conflict)"
            elif error.code == 401:
                _invalidate_token()
                detail = "HTTP 401 writing LOG"
            else:
                detail = f"HTTP {error.code} writing LOG"
            time.sleep(attempt + 1)
        except (OSError, urllib.error.URLError) as error:
            detail = type(error).__name__
            time.sleep(attempt + 1)
    raise RuntimeError(f"[pull-log] direct LOG commit failed after retries ({detail})")


def _record(workflow: str, event: str, **fields):
    row = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "workflow": workflow or os.environ.get("PULL_WORKFLOW", "unknown"),
        "run_id": str(os.environ.get("GITHUB_RUN_ID", "manual")),
        "event_id": uuid.uuid4().hex,
        "event": event,
        **fields,
    }
    if PULL_APP_ID and PULL_APP_PRIVATE_KEY:
        _commit_record(row)
        return
    # Offline fallback: write to the checked-out LOG path when no App credentials exist.
    path = _path()
    if not path:
        raise RuntimeError("[pull-log] no GitHub App credentials and no PULL_LOG path configured")
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if event == "run-start" else "a"
    with path.open(mode, encoding="utf-8") as log:
        log.write(json.dumps(row, separators=(",", ":")) + "\n")


def reset(workflow: str):
    _record(workflow, "run-start")


def append(event: str, workflow: str = "", **fields):
    try:
        _record(workflow, event, **fields)
    except Exception as error:  # best-effort: a log event must never fail the run
        print(f"[pull-log] could not append {event}: {error}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["reset"])
    parser.add_argument("--workflow", required=True)
    args = parser.parse_args()
    reset(args.workflow)
