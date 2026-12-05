#!/usr/bin/env python3
"""Write the latest workflow run's Mac mini pull/poll history as JSON Lines."""

import argparse
import json
import os
import urllib.error
import urllib.request
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

PULL_REPORT_URL = os.environ.get("PULL_REPORT_URL", "")
PULL_REPORT_TOKEN = os.environ.get("STATUS_REPORT_TOKEN", "")
PULL_GITHUB_TOKEN = os.environ.get("PULL_GITHUB_TOKEN", "")


def _path() -> Path | None:
    value = os.environ.get("PULL_LOG", "").strip()
    return Path(value) if value else None


def _record(workflow: str, event: str, **fields):
    path = _path()
    if not path:
        return
    row = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "workflow": workflow or os.environ.get("PULL_WORKFLOW", "unknown"),
        "run_id": str(os.environ.get("GITHUB_RUN_ID", "manual")),
        "event_id": uuid.uuid4().hex,
        "event": event,
        **fields,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(row, separators=(",", ":")) + "\n")
    if PULL_REPORT_URL and PULL_REPORT_TOKEN and PULL_GITHUB_TOKEN:
        request = urllib.request.Request(
            PULL_REPORT_URL,
            data=json.dumps(row).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {PULL_REPORT_TOKEN}",
                "X-GitHub-Token": PULL_GITHUB_TOKEN,
                "Content-Type": "application/json",
            },
        )
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    if response.status == 200:
                        return
                    detail = f"HTTP {response.status}"
            except (OSError, urllib.error.URLError) as error:
                detail = type(error).__name__
            if attempt < 2:
                time.sleep(attempt + 1)
        raise RuntimeError(f"[pull-log] Worker could not commit event after 3 attempts ({detail})")
    if PULL_REPORT_URL and (not PULL_REPORT_TOKEN or not PULL_GITHUB_TOKEN):
        raise RuntimeError("[pull-log] live GitHub commit credentials are not configured")


def reset(workflow: str):
    path = _path()
    if not path:
        return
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
