#!/usr/bin/env python3
"""
Visits a LinkedIn job page and checks whether the application was actually
submitted (confirmed applied) or if Easy Apply is still active (false positive).

Usage:
    python3 check_applied.py --job-id 123456 --url https://www.linkedin.com/jobs/view/123456/

Prints JSON to stdout:
    {"status": "applied",        "notes": "confirmed"}
    {"status": "needs-review",   "notes": "false positive: Easy Apply still active"}

Exits 0 always; status field carries the outcome.
"""

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
STORAGE_STATE = HERE / "linkedin_storage_state.json"

NAV_TIMEOUT_MS = 30_000

APPLIED_SEL = (
    # LinkedIn marks the button area with 'Applied' text when already submitted
    "button.jobs-apply-button:has-text('Applied'), "
    ".post-apply-timeline, "
    "span.artdeco-inline-feedback__message:has-text('applied'), "
    "[aria-label*='Applied'], "
    "span:has-text('Applied') + span"   # "Applied" label next to date
)

EASY_APPLY_SEL = (
    "button.jobs-apply-button:has-text('Easy Apply'), "
    "button[aria-label*='Easy Apply']"
)


def result(status: str, notes: str = "") -> None:
    print(json.dumps({"status": status, "notes": notes}))
    sys.exit(0)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--url",    required=True)
    args = parser.parse_args()

    if not STORAGE_STATE.exists():
        result("applied", "linkedin_storage_state.json missing — keeping applied")

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(storage_state=str(STORAGE_STATE))
        page    = context.new_page()

        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            time.sleep(2)

            if page.query_selector(APPLIED_SEL):
                result("applied", "confirmed: Applied badge found")

            if page.query_selector(EASY_APPLY_SEL):
                result("needs-review", "false positive: Easy Apply button still active")

            # Neither indicator found — could be external apply or page changed.
            # Safe default: keep as applied rather than wrongly downgrading.
            result("applied", "no Easy Apply button — presumed applied or external")

        except Exception as e:
            result("applied", f"check error (keeping applied): {str(e)[:200]}")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
