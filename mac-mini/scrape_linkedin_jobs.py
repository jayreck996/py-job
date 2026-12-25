#!/usr/bin/env python3
"""
Scrapes LinkedIn Jobs for Easy Apply listings using a persisted Playwright
authenticated session.  Run login_linkedin.py once to create
linkedin_storage_state.json, then this script can run headlessly.

Usage:
    python3 scrape_linkedin_jobs.py --keywords "service desk" --location "" --max 50

Prints JSON array to stdout: [{job_id, title, company, location, url}, ...]
On error prints {"error": "..."} and exits 0 (listener treats this as a soft fail).

listener.py already serialises calls — never run this concurrently with itself
or with apply_linkedin_job.py.

NOTE ON SELECTORS: LinkedIn's DOM changes often. Cards carry the job id in
componentkey="job-card-component-ref-<id>"; class names are hashed so we
avoid them.  If results come back empty, inspect the page and update CARD_SEL.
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

# f_AL=true  — Easy Apply only (server-side enforced in authenticated sessions)
# f_WT=2     — remote only  (1=on-site, 3=hybrid)
# sortBy=DD  — most recent first
SEARCH_URL_TMPL = (
    "https://www.linkedin.com/jobs/search/"
    "?keywords={keywords}&geoId={geo_id}&f_AL=true{work_type_param}&sortBy=DD"
)

DEFAULT_GEO_IDS = ["105490917", "101165590", "102454443", "102713980"]  # NZ, UK, Singapore, India

GEO_IDS = {
    "new zealand":    "105490917",
    "nz":             "105490917",
    "united kingdom": "101165590",
    "uk":             "101165590",
    "singapore":      "102454443",
    "sg":             "102454443",
    "india":          "102713980",
    "in":             "102713980",
}

# UK, Singapore, Thailand: remote only.  NZ: all work types.
GEO_WORK_TYPES: dict[str, str] = {
    "101165590": "&f_WT=2",  # UK — remote
    "102454443": "&f_WT=2",  # Singapore — remote
    "102713980": "&f_WT=2",  # India — remote
}

NAV_TIMEOUT_MS  = 30_000
PAUSE_AFTER_NAV = 8.0
SCROLL_ROUNDS   = 10
CARD_SEL = "[data-entity-urn*='jobPosting']"


def fail(reason: str) -> None:
    print(json.dumps({"error": reason}))
    sys.exit(0)


def resolve_geo_ids(location: str) -> list[str]:
    """Empty -> NZ + UK + Singapore; comma-separated names/ids -> their geoIds."""
    loc = location.strip().strip("'\"")
    if not loc:
        return DEFAULT_GEO_IDS
    result = []
    for part in [p.strip() for p in loc.split(",") if p.strip()]:
        if part.isdigit():
            result.append(part)
        else:
            geo = GEO_IDS.get(part.lower())
            if not geo:
                fail(f"unknown location {part!r} — pass numeric LinkedIn geoIds "
                     f"or one of: {', '.join(GEO_IDS)}")
            result.append(geo)
    return result


def parse_card(card) -> dict | None:
    """Extract a job dict from a search-results card, or None to skip."""
    urn = card.get_attribute("data-entity-urn") or ""
    m = re.search(r"jobPosting:(\d+)", urn)
    if not m:
        return None
    lines = [t.strip() for t in card.inner_text().split("\n") if t.strip()]
    if not lines:
        return None
    # f_AL=true in search URL already guarantees Easy Apply only.
    # Skip cards where we have already applied.
    if any(t.startswith("Applied") for t in lines):
        return None
    title_el = card.query_selector("a[href*='/jobs/view/']")
    title = re.sub(r"\s*\(Verified job\)\s*$", "", title_el.inner_text().strip() if title_el else lines[0])
    loc_el = card.query_selector("span[class*='location']")
    location = loc_el.inner_text().strip() if loc_el else ""
    # Company: first line after title that is not the location or time-ago
    company = ""
    seen_title = 0
    for line in lines:
        if line == title:
            seen_title += 1
        elif seen_title >= 1 and line != location and not re.match(r"\d+ (day|week|month|hour|minute)", line, re.I):
            company = line
            break
    return {
        "job_id":   m.group(1),
        "title":    title,
        "company":  company,
        "location": location,
        "url":      f"https://www.linkedin.com/jobs/view/{m.group(1)}/",
    }


def _post_filter_remote(job: dict, geo_id: str) -> bool:
    """Return True (keep) unless geo requires remote and location says otherwise."""
    if GEO_WORK_TYPES.get(geo_id) != "&f_WT=2":
        return True
    loc = job.get("location", "").lower()
    has_explicit = any(t in loc for t in ["(remote)", "(on-site)", "(hybrid)"])
    if has_explicit and "(remote)" not in loc:
        return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keywords", default="service desk")
    parser.add_argument("--location", default="")
    parser.add_argument("--max", type=int, default=50)
    args = parser.parse_args()

    if not STORAGE_STATE.exists():
        fail(
            "linkedin_storage_state.json missing — run login_linkedin.py from "
            "this folder to create a persisted session"
        )

    geo_ids = resolve_geo_ids(args.location)
    keywords_enc = args.keywords.replace(" ", "%20")
    all_jobs: dict[str, dict] = {}  # job_id -> job, deduped across locations

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            storage_state=str(STORAGE_STATE),
            viewport={"width": 1400, "height": 900},
        )
        context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
        )
        page = context.new_page()

        try:
            for geo_id in geo_ids:
                work_type_param = GEO_WORK_TYPES.get(geo_id, "")
                url = SEARCH_URL_TMPL.format(
                    keywords=keywords_enc,
                    geo_id=geo_id,
                    work_type_param=work_type_param,
                )
                page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                time.sleep(PAUSE_AFTER_NAV)

                if any(p in page.url for p in ("/login", "/authwall", "/checkpoint")):
                    fail("LinkedIn session expired — re-run login_linkedin.py on the Mac mini")

                # Scroll to load more cards up to the requested max
                cards = page.query_selector_all(CARD_SEL)
                for _ in range(SCROLL_ROUNDS):
                    if not cards:
                        break
                    cards[-1].scroll_into_view_if_needed()
                    time.sleep(1.5)
                    more = page.query_selector_all(CARD_SEL)
                    if len(more) == len(cards):
                        break
                    if args.max > 0 and len(more) >= args.max:
                        cards = more
                        break
                    cards = more

                print(f"geoId={geo_id}: {len(cards)} cards", file=sys.stderr)

                for card in cards:
                    job = parse_card(card)
                    if not job or job["job_id"] in all_jobs:
                        continue
                    if not _post_filter_remote(job, geo_id):
                        continue
                    all_jobs[job["job_id"]] = job
                    if args.max > 0 and len(all_jobs) >= args.max:
                        break

        except Exception as e:
            fail(str(e))
        finally:
            browser.close()

    print(json.dumps(list(all_jobs.values())))


if __name__ == "__main__":
    main()
