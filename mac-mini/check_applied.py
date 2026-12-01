#!/usr/bin/env python3
"""
Visits a LinkedIn job page and verifies the application was actually submitted.

Decision logic (conservative — false negative is better than false positive):
  1. Session expired (redirected to login)  → needs-review (re-check after re-login)
  2. Easy Apply button still active         → needs-review (false positive)
  3. Explicit Applied indicator found       → applied (confirmed)
  4. Job no longer available               → applied (posting gone, can't re-apply)
  5. Anything else / uncertain             → needs-review (safe re-queue)

Usage:
    python3 check_applied.py --job-id 123456 --url https://www.linkedin.com/jobs/view/123456/

Prints JSON to stdout:
    {"status": "applied",      "notes": "confirmed: ..."}
    {"status": "needs-review", "notes": "false positive: ..."}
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
SETTLE_S       = 2.5     # wait for LinkedIn JS to hydrate before checking

# Redirected to login → session expired
LOGIN_SEL = (
    "form.login__form, "
    "input[name='session_key'], "
    "a[href*='/login']"
)

# Job no longer available
REMOVED_SEL = (
    "h1:has-text('This job is no longer available'), "
    "div.jobs-details__not-found, "
    "section:has-text('No longer accepting applications')"
)

# Easy Apply still active = application was NOT submitted
EASY_APPLY_SEL = (
    "button.jobs-apply-button:has-text('Easy Apply'), "
    "button[aria-label*='Easy Apply'], "
    "button:has-text('Easy Apply')"
)

# Explicit confirmation the application went through.
# LinkedIn shows an "Application status" section with "Application submitted"
# and a "View resume" link after a successful Easy Apply submission.
APPLIED_SEL = (
    "a:has-text('View resume'), "               # most reliable — only appears post-submit
    "h2:has-text('Application status'), "       # section heading
    "li:has-text('Application submitted'), "    # timeline entry
    "span:has-text('Application submitted'), "
    # legacy / modal selectors kept as fallback
    ".artdeco-inline-feedback--success, "
    "[data-test-modal-id='easy-apply-success-modal'], "
    "h3:has-text('Application submitted')"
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
        result("needs-review", "linkedin_storage_state.json missing — re-login required")

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(storage_state=str(STORAGE_STATE))
        page    = context.new_page()

        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            time.sleep(SETTLE_S)

            # 1. Session expired?
            if "/login" in page.url or "/authwall" in page.url:
                result("needs-review", "session expired — re-login and re-check")

            # 2. Easy Apply still active = false positive → re-queue for bot retry
            if page.query_selector(EASY_APPLY_SEL):
                result("pending", "false positive: Easy Apply button still active")

            # 3. Explicit applied confirmation
            if page.query_selector(APPLIED_SEL):
                result("applied", "confirmed: Applied indicator found")

            # 4. Job removed = application can't be re-submitted regardless
            if page.query_selector(REMOVED_SEL):
                result("applied", "job no longer available — keeping applied")

            # 5. Uncertain — human review safer than risking a duplicate application
            result("needs-review", f"could not confirm application on {page.url}")

        except Exception as e:
            result("needs-review", f"check error: {str(e)[:200]}")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
