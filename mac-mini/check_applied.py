#!/usr/bin/env python3
"""
Visits a LinkedIn job page and verifies the application was actually submitted.

Decision logic (conservative — false negative is better than false positive):
  1. Session expired (redirected to login)  → needs-review (re-check after re-login)
  2. Easy Apply button still visible        → needs-review
  3. Job no longer available                → archived
  4. Explicit Applied indicator found       → applied (confirmed)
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
    "p:has-text('Job id provided may not be valid'), "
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
    ':text-is("Application submitted"), '
    "li:has-text('Application submitted'), "
    "span:has-text('Application submitted'), "
    "h3:has-text('Application submitted'), "
    "button[aria-label='Applied'], "
    ".jobs-s-apply__application-link:has-text('Applied')"
)


def visible(page, selector):
    return any(element.is_visible() for element in page.query_selector_all(selector))


def application_status(page):
    if any(part in page.url for part in ("/login", "/authwall", "/checkpoint")):
        return "needs-review", "session unavailable — re-login and re-check"
    if visible(page, REMOVED_SEL):
        return "archived", "job unavailable — posting removed or job ID invalid"
    if visible(page, EASY_APPLY_SEL):
        return "needs-review", "submission not confirmed: Easy Apply button still visible"
    if visible(page, APPLIED_SEL):
        return "applied", "confirmed: explicit LinkedIn application submitted status"
    return "needs-review", "submission not confirmed: no explicit applied status"


def result(status: str, notes: str = "") -> None:
    print(json.dumps({"status": status, "notes": notes}))
    sys.exit(0)


def main() -> None:
    from playwright.sync_api import sync_playwright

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

            result(*application_status(page))

        except Exception as e:
            result("needs-review", f"check error: {str(e)[:200]}")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
