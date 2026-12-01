#!/usr/bin/env python3
"""
One-time (and periodic, when the session expires) interactive LinkedIn
login. Opens a real, visible Chromium window, lets you log in by hand
(including any 2FA/verification challenge), then saves the
authenticated session to linkedin_storage_state.json for
browse_linkedin.py to reuse headlessly.

Run this manually on the mac mini (py-job copy, saves next to this file):
  - the first time you set this up, and
  - again whenever browse_linkedin.py starts returning
    "session expired" errors.

Usage:
    python3 login_linkedin.py
"""

import shutil
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
STORAGE_STATE = HERE / "linkedin_storage_state.json"


def main() -> None:
    if STORAGE_STATE.exists():
        # Logging in again overwrites the saved session — most often
        # that's just refreshing an expired one, but it's also how
        # switching to a different LinkedIn account works. Either way,
        # keep the old one recoverable instead of silently discarding
        # it (also gitignored — never copy this off the machine).
        backup = HERE / f"linkedin_storage_state.json.bak.{int(time.time())}"
        shutil.copy2(STORAGE_STATE, backup)
        print(f"Existing session backed up to {backup.name}")

    with sync_playwright() as p:
        # channel="chrome" uses the real, installed Google Chrome, not
        # Playwright's bundled Chromium — the bundled one carries
        # automation markers (navigator.webdriver, etc.) that trip
        # LinkedIn/Google's "this browser may not be secure" block
        # before login even gets a chance to run.
        browser = p.chromium.launch(channel="chrome", headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto("https://www.linkedin.com/login")
        print("Log into LinkedIn in the window that just opened.")
        print("Once you're on your feed/home page, come back here and press Enter.")
        input()
        context.storage_state(path=str(STORAGE_STATE))
        browser.close()

    print(f"Saved session to {STORAGE_STATE}")
    print("This file holds live LinkedIn session cookies — it's gitignored "
          "and must never be committed, shared, or copied off this machine.")


if __name__ == "__main__":
    main()
