#!/usr/bin/env python3
"""
Scrapes LinkedIn Jobs for Easy Apply listings matching the given keywords.
Uses a persisted Playwright session — share linkedin_storage_state.json from
py-asis (run login_linkedin.py there once to create it).

Usage:
    python3 scrape_linkedin_jobs.py --keywords "service desk" --location "" --max 50

Prints JSON array to stdout: [{job_id, title, company, location, url}, ...]
On error prints {"error": "..."} and exits 0 (listener treats this as a soft fail).

listener.py already serialises calls — never run this concurrently with itself
or with apply_linkedin_job.py.

NOTE ON SELECTORS: LinkedIn's DOM changes often. These selectors were written
against late-2026 layout. If titles/companies come back empty, inspect the
jobs search page and update the selectors below.
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
STORAGE_STATE = HERE / "linkedin_storage_state.json"

# f_AL=true filters to Easy Apply only; sortBy=DD = most recent first
SEARCH_URL_TMPL = (
    "https://www.linkedin.com/jobs/search/"
    "?keywords={keywords}&location={location}&f_AL=true&sortBy=DD"
)

NAV_TIMEOUT_MS  = 30_000
SCROLL_ROUNDS   = 5
PAUSE_AFTER_NAV = 3.0
PAUSE_BETWEEN_CARDS = 1.2


def fail(reason: str) -> None:
    print(json.dumps({"error": reason}))
    sys.exit(0)


def parse_job_id(text: str) -> str:
    m = re.search(r"(?:currentJobId=|/jobs/view/)(\d+)", text)
    return m.group(1) if m else ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keywords", default="service desk")
    parser.add_argument("--location", default="")
    parser.add_argument("--max", type=int, default=50)
    args = parser.parse_args()

    if not STORAGE_STATE.exists():
        fail(
            "linkedin_storage_state.json missing — run login_linkedin.py from this folder "
            "to create a persisted session, then copy or symlink it here"
        )

    url = SEARCH_URL_TMPL.format(
        keywords=args.keywords.replace(" ", "%20"),
        location=args.location.replace(" ", "%20"),
    )

    jobs: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(storage_state=str(STORAGE_STATE))
        page    = context.new_page()

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            time.sleep(PAUSE_AFTER_NAV)

            # Scroll to trigger lazy-loading of more results
            for _ in range(SCROLL_ROUNDS):
                page.keyboard.press("End")
                time.sleep(1.5)

            cards = page.query_selector_all("li.jobs-search-results__list-item")
            print(f"Found {len(cards)} cards on page", file=sys.stderr)

            seen_ids: set[str] = set()

            for card in cards[: args.max]:
                try:
                    card.scroll_into_view_if_needed()
                    card.click()
                    time.sleep(PAUSE_BETWEEN_CARDS)

                    # Confirm Easy Apply is available in the detail pane
                    easy_btn = page.query_selector(
                        "button.jobs-apply-button:has-text('Easy Apply'), "
                        "button[aria-label*='Easy Apply']"
                    )
                    if not easy_btn:
                        continue

                    # Job URL / ID from detail pane URL or card link
                    job_id = parse_job_id(page.url)
                    if not job_id:
                        link = card.query_selector("a[href*='/jobs/view/']")
                        if link:
                            job_id = parse_job_id(link.get_attribute("href") or "")
                    if not job_id or job_id in seen_ids:
                        continue
                    seen_ids.add(job_id)

                    title_el    = card.query_selector(
                        ".job-card-list__title, .artdeco-entity-lockup__title"
                    )
                    company_el  = card.query_selector(
                        ".job-card-container__primary-description, "
                        ".artdeco-entity-lockup__subtitle"
                    )
                    location_el = card.query_selector(
                        ".job-card-container__metadata-item"
                    )

                    jobs.append({
                        "job_id":   job_id,
                        "title":    title_el.inner_text().strip()    if title_el    else "",
                        "company":  company_el.inner_text().strip()  if company_el  else "",
                        "location": location_el.inner_text().strip() if location_el else "",
                        "url":      f"https://www.linkedin.com/jobs/view/{job_id}/",
                    })

                except Exception as e:
                    print(f"card error: {e}", file=sys.stderr)
                    continue

        except Exception as e:
            fail(str(e))
        finally:
            browser.close()

    print(json.dumps(jobs))


if __name__ == "__main__":
    main()
