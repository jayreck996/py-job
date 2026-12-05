#!/usr/bin/env python3
"""Write the latest workflow run's Mac mini pull/poll history as JSON Lines."""

import argparse
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PULL_REPORT_URL = os.environ.get("PULL_REPORT_URL", "")
PULL_REPORT_TOKEN = os.environ.get("STATUS_REPORT_TOKEN", "")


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
        "event": event,
        **fields,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(row, separators=(",", ":")) + "\n")
    if PULL_REPORT_URL and PULL_REPORT_TOKEN:
        request = urllib.request.Request(
            PULL_REPORT_URL,
            data=json.dumps(row).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {PULL_REPORT_TOKEN}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=4) as response:
                if response.status != 200:
                    print(f"[pull-log] live report returned HTTP {response.status}", flush=True)
        except (OSError, urllib.error.URLError) as error:
            print(f"[pull-log] live report unavailable ({type(error).__name__})", flush=True)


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
