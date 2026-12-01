#!/usr/bin/env python3
"""
Scrapes LinkedIn Jobs for Easy Apply listings matching the given keywords.
Uses a persisted Playwright session — run login_linkedin.py in this folder
once to create linkedin_storage_state.json.

Usage:
    python3 scrape_linkedin_jobs.py --keywords "service desk" --location "" --max 50

Prints JSON array to stdout: [{job_id, title, company, location, url}, ...]
On error prints {"error": "..."} and exits 0 (listener treats this as a soft fail).

listener.py already serialises calls — never run this concurrently with itself
or with apply_linkedin_job.py.

NOTE ON SELECTORS: LinkedIn's DOM changes often. Cards on the
/jobs/search-results layout carry the job id in componentkey=
"job-card-component-ref-<id>"; class names are hashed, so don't rely on them.
If results come back empty, inspect the page and update CARD_SEL / parse_card.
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

# LinkedIn's jobs search ignores free-text ?location= values (it shows 0 results
# and silently falls back to a default area), so we pass a numeric geoId.
# f_AL=true filters to Easy Apply only; sortBy=DD = most recent first.
SEARCH_URL_TMPL = (
    "https://www.linkedin.com/jobs/search-results/"
    "?keywords={keywords}&geoId={geo_id}&f_AL=true&sortBy=DD"
)
DEFAULT_GEO_ID = "105490917"  # New Zealand
GEO_IDS = {
    "new zealand": "105490917",
    "united kingdom": "101165590",
}

NAV_TIMEOUT_MS  = 30_000
PAUSE_AFTER_NAV = 8.0
SCROLL_ROUNDS   = 8
CARD_SEL = "div[role=button][componentkey^='job-card-component-ref-']"


def fail(reason: str) -> None:
    print(json.dumps({"error": reason}))
    sys.exit(0)


def resolve_geo_id(location: str) -> str:
    """Empty -> New Zealand; digits -> used as geoId; known name -> its geoId."""
    loc = location.strip().strip("'\"")
    if not loc:
        return DEFAULT_GEO_ID
    if loc.isdigit():
        return loc
    geo = GEO_IDS.get(loc.lower())
    if not geo:
        fail(f"unknown location {location!r} — pass a numeric LinkedIn geoId "
             f"or one of: {', '.join(GEO_IDS)}")
    return geo


def parse_card(card) -> dict | None:
    """Extract a job dict from a card, or None if it should be skipped."""
    key = card.get_attribute("componentkey") or ""
    m = re.search(r"job-card-component-ref-(\d+)", key)
    if not m:
        return None
    lines = [t.strip() for t in card.inner_text().split("\n") if t.strip()]
    if not lines or not any("Easy Apply" in t for t in lines):
        return None
    if any(t.startswith("Applied") for t in lines):
        return None  # already applied
    # lines: title, title (repeated for accessibility), company, location, ...
    title = re.sub(r"\s*\(Verified job\)\s*$", "", lines[0])
    rest = lines[2:] if len(lines) > 1 and lines[1] == title else lines[1:]
    return {
        "job_id":   m.group(1),
        "title":    title,
        "company":  rest[0] if len(rest) > 0 else "",
        "location": rest[1] if len(rest) > 1 else "",
        "url":      f"https://www.linkedin.com/jobs/view/{m.group(1)}/",
    }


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
        geo_id=resolve_geo_id(args.location),
    )

    jobs: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(
            storage_state=str(STORAGE_STATE),
            viewport={"width": 1400, "height": 900},
        )
        page = context.new_page()

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            time.sleep(PAUSE_AFTER_NAV)

            if "/login" in page.url or "/authwall" in page.url or "/checkpoint" in page.url:
                fail("LinkedIn session expired — re-run login_linkedin.py on the Mac mini")

            # The results list is lazy-loaded: keep scrolling the last card
            # into view until the card count stops growing.
            cards = page.query_selector_all(CARD_SEL)
            for _ in range(SCROLL_ROUNDS):
                if not cards:
                    break
                cards[-1].scroll_into_view_if_needed()
                time.sleep(1.5)
                more = page.query_selector_all(CARD_SEL)
                if len(more) == len(cards) or len(more) >= args.max:
                    cards = more
                    break
                cards = more
            print(f"Found {len(cards)} cards on page", file=sys.stderr)

            seen_ids: set[str] = set()
            for card in cards:
                job = parse_card(card)
                if not job or job["job_id"] in seen_ids:
                    continue
                seen_ids.add(job["job_id"])
                jobs.append(job)
                if len(jobs) >= args.max:
                    break

        except Exception as e:
            fail(str(e))
        finally:
            browser.close()

    print(json.dumps(jobs))


if __name__ == "__main__":
    main()
