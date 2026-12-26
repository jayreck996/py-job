#!/usr/bin/env python3
"""
Applies to a LinkedIn job via Easy Apply using a persisted Playwright session.

Usage:
    python3 apply_linkedin_job.py --job-id 123456 \\
        --url https://www.linkedin.com/jobs/view/123456/ \\
        --phone "+64 21 ..."

Prints JSON to stdout: {"status": "applied"|"needs-review"|"archived", "notes": "..."}

Form handling strategy:
  1. Direct profile values fill identity fields; an existing uploaded resume is kept.
  2. Python adapts each question and HTML control to a typed JSON field contract.
  3. Local Ollama selects answers from the supplied preset bank and option IDs.
  4. Python validates and fills the returned answer, or leaves the field for review.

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

NAV_TIMEOUT_MS  = 30_000
STEP_PAUSE_S    = 1.5


def result(status: str, notes: str = "") -> None:
    payload = {"status": status, "notes": notes}
    if FORM_DIAGNOSTICS:
        payload["diagnostics"] = FORM_DIAGNOSTICS
    print(json.dumps(payload))
    sys.exit(0)


def load_profile() -> dict:
    """Return the JSON profile supplied by the pipeline.

    JSON is the single source of truth (jayreck996/JSON → PY-JOB/LINKEDIN/JSON.json),
    sent in the apply request and exposed here as PYJOB_PROFILE_JSON. There is no
    local profile.yml fallback: a stale local file silently masking the real profile
    was a source of confusion, so a missing or invalid profile fails loudly instead.
    """
    supplied = os.environ.get("PYJOB_PROFILE_JSON")
    if not supplied:
        result("needs-review", "no profile supplied — PYJOB_PROFILE_JSON is required (JSON.json is the source of truth)")
    try:
        profile = json.loads(supplied)
    except json.JSONDecodeError as e:
        result("needs-review", f"supplied profile JSON is invalid: {e}")
    if not isinstance(profile, dict):
        result("needs-review", "supplied profile JSON is not an object")
    return profile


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
    "applied", "needs-review", or "archived".
    """
    modal_ever_seen    = False
    prev_modal_text    = ""
    prev_page_counter  = ""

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
                return "needs-review", "modal never opened — Easy Apply button didn't work"

        modal_ever_seen = True

        # ── Stuck-page detection ──────────────────────────────────────────────
        # Primary check: page counter (e.g. "6/7 pages") didn't advance after
        # clicking Next/Review. This is reliable even when modal text is empty.
        # Fallback: compare modal text for forms that don't show a counter.
        _counter_match = re.search(r"\d+/\d+\s*pages?", modal.inner_text())
        current_page_counter = _counter_match.group(0) if _counter_match else ""
        current_modal_text = modal.inner_text()
        _text_meaningful = bool(current_modal_text.strip())
        _counter_stuck = (
            _page_num > 1
            and current_page_counter
            and current_page_counter == prev_page_counter
        )
        _text_stuck = (
            _page_num > 1
            and not current_page_counter
            and prev_modal_text
            and _text_meaningful
            and current_modal_text == prev_modal_text
        )
        if _counter_stuck or _text_stuck:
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
                btn_labels = [
                    b.inner_text().strip() or b.get_attribute("aria-label") or ""
                    for b in modal.query_selector_all("button")
                    if b.is_visible() and (b.inner_text().strip() or b.get_attribute("aria-label"))
                ]
                detail = f"silent validation block | buttons: {btn_labels[:8]} | page text: {text_snip} | fields: {field_summary}"
                if validation:
                    detail += f" | browser validation: {validation}"

            # LinkedIn sometimes opens an Education (or similar) edit sub-form
            # after clicking Next — it shares the same page counter so the stuck
            # check fires. Detect by "Save" + an "education" button, fill the
            # sub-form with Ollama, then click Save to dismiss and retry.
            _all_btns = [(b, (b.inner_text().strip() or b.get_attribute("aria-label") or "").lower())
                         for b in modal.query_selector_all("button") if b.is_visible()]
            _has_save_btn = any(t == "save" for _, t in _all_btns)
            _has_sub_btn  = any("education" in t or "work experience" in t for _, t in _all_btns)
            if _has_save_btn and _has_sub_btn:
                _sub_issues = fill_fields(modal, page, profile, phone, None, resume_path, _page_num + 1)
                if not _sub_issues:
                    _save_el = next((b for b, t in _all_btns if t == "save"), None)
                    if _save_el:
                        _save_el.click()
                        time.sleep(2)
                        prev_modal_text   = ""
                        prev_page_counter = ""
                        continue

            return "needs-review", f"stuck on form page {_page_num} — {detail}"
        prev_modal_text   = current_modal_text
        prev_page_counter = current_page_counter

        issues = fill_fields(modal, page, profile, phone, None, resume_path, _page_num + 1)
        if issues:
            return "needs-review", "Missing or invalid fields: " + "; ".join(issues)[:440]

        # ── Consent checkboxes ────────────────────────────────────────────────
        # LinkedIn sometimes adds a standalone privacy/consent checkbox that
        # form_fields doesn't detect (no aria-label, no <label for=...>).
        # Check any unchecked checkbox in the modal that isn't a job-alert switch.
        _SKIP_CB = ("alert", "follow", "notification", "subscribe")
        for _cb in modal.query_selector_all("input[type='checkbox'], [role='checkbox']"):
            if not _cb.is_visible():
                continue
            if not _cb.is_checked():
                _aria = (_cb.get_attribute("aria-label") or "").lower()
                if not any(kw in _aria for kw in _SKIP_CB):
                    try:
                        _cb.check()
                    except Exception:
                        try:
                            _cb.click(timeout=5000)
                        except Exception:
                            pass

        # CSS-hidden checkboxes (w=0/h=0, opacity:0) can't be clicked directly —
        # Playwright times out waiting for them to become visible.  For each one
        # find its associated <label for="…"> and click that instead.
        # Guard: only act when the surrounding container text signals a
        # privacy/consent/declaration context — avoids mis-clicking optional
        # toggles like LinkedIn's "mark as top choice" feature.
        _CONSENT_CTX = ("privacy", "consent", "declare", "declaration", "gdpr",
                        "terms", "conditions", "notice", "agree", "agreement",
                        "authorise", "authorize", "acknowledge")
        for _cb in modal.query_selector_all("input[type='checkbox']"):
            if _cb.is_visible():
                continue  # already handled by the visible-checkbox loop above
            if _cb.is_checked():
                continue
            _aria = (_cb.get_attribute("aria-label") or "").lower()
            if any(kw in _aria for kw in _SKIP_CB):
                continue
            _ctx = (_cb.evaluate(
                "e => { const c = e.closest('fieldset,.fb-dash-form-element,"
                ".jobs-easy-apply-form-element,[data-test-form-element],form')"
                " || e.parentElement; return c ? c.innerText.toLowerCase() : ''; }"
            ) or "")
            if not any(kw in _ctx for kw in _CONSENT_CTX):
                continue
            _cb_id = _cb.get_attribute("id")
            _lbl = (page.query_selector(f"label[for='{_cb_id}']") if _cb_id else None)
            if _lbl is None:
                _lbl = _cb.evaluate_handle("e => e.closest('label')").as_element()
            if _lbl and _lbl.is_visible():
                try:
                    _lbl.click(timeout=5000)
                except Exception:
                    pass

        # ── Advance / submit ──────────────────────────────────────────────────
        # Search the full page for the submit button: on LinkedIn's review page
        # it lives in a fixed footer outside the modal's DOM subtree.
        # Scroll to bottom first so a fixed footer is fully rendered.
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(0.3)
        submit_btn = page.query_selector(
            "button[aria-label='Submit application'], "
            "button[aria-label*='Submit'], "
            "button:has-text('Submit application'), "
            "button:has-text('Submit')"
        )
        next_btn = modal.query_selector(
            "button[aria-label='Continue to next step'], "
            "button[aria-label='Review your application'], "
            "button:has-text('Next'), "
            "button:has-text('Review')"
        )

        if submit_btn:
            submit_btn.scroll_into_view_if_needed()
            time.sleep(0.3)
            submit_btn.click()
            time.sleep(3)
            if visible(page, SUCCESS_SEL):
                return "applied", ""
            return "needs-review", "submit clicked without explicit submission confirmation"
        elif next_btn:
            prev_modal_text = modal.inner_text()  # snapshot after fill, before click
            next_btn.click()
            # Poll up to 5 s for a submit button that may appear after clicking
            # 'Review' (LinkedIn injects it dynamically on the final review page).
            for _ in range(5):
                time.sleep(1)
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                late_submit = page.query_selector(
                    "button[aria-label='Submit application'], "
                    "button[aria-label*='Submit'], "
                    "button:has-text('Submit application'), "
                    "button:has-text('Submit')"
                )
                if late_submit:
                    late_submit.scroll_into_view_if_needed()
                    time.sleep(0.3)
                    late_submit.click()
                    time.sleep(3)
                    if visible(page, SUCCESS_SEL):
                        return "applied", ""
                    return "needs-review", "submit clicked without explicit submission confirmation"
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
        result("needs-review",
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
            initial_status, initial_notes = application_status(page)
            if initial_status in ("applied", "archived"):
                result(initial_status, initial_notes)
            if initial_notes.startswith("session unavailable"):
                result("needs-review", initial_notes)

            if page.query_selector(
                "span:has-text('No longer accepting applications'), "
                "div:has-text('No longer accepting applications')"
            ):
                result("archived", "job no longer accepting applications")
            # ─────────────────────────────────────────────────────────────────

            try:
                easy_btn = page.wait_for_selector(
                    "button.jobs-apply-button:has-text('Easy Apply'), "
                    "button[aria-label*='Easy Apply'], "
                    "button:has-text('Easy Apply')",
                    timeout=10_000,
                )
            except Exception:
                easy_btn = None
            if not easy_btn:
                result("needs-review", "Easy Apply button not found on this job page")

            easy_btn.click()
            time.sleep(2)

            status, notes = handle_form(page, args.phone, profile, args.max_pages, resume_path)
            if status == "applied":
                page.goto(args.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                time.sleep(2.5)
                status, notes = application_status(page)
            result(status, notes)

        except Exception as e:
            result("needs-review", str(e)[:300])
        finally:
            browser.close()


if __name__ == "__main__":
    main()
