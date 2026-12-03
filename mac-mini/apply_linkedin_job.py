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
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
STORAGE_STATE = HERE / "linkedin_storage_state.json"
PROFILE_FILE  = HERE / "profile.yml"

NAV_TIMEOUT_MS  = 30_000
STEP_PAUSE_S    = 1.5


def result(status: str, notes: str = "") -> None:
    print(json.dumps({"status": status, "notes": notes}))
    sys.exit(0)


def load_profile() -> dict:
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
    return [w for w in alias.strip().lower().split() if w not in _STOP_WORDS and len(w) > 2]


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
    label_words = set(_alias_words(label))
    for section in ("prefill", "screening_answers"):
        for keyword, answer in profile.get(section, {}).items():
            for alias in keyword.split("|"):
                words = _alias_words(alias)
                if words and all(w in label_words for w in words):
                    return str(answer)
    return None


def claude_answer(question: str, profile: dict) -> str | None:
    """Ask Claude Haiku for a short professional answer. Returns None on any failure."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return None
    summary = profile.get("summary", "IT support and full-stack development background")
    payload = json.dumps({
        "model":      "claude-haiku-4-5-20251001",
        "max_tokens": 120,
        "messages": [{
            "role":    "user",
            "content": (
                f"Answer this LinkedIn Easy Apply screening question in 1-2 sentences. "
                f"Be concise and professional.\n\n"
                f"Question: {question}\n\n"
                f"Background: {summary}"
            ),
        }],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=payload,
        headers={
            "x-api-key":         api_key,
            "anthropic-version": "2023-06-01",
            "content-type":      "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
            return data["content"][0]["text"].strip()
    except Exception as e:
        print(f"Claude API fallback failed: {e}", file=sys.stderr)
        return None


def answer_text_input(label: str, profile: dict) -> str | None:
    """Try keyword match, then Claude, return None if neither works.
    Returns "" for fields explicitly set to blank (optional fields to skip).
    """
    ans = keyword_match(label, profile)
    if ans is not None:   # "" means "leave blank, don't block"
        return ans
    return claude_answer(label, profile)


def _is_required(inp, page) -> bool:
    """Return True if the input is marked required by LinkedIn."""
    if inp.get_attribute("required") or inp.get_attribute("aria-required") == "true":
        return True
    inp_id = inp.get_attribute("id") or ""
    if inp_id:
        label_el = page.query_selector(f"label[for='{inp_id}']")
        if label_el and "*" in (label_el.inner_text() or ""):
            return True
    return False


MODAL_SEL = (
    "dialog, "
    "[data-test-modal-id='easy-apply-modal'], "
    ".jobs-easy-apply-modal, "
    "div[role='dialog'][aria-labelledby*='easy-apply']"
)
SUCCESS_SEL = (
    "dialog:has-text('Application submitted'), "
    "dialog:has-text('Your application was sent'), "
    ".artdeco-inline-feedback--success, "
    "h3:has-text('Application submitted'), "
    "[data-test-modal-id='easy-apply-success-modal'], "
    "div:has-text('Your application was sent')"
)


def _autocomplete_words(profile: dict) -> set:
    """Build the set of trigger words for autocomplete fields from profile.yml."""
    words = set()
    for alias_group in profile.get("autocomplete", []):
        for alias in str(alias_group).split("|"):
            words.update(_alias_words(alias))
    return words


def _fill_with_autocomplete(inp, value: str, page, autocomplete_kw: set) -> None:
    """Fill a text input; if its label matches an autocomplete field defined in
    profile.yml, type character-by-character and pick the first suggestion."""
    inp_id   = inp.get_attribute("id") or ""
    label_el = page.query_selector(f"label[for='{inp_id}']") if inp_id else None
    label    = (label_el.inner_text() if label_el else inp.get_attribute("aria-label") or "").lower()
    is_autocomplete = bool(set(_alias_words(label)) & autocomplete_kw)

    inp.fill("")
    if is_autocomplete:
        inp.type(value, delay=60)
        time.sleep(1.2)
        # accept first autocomplete suggestion if a dropdown appeared
        suggestion = page.query_selector(
            "[role='option'], [role='listbox'] li, .basic-typeahead__selectable"
        )
        if suggestion:
            suggestion.click()
        else:
            page.keyboard.press("ArrowDown")
            time.sleep(0.3)
            page.keyboard.press("Enter")
    else:
        inp.fill(value)
    time.sleep(0.3)


def handle_form(page, phone: str, profile: dict, max_pages: int = 6) -> tuple[str, str]:
    """
    Iterates through Easy Apply form pages, filling fields, until submission
    or a hard stop. Returns (status, notes) where status is one of
    "applied", "needs-review", or "failed".
    """
    modal_ever_seen    = False
    prev_modal_text    = ""
    autocomplete_kw    = _autocomplete_words(profile)

    for _page_num in range(max_pages):
        time.sleep(STEP_PAUSE_S)

        # Success indicators
        if page.query_selector(SUCCESS_SEL):
            return "applied", ""

        # Modal must still be open
        modal = page.query_selector(MODAL_SEL)
        if not modal:
            if modal_ever_seen:
                if page.query_selector(SUCCESS_SEL):
                    return "applied", ""
                return "needs-review", "modal closed without success confirmation"
            else:
                return "failed", "modal never opened — Easy Apply button didn't work"

        modal_ever_seen = True

        # ── Stuck-page detection ──────────────────────────────────────────────
        # Compare pre-fill modal text to previous iteration; if unchanged, Next
        # didn't advance the form (blocked by a validation error we can't satisfy).
        current_modal_text = modal.inner_text()
        if prev_modal_text and current_modal_text == prev_modal_text:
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
            if err_msgs:
                detail = "; ".join(err_msgs)
            else:
                # dump visible page text to show which fields are on the stuck page
                text_snip = " | ".join(
                    t.strip() for t in (prev_modal_text or "").splitlines() if t.strip()
                )[:600]
                detail = f"silent validation block | page text: {text_snip}"
            return "needs-review", f"stuck on form page {_page_num} — {detail}"
        prev_modal_text = current_modal_text

        # ── Phone ────────────────────────────────────────────────────────────
        phone_input = modal.query_selector(
            "input[id*='phoneNumber'], input[name*='phoneNumber']"
        )
        if phone_input and not phone_input.input_value() and phone:
            phone_input.fill(phone)
            time.sleep(0.4)

        # ── Radio / checkbox groups ───────────────────────────────────────────
        for fieldset in modal.query_selector_all("fieldset"):
            # Resume selection step — click the first radio label to pick the uploaded resume
            if fieldset.query_selector("[componentkey='easyApplyUploadedResumeRef']"):
                label = fieldset.query_selector("label")
                if label:
                    label.click()
                    time.sleep(0.5)
                continue
            legend = fieldset.query_selector("legend")
            question_text = legend.inner_text().strip() if legend else ""
            if not question_text:
                first_radio = fieldset.query_selector("input[type='radio'][aria-label]")
                question_text = first_radio.get_attribute("aria-label") or "" if first_radio else ""
            if not question_text:
                continue
            radios = fieldset.query_selector_all("input[type='radio']")
            already_checked = any(r.is_checked() for r in radios)
            if already_checked:
                continue
            answer_val = keyword_match(question_text, profile)
            if answer_val:
                av_words = _word_set(answer_val)
                target = None
                for lbl in fieldset.query_selector_all("label"):
                    if av_words and av_words <= _word_set(lbl.inner_text()):
                        target = lbl
                        break
                if target:
                    target.click()
                    time.sleep(0.3)
                    continue
            # no keyword match and nothing checked — click the first label to unblock
            first_label = fieldset.query_selector("label")
            if first_label:
                first_label.click()
                time.sleep(0.3)

        # ── Dropdowns ─────────────────────────────────────────────────────────
        for select in modal.query_selector_all("select"):
            sel_id    = select.get_attribute("id") or ""
            label_el  = (page.query_selector(f"label[for='{sel_id}']") if sel_id else None)
            q_text    = label_el.inner_text().strip() if label_el else ""
            answer_val = keyword_match(q_text, profile) if q_text else None
            current_val = select.input_value()
            if answer_val:
                try:
                    select.select_option(label=answer_val, timeout=5000)
                except Exception:
                    try:
                        select.select_option(value=answer_val.lower(), timeout=5000)
                    except Exception:
                        pass
                time.sleep(0.3)
            elif not current_val:
                # required dropdown with no keyword match — pick first non-empty option
                options = select.query_selector_all("option")
                for opt in options:
                    val = opt.get_attribute("value") or ""
                    if val and val != "Select an option":
                        select.select_option(value=val, timeout=3000)
                        time.sleep(0.3)
                        break

        # ── Text inputs / textareas ───────────────────────────────────────────
        for inp in modal.query_selector_all(
            "input[type='text']:not([id*='phone']):not([id*='Phone']), textarea"
        ):
            if inp.input_value():
                continue
            inp_id   = inp.get_attribute("id") or ""
            label_el = (page.query_selector(f"label[for='{inp_id}']") if inp_id else None)
            q_text   = label_el.inner_text().strip() if label_el else ""
            if not q_text:
                q_text = (inp.get_attribute("aria-label") or
                          inp.get_attribute("placeholder") or "")
            if not q_text:
                continue
            answer = answer_text_input(q_text, profile)
            minlen = int(inp.get_attribute("minlength") or 0)
            if answer is None:
                if _is_required(inp, page):
                    fallback = "NA" if minlen <= 2 else (profile.get("summary") or "NA")
                    if len(fallback) < minlen:
                        fallback = (fallback + " " + (profile.get("summary") or ""))[:minlen]
                    inp.fill(fallback)
                    time.sleep(0.3)
                # optional and unanswerable — leave blank
            elif answer:
                fill_val = answer if len(answer) >= minlen else answer + " " + (profile.get("summary") or "")
                fill_val = fill_val[:int(inp.get_attribute("maxlength") or len(fill_val))]
                _fill_with_autocomplete(inp, fill_val, page, autocomplete_kw)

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
            if page.query_selector(SUCCESS_SEL):
                return "applied", ""
            if not page.query_selector("[data-test-modal-id='easy-apply-modal']"):
                return "applied", ""
            return "needs-review", "modal still open after submit"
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
            if page.query_selector(
                "button[aria-label*='Applied'], "
                ".jobs-s-apply__application-link, "
                "span.artdeco-inline-feedback--success"
            ):
                result("applied", "already applied per LinkedIn status badge")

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

            status, notes = handle_form(page, args.phone, profile, args.max_pages)
            result(status, notes)

        except Exception as e:
            result("failed", str(e)[:300])
        finally:
            browser.close()


if __name__ == "__main__":
    main()
