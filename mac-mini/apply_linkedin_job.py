#!/usr/bin/env python3
"""
Applies to a LinkedIn job via Easy Apply using a persisted Playwright session.

Usage:
    python3 apply_linkedin_job.py --job-id 123456 \\
        --url https://www.linkedin.com/jobs/view/123456/ \\
        --phone "+64 21 ..."

Prints JSON to stdout: {"status": "applied"|"needs-review"|"failed", "notes": "..."}

Form handling strategy (layered):
  1. Phone — from --phone arg
  2. Resume — uploads resume.pdf if present next to this script
  3. Radio / checkbox questions — keyword-matched against profile.yml screening_answers
  4. Dropdown selects — same keyword match
  5. Text inputs / textareas — same keyword match, then Claude API fallback
     (needs ANTHROPIC_API_KEY in .env), then needs-review if still unanswered

Exits 0 always; status field carries the outcome so listener.py can relay it.

listener.py serialises calls — never run concurrently with scrape_linkedin_jobs.py.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from check_applied import application_status, visible
from form_fields import fill_fields, FORM_DIAGNOSTICS, _capture_fields

HERE = Path(__file__).resolve().parent
STORAGE_STATE = HERE / "linkedin_storage_state.json"
PROFILE_FILE  = HERE / "profile.yml"

NAV_TIMEOUT_MS  = 30_000
STEP_PAUSE_S    = 1.5


def result(status: str, notes: str = "") -> None:
    payload = {"status": status, "notes": notes}
    if FORM_DIAGNOSTICS:
        payload["diagnostics"] = FORM_DIAGNOSTICS[:40]
    print(json.dumps(payload))
    sys.exit(0)


def load_profile() -> dict:
    supplied = os.environ.get("PYJOB_PROFILE_JSON")
    if supplied:
        try:
            profile = json.loads(supplied)
            if isinstance(profile, dict):
                return profile
            print("WARNING: supplied profile JSON is not an object", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"WARNING: supplied profile JSON is invalid: {e}", file=sys.stderr)
    if not PROFILE_FILE.exists():
        return {}
    try:
        import yaml
        with open(PROFILE_FILE, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as e:
        print(f"WARNING: could not load profile.yml: {e}", file=sys.stderr)
        return {}


_STOP_WORDS = {
    "a", "an", "the", "is", "are", "do", "does", "did", "have", "has",
    "you", "your", "how", "many", "what", "which", "this", "that",
    "of", "to", "in", "on", "at", "for", "with", "and", "or", "not",
    "as", "be", "it", "us", "we", "he", "she", "they",
}


def _alias_words(alias: str) -> list[str]:
    """Split alias into meaningful words, excluding stop words and short tokens."""
    return [w for w in re.findall(r"\w+", alias.casefold()) if w not in _STOP_WORDS and len(w) > 2]


def _word_set(text: str) -> set[str]:
    """Split text into word tokens, stripping punctuation — no filtering.
    Used for answer-side matching where short words like 'No', '2' must be kept."""
    return {
        "".join(ch for ch in token if ch.isalnum())
        for token in text.lower().split()
        if any(ch.isalnum() for ch in token)
    }


def keyword_match(label: str, profile: dict) -> str | None:
    """Return the configured answer whose alias words all appear in label, or None.

    Each alias is split into meaningful words (stop words removed); a match
    fires when ALL words appear in the label — no exact phrase required.
    Checks `prefill` first, then `screening_answers`.
    """
    # Exact wording is required for facts whose scope changes the answer.
    tokens = lambda text: tuple(re.findall(r"\w+", text.casefold()))
    question = tokens(label)
    sensitive = {"authorized", "authorised", "authorization", "visa", "sponsorship",
                 "salary", "pay", "experience", "right", "not", "without", "never"}
    candidates = []
    for section in ("prefill", "screening_answers"):
        for aliases, answer in profile.get(section, {}).items():
            for alias in aliases.split("|"):
                phrase = tokens(alias)
                exact = phrase == question
                starts = [i for i in range(len(question) - len(phrase) + 1)
                          if question[i:i+len(phrase)] == phrase] if phrase else []
                # A long, specific saved fact may match a longer legal declaration.
                # Do not accept it when the proposition itself is negated before the phrase.
                explicit_fact = (len(phrase) >= 6 and starts and str(answer).casefold() in {"yes", "no"}
                                 and not any(token in {"not", "never", "without", "no"}
                                             for token in question[:starts[0]]))
                if not exact and (set(question) | set(phrase)) & sensitive and not explicit_fact:
                    continue
                if starts:
                    candidates.append(((exact, len(phrase)), str(answer)))
    if not candidates:
        return None
    best = max(rank for rank, _ in candidates)
    answers = {answer for rank, answer in candidates if rank == best}
    return answers.pop() if len(answers) == 1 else None



MODAL_SEL = (
    "dialog, "
    "[data-test-modal-id='easy-apply-modal'], "
    ".jobs-easy-apply-modal, "
    "div[role='dialog'][aria-labelledby*='easy-apply']"
)
SUCCESS_SEL = (
    "dialog:has-text('Application submitted'), "
    "dialog:has-text('Your application was sent'), "
    "h3:has-text('Application submitted'), "
    "[data-test-modal-id='easy-apply-success-modal']"
)


def handle_form(page, phone: str, profile: dict, max_pages: int = 6, resume_path=None) -> tuple[str, str]:
    """
    Iterates through Easy Apply form pages, filling fields, until submission
    or a hard stop. Returns (status, notes) where status is one of
    "applied", "needs-review", or "failed".
    """
    modal_ever_seen    = False
    prev_modal_text    = ""

    for _page_num in range(max_pages):
        time.sleep(STEP_PAUSE_S)

        # Success indicators
        if visible(page, SUCCESS_SEL):
            return "applied", ""

        # Modal must still be open
        modal = page.query_selector(MODAL_SEL)
        if not modal:
            if modal_ever_seen:
                if visible(page, SUCCESS_SEL):
                    return "applied", ""
                return "needs-review", "modal closed without success confirmation"
            else:
                return "failed", "modal never opened — Easy Apply button didn't work"

        modal_ever_seen = True

        # ── Stuck-page detection ──────────────────────────────────────────────
        # Compare pre-fill modal text to previous iteration; if unchanged, Next
        # didn't advance the form (blocked by a validation error we can't satisfy).
        current_modal_text = modal.inner_text()
        if _page_num > 1 and prev_modal_text and current_modal_text == prev_modal_text:
            err_els = modal.query_selector_all(
                "[data-test-inline-feedback--error], "
                ".artdeco-inline-feedback--error, "
                ".fb-dash-form-element__error-message, "
                "[data-test-form-element-error], "
                ".error-container, "
                "[aria-live='assertive'], "
                "[role='alert']"
            )
            err_msgs = [e.inner_text().strip() for e in err_els if e.inner_text().strip()]
            _capture_fields(modal, _page_num + 1, err_msgs)
            if err_msgs:
                detail = "; ".join(err_msgs)
            else:
                # dump visible page text to show which fields are on the stuck page
                text_snip = " | ".join(
                    t.strip() for t in (prev_modal_text or "").splitlines() if t.strip()
                )[:600]
                page_fields = [field for field in FORM_DIAGNOSTICS if field.get('page') == _page_num + 1]
                invalid_fields = [field for field in page_fields if field.get('validation_message')]
                validation = "; ".join(
                    f"{field['question']}: {field['validation_message']}" for field in invalid_fields
                )[:300]
                field_summary = "; ".join(
                    f"{field['question']} [{field['field_type']}{', required' if field['required'] else ''}]"
                    for field in page_fields
                )[:300]
                detail = f"silent validation block | page text: {text_snip} | fields: {field_summary}"
                if validation:
                    detail += f" | browser validation: {validation}"
            return "needs-review", f"stuck on form page {_page_num} — {detail}"
        prev_modal_text = current_modal_text

        issues = fill_fields(modal, page, profile, phone, keyword_match, resume_path, _page_num + 1)
        if issues:
            return "needs-review", "Missing or invalid fields: " + "; ".join(issues)[:440]

        # ── Advance / submit ──────────────────────────────────────────────────
        submit_btn = modal.query_selector(
            "button[aria-label='Submit application'], "
            "button:has-text('Submit application')"
        )
        next_btn = modal.query_selector(
            "button[aria-label='Continue to next step'], "
            "button[aria-label='Review your application'], "
            "button:has-text('Next'), "
            "button:has-text('Review')"
        )

        if submit_btn:
            submit_btn.click()
            time.sleep(3)
            if visible(page, SUCCESS_SEL):
                return "applied", ""
            return "needs-review", "submit clicked without explicit submission confirmation"
        elif next_btn:
            prev_modal_text = modal.inner_text()  # snapshot after fill, before click
            next_btn.click()
            time.sleep(2)
        else:
            # Collect visible button labels for diagnosis
            btns = [b.inner_text().strip() for b in modal.query_selector_all("button") if b.inner_text().strip()]
            return "needs-review", f"no next/submit button found; visible buttons: {btns[:5]}"

    return "needs-review", f"form not completed after {max_pages} pages"


def main() -> None:
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser()
    parser.add_argument("--job-id",    required=True)
    parser.add_argument("--url",       required=True)
    parser.add_argument("--phone",     default="")
    parser.add_argument("--resume",    default="")
    parser.add_argument("--max-pages", type=int, default=6)
    args = parser.parse_args()

    if not STORAGE_STATE.exists():
        result("failed",
               "linkedin_storage_state.json missing — run login_linkedin.py from py-asis")

    profile     = load_profile()
    resume_path = Path(args.resume) if args.resume else None

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(storage_state=str(STORAGE_STATE))
        context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
        )
        page    = context.new_page()

        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            time.sleep(2)

            # ── Fast status checks before touching the form ───────────────────
            if application_status(page)[0] == "applied":
                result("applied", "already applied per explicit LinkedIn status")

            if page.query_selector(
                "span:has-text('No longer accepting applications'), "
                "div:has-text('No longer accepting applications')"
            ):
                result("failed", "job no longer accepting applications")
            # ─────────────────────────────────────────────────────────────────

            easy_btn = page.query_selector(
                "button.jobs-apply-button:has-text('Easy Apply'), "
                "button[aria-label*='Easy Apply'], "
                "button:has-text('Easy Apply')"
            )
            if not easy_btn:
                result("failed", "Easy Apply button not found on this job page")

            easy_btn.click()
            time.sleep(2)

            status, notes = handle_form(page, args.phone, profile, args.max_pages, resume_path)
            if status == "applied":
                page.goto(args.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                time.sleep(2.5)
                status, notes = application_status(page)
            result(status, notes)

        except Exception as e:
            result("failed", str(e)[:300])
        finally:
            browser.close()


if __name__ == "__main__":
    main()
