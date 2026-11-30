ASSET LOG — py-job

INSTRUCTION FOR AI MODEL:

ALWAYS ADD NEW ASSET ENTRIES AT THE TOP, DIRECTLY BELOW THIS HEADER.

NEVER DELETE OR EDIT PREVIOUS ASSET ENTRIES.

REQUIRED FORMAT FOR EACH ASSET ENTRY:

## ASSET:py-job {YYYY-MM-DD HH:MM} → {CONTENT}

####### <!-- ANCHOR MARKER - ADD ALL NEW ASSET ENTRIES DIRECTLY BELOW THIS LINE, NEVER DELETE OR EDIT PREVIOUS ASSET ENTRIES-->
## ASSET:py-job 2026-11-30 → initial repo scaffold

Initial `py-job` repo created. Mirrors py-post's GitHub Actions + Mac mini listener pattern for LinkedIn job automation.

**Two-step pipeline:**
Step 1 (`scrape-jobs.yml`, daily 08:00 UTC) calls Mac mini `GET /scrape` → `scrape_linkedin_jobs.py` (Playwright, real Chrome session, Easy Apply filter, keyword: "service desk") → new jobs written to `XLS/PY-JOB/LINKEDIN/jobs.csv` with `status=pending`.
Step 2 (`apply-jobs.yml`, daily 09:00 UTC) reads pending rows → calls Mac mini `POST /apply` (up to 10/run) → `apply_linkedin_job.py` runs the Easy Apply multi-step form: phone from `PY_JOB_PHONE` secret, resume from `resume.pdf`, screening answers keyword-matched from `profile.yml`, Claude Haiku API for unusual free-text questions, `needs-review` if unanswerable. Status written back to CSV.

**Files:**
`.github/scripts/pipeline_config.py` — reads `YML/PY-JOB/LINKEDIN/YML.yml`, emits Actions outputs.
`.github/scripts/scrape_jobs.py` — calls scrape endpoint, writes/deduplicates CSV.
`.github/scripts/apply_jobs.py` — reads CSV, calls apply endpoint, updates statuses.
`.github/scripts/publish-changes.sh` — copied from py-post, retries push with rebase on conflict.
`mac-mini/listener.py` — HTTP listener (port 8788), two endpoints: `GET /scrape`, `POST /apply`.
`mac-mini/scrape_linkedin_jobs.py` — Playwright scraper for Easy Apply job listings.
`mac-mini/apply_linkedin_job.py` — Playwright Easy Apply form handler (all steps).
`mac-mini/profile.yml` — Jay's pre-answered screening questions.
`config/YML.yml` — pipeline config template; copy to `jayreck996/YML` at `PY-JOB/LINKEDIN/YML.yml`.

**Setup steps required before first run:**
1. Create GitHub repo `py-job` at `jayreck996/py-job`, push this directory.
2. Copy `config/YML.yml` to `jayreck996/YML` at path `PY-JOB/LINKEDIN/YML.yml`.
3. Add XLS path `PY-JOB/LINKEDIN/` in the `jayreck996/XLS` repo (or let the script create it on first run).
4. Add a formatted `resume.pdf` to `jayreck996/XLS` at `PY-JOB/LINKEDIN/resume.pdf`.
5. Set GitHub Secrets on `py-job`: `YML_PAT`, `XLS_PAT`, `PY_JOB_SCRAPE_URL`, `PY_JOB_APPLY_URL`, `PY_JOB_SHARED_SECRET`, `PY_JOB_PHONE`.
6. Deploy `mac-mini/` to Mac mini (e.g. `/opt/py-job/`), set up venv, run `pip install -r requirements.txt && playwright install chrome`.
7. Copy `linkedin_storage_state.json` from `py-asis` (same persisted session reused).
8. Copy `mac-mini/profile.yml`, review `screening_answers`, especially background check / drug test entries.
9. Set up Cloudflare Tunnel route for `py-job` listener on port 8788.
10. Install launchd plist from `com.py-job.listener.plist.template`, load it.
11. Add `LISTENER_SHARED_SECRET` (and optionally `ANTHROPIC_API_KEY`) to Mac mini `/opt/py-job/.env`.
