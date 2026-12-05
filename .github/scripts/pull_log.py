#!/usr/bin/env python3
"""Write the latest workflow run's Mac mini pull/poll history as JSON Lines."""

import argparse
import json
import os
import urllib.error
import urllib.request
import time
import uuid
import jwt
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

PULL_REPORT_URL = os.environ.get("PULL_REPORT_URL", "")
PULL_REPORT_TOKEN = os.environ.get("STATUS_REPORT_TOKEN", "")
PULL_APP_ID = os.environ.get("PULL_APP_ID", "")
PULL_APP_PRIVATE_KEY = os.environ.get("PULL_APP_PRIVATE_KEY", "")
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
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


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
    installation = _github_json(
        "https://api.github.com/repos/jayreck996/LOG/installation", app_jwt
    )
    token = _github_json(
        f"https://api.github.com/app/installations/{installation['id']}/access_tokens",
        app_jwt,
        method="POST",
        body={"repositories": ["LOG"], "permissions": {"contents": "write"}},
    )
    _github_token = token["token"]
    _github_token_expires = datetime.fromisoformat(
        token["expires_at"].replace("Z", "+00:00")
    ).timestamp()
    return _github_token


def _path() -> Path | None:
    value = os.environ.get("PULL_LOG", "").strip()
    return Path(value) if value else None


def _record(workflow: str, event: str, **fields):
    global _github_token, _github_token_expires
    path = _path()
    row = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "workflow": workflow or os.environ.get("PULL_WORKFLOW", "unknown"),
        "run_id": str(os.environ.get("GITHUB_RUN_ID", "manual")),
        "event_id": uuid.uuid4().hex,
        "event": event,
        **fields,
    }
    if path and not PULL_REPORT_URL:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(row, separators=(",", ":")) + "\n")
    if PULL_REPORT_URL and PULL_REPORT_TOKEN and PULL_APP_ID and PULL_APP_PRIVATE_KEY:
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    PULL_REPORT_URL,
                    data=json.dumps(row).encode(),
                    method="POST",
                    headers={
                        "Authorization": f"Bearer {PULL_REPORT_TOKEN}",
                        "X-GitHub-Token": _github_write_token(),
                        "Origin": "https://jayreck996.github.io",
                        "User-Agent": "py-job-actions/1.0",
                        "Content-Type": "application/json",
                    },
                )
                with urllib.request.urlopen(request, timeout=20) as response:
                    if response.status == 200:
                        return
                    detail = f"HTTP {response.status}"
            except urllib.error.HTTPError as error:
                raw_body = error.read().decode("utf-8", "replace")[:300]
                try:
                    payload = json.loads(raw_body)
                    message = payload.get("message") or payload.get("error") or json.dumps(payload.get("errors", payload))[:200]
                except (ValueError, AttributeError):
                    message = raw_body or "request rejected"
                detail = f"HTTP {error.code} from {urlsplit(error.url).netloc}: {message}"
                if error.code == 401 and urlsplit(error.url).netloc == "api.github.com":
                    _github_token = ""
                    _github_token_expires = 0.0
            except (OSError, urllib.error.URLError) as error:
                detail = type(error).__name__
            if attempt < 2:
                time.sleep(attempt + 1)
        raise RuntimeError(f"[pull-log] Worker could not commit event after 3 attempts ({detail})")
    if PULL_REPORT_URL and (not PULL_REPORT_TOKEN or not PULL_APP_ID or not PULL_APP_PRIVATE_KEY):
        raise RuntimeError("[pull-log] live GitHub commit credentials are not configured")


def reset(workflow: str):
    path = _path()
    if path and not PULL_REPORT_URL:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    _record(workflow, "run-start")


def append(event: str, workflow: str = "", **fields):
    try:
        _record(workflow, event, **fields)
    except OSError as error:
        print(f"[pull-log] could not append ({type(error).__name__})", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["reset"])
    parser.add_argument("--workflow", required=True)
    args = parser.parse_args()
    reset(args.workflow)
