#!/usr/bin/env python3
"""
Generates docs/jobs.json from the XLS jobs CSV for the GitHub Pages dashboard.
Called by apply-jobs.yml and scrape-jobs.yml after publishing the CSV.
"""

import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

JOBS_CSV  = Path(os.environ["JOBS_CSV"])
DOCS_DIR  = Path(os.environ.get("DOCS_DIR", "docs"))
OUT_FILE  = DOCS_DIR / "jobs.json"

FIELDS = ["job_id", "title", "company", "location", "url",
          "status", "scraped_at", "applied_at", "notes"]


def main():
    if not JOBS_CSV.exists():
        print(f"CSV not found: {JOBS_CSV}", file=sys.stderr)
        sys.exit(1)

    with JOBS_CSV.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    jobs = [{k: r.get(k, "") for k in FIELDS} for r in rows]

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "jobs": jobs,
    }
    OUT_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Written {len(jobs)} jobs to {OUT_FILE}")


if __name__ == "__main__":
    main()
