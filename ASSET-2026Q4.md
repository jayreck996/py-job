ASSET LOG — py-job

INSTRUCTION FOR AI MODEL:

ALWAYS ADD NEW ASSET ENTRIES AT THE TOP, DIRECTLY BELOW THIS HEADER.

NEVER DELETE OR EDIT PREVIOUS ASSET ENTRIES.

REQUIRED FORMAT FOR EACH ASSET ENTRY:

## ASSET:py-job {YYYY-MM-DD HH:MM} → {CONTENT}

####### <!-- ANCHOR MARKER - ADD ALL NEW ASSET ENTRIES DIRECTLY BELOW THIS LINE, NEVER DELETE OR EDIT PREVIOUS ASSET ENTRIES-->

## ASSET:py-job 2026-12-07 16:47 → Audit: needs-review gap analysis across the 13 stuck jobs

Audited why jobs stall at `needs-review` by pulling the live `XLS/PY-JOB/LINKEDIN/jobs.csv` and reading the recorded `notes` for all 13 needs-review rows against the current fill pipeline (`apply_linkedin_job.py`, `form_fields.py`, `ollama_answers.py`, `input_contract.py`). The CSV holds 51 jobs: 30 applied, 13 needs-review, 6 archived, 2 failed. No code or profile was changed; this entry records findings only.

Roughly half of the needs-review queue is not a pipeline gap but genuinely unapplyable work that is currently miscategorised. Manpower Singapore (4495267861) and GTN Solutions (4489047306) report "job unavailable"; Hays (4494147568) reports "no longer accepting applications"; BearWithMe Apparel (4496758789) has no Easy Apply button (external ATS); UltraTalent (4494771883) failed on a 30s `page.goto` navigation timeout; Sharon AI (4496246380) recorded "modal closed without success confirmation", which is ambiguous and may already be submitted. These six cannot be driven to applied and should be reclassified to `archived`/`failed` (or re-checked for Sharon AI) so the needs-review queue reflects only recoverable jobs.

The dominant fixable gap blocks both DXC roles (4498508241, 4489100624) and is the most common structural failure. LinkedIn renders "How many years of experience with X?" as a plain `<input type="text" maxlength="20">`, not `type="number"`. In `input_contract.py` (`describe`, ~line 443), `expected_format='number'` is only set for native number/range inputs, salary-expectation questions, explicit "numeric figure/number only" phrasing, or a numeric `inputmode` — none of which these experience questions match. As a result `ollama_answers.py` offers Ollama the full preset bank (including the long free-text blurbs) rather than the numeric-only bank, and Ollama answers "years of Azure experience" with a ~170-character cloud-architecture description. The DXC Azure note shows this directly: "Microsoft Azure?* | Invalid input | 173/20 | 173 of 20 characters", which overflows the 20-character cap, triggers browser validation, and freezes the form as a silent validation block. Detecting "how many years"/"years of experience" phrasing as `expected_format='number'` would restrict candidates to numeric presets and structurally prevent the overflow.

The second gap is required consent/declaration controls. Eurofins (4445665785) is stuck on a required "You declare that you have read and agree to the privacy notice — I consent" checkbox. The checkbox logic in `form_fields.py` only ticks a box when the resolved answer is yes/true/agree/checked/accept, and `profile.yml` has no preset that maps to agreeing to a privacy notice, so a required consent box stays empty and the page blocks. A small set of consent presets (privacy notice, terms, data-processing, honesty declaration → agree) would clear a class of blockers that recurs across employers.

The third gap is open-ended free-text where the preset model has no answer and there is no live Claude fallback in the current `select_answer` path. 360Dialog (4496785100) asks "[Do not use AI for this] - Have you ever been promoted or won any awards? Please describe"; Abano Healthcare (4481299454) presents a block of health/injury declaration questions; Datacom Endpoint (4492259836) mixes an answerable NZ-PR yes/no with "Could you share some examples…". These become "missing configured value" and stop. They need either tailored free-text presets (a generic achievements paragraph; health declarations defaulting to No/None) or a reinstated Claude free-text fallback — noting one prompt explicitly forbids AI use, which may warrant leaving it for manual review regardless.

The remaining case is structural fragility: Datacom Service Delivery Manager (4490990016) failed with "Form kept changing; review newly revealed fields", meaning the 4-iteration rescan loop in `fill_fields` never stabilised against conditional fields revealing further fields. This is inherent to adaptive forms and is a low-yield target compared to the first two gaps.

Recommended remediation order by return: (1) numeric detection for years-of-experience text inputs (unsticks both DXC jobs and prevents the most common overflow going forward); (2) consent/declaration presets in `profile.yml` (unsticks Eurofins); (3) free-text strategy — tailored presets or a Claude fallback for behavioural/health prompts; (4) reclassify the six closed/removed/timeout jobs out of needs-review. None implemented in this audit.

## ASSET:py-job 2026-12-06 16:18 → Field contract pushed and Mac mini prepared for manual review

Pushed commit `75bf0be` to `main` with the shared field JSON contract, Ollama selection validation, Python field handling, and Worker persistence for browser validation messages. The Pages deployment for this commit completed successfully in run [47602207529](https://github.com/jayreck996/py-job/actions/runs/47602207529). Deployed Worker version `51d91abc-13ab-4a8d-9f62-cb589092dd49`.

Synced `apply_linkedin_job.py`, `field_contract.py`, `form_fields.py`, and `ollama_answers.py` to the Mac mini, preserving its pre-existing profile-JSON handoff change in `listener.py`/`apply_linkedin_job.py`. Restarted `com.py-job.linkedin-listener`; it is running on port 8789, and an unauthenticated `/apply` request returned HTTP 401 as expected. The Python files compiled on the Mac mini.

Canceled review run [47601735039](https://github.com/jayreck996/py-job/actions/runs/47601735039). GitHub cancellation alone left its Mac mini child running, so stopped that specific process for job `4481299454`; its task record ended as `needs-review` with no notes. Whether LinkedIn had already accepted that application was not independently verified; check its status before retrying it to avoid a duplicate submission.

No new review run or application was started for verification. The dashboard is ready for a manual review dispatch with the pushed code. `local_dashboard.py` and `mac-mini/profile.yml` edits remain local and were excluded from this push.

## ASSET:py-job 2026-12-06 16:09 → PULL.log chronological sort control

Added a sort toggle to the PULL.log tab. It defaults to oldest-to-newest and switches to newest-to-oldest; the chosen order applies to both the run/job segments and events within each segment, including after refresh. Entries with missing or invalid timestamps remain at the end. The sort state is held in the page session and resets to oldest-first after a full reload.

Local UI change only; it has not been pushed or deployed. No browser interaction test was run.

## ASSET:py-job 2026-12-06 16:07 → Asset audit: live polling path and LinkedIn field contract

Audited the recent polling and LinkedIn application notes. The older 10:43 entry below describes the earlier design where Actions published a completed-run log and the Worker used a Durable Object for live display. Later entries superseded it: Actions polls the Mac mini task about every 10 seconds, reports each event to the Worker, and the Worker commits each event to `LOG/PY-JOB/PULL.log`. The dashboard reads the committed log through the Worker on its refresh interval. The 11:26 entry records the direct GitHub read path, and the 11:50 entry verifies per-event commits. The 12:19 entry is the latest dashboard presentation: expandable log segments grouped by job and run. Historical entries are retained per this file's append-only rule.

Current local, not-yet-pushed field-handling work standardizes browser controls as JSON field records (`schema_version`, stable `field_id`, `type`, `question`, `required`, `options`, and `constraints`). Ollama receives that field object with the flattened preset bank and must return JSON containing the matching field ID, preset key, exact available choice (when choices exist), review flag, and reason. Python rejects mismatched field IDs, unavailable options, missing/conflicting preset answers, and free-text preset values that violate supported type/HTML constraints.

The field path covers text, textarea, email, telephone, numeric/range, date/time variants, URL, color, select/autocomplete, radio, and checkbox controls. Resume/file upload, hidden controls, and action buttons remain on dedicated browser-handling paths; password and unknown controls are not guessed. Native browser validity and visible validation messages are captured. Stuck-page handling now captures the current page's fields before returning, and the Worker/dashboard surface validation text in pull-log diagnostics.

Static verification passed: Python compilation, Worker JavaScript syntax check, and `git diff --check`. No form tests or live application attempts were run for this change. The implementation has not been pushed, deployed to the Worker/Pages, or synchronized to the Mac mini; the field behavior remains unverified against live LinkedIn forms. This entry documents the audited current state and does not change the earlier historical entries.

## ASSET:py-job 2026-12-06 12:19 → Polling log segmented per job

Expanded the polling endpoint to return the complete current-run JSONL file and changed the dashboard to create one expandable raw-text segment per job, with run-level entries in a separate segment. Job summaries use the title and company fields added to pending/review/applied-check events. This keeps task-poll, start, completion, and result events visible together for every job instead of limiting the display to the latest 100 entries.

## ASSET:py-job 2026-12-06 12:05 → Polling panel exposes raw segmented event log

Changed the dashboard polling panel to group raw JSONL entries by workflow and run instead of rendering bespoke cards per event. Each run segment can be expanded, keeps the exact log text, and remains open across the 3-second refresh. The Worker now returns the latest raw JSONL lines alongside parsed records. Pending and applied/check poll events also include job title and company, while the Worker accepts those fields and scrape error types for future records.

## ASSET:py-job 2026-12-06 11:50 → Scrape polling-log commits verified end to end

Investigated failing scrape runs. First failure was Cloudflare error 1010 because the Python Worker reporter used its default `Python-urllib` User-Agent; set it to `py-job-actions/1.0`. The next run confirmed per-entry commits worked, then failed publishing the separate `LOG.log`: the Actions runner had also modified a local `PULL.log`, so the publish helper could not rebase after the Worker advanced LOG. Updated `pull_log.py` to stop writing a local duplicate when live reporting is configured.

Scrape run [47578969087](https://github.com/jayreck996/py-job/actions/runs/47578969087) completed successfully. Verified three separate LOG commits for that run: `run-start`, `scrape-start`, and `scrape-result`. The separate `LOG.log` publish step also succeeded. The Worker now commits each event to GitHub and the dashboard reads that committed file through the Worker; no local temporary PULL.log is produced on the live path.

## ASSET:py-job 2026-12-06 11:26 → Dashboard reads the committed PULL.log directly

Following the user's direction to avoid a temporary log, changed `GET /api/pull-log` to read `LOG/PY-JOB/PULL.log` from GitHub through the Worker. Each poll event is already committed by the Worker as it arrives, so the dashboard's existing 3-second refresh reads the same committed file. The Actions runner mints a fresh GitHub App installation token scoped to LOG Contents write and refreshes it before expiry during long runs. The Worker no longer writes poll entries to the Durable Object; the old binding remains deployed but is unused by the polling-log routes.

Pushed as `ea92976`; Worker version `348024b2-b853-4eb1-aad8-b87d2c8a3cd5` is deployed. This supersedes the prior plan to read the dashboard stream from Durable Object storage. No live scrape or apply run was started solely to test per-entry GitHub commits; the next normal workflow run will exercise the write and read-through path.

## ASSET:py-job 2026-12-06 11:23 → Worker commits every polling entry to GitHub

Changed the live polling-log path so each event is committed immediately to `LOG/PY-JOB/PULL.log` by the Cloudflare Worker. The Actions runner sends the event and a short-lived GitHub App installation token scoped to `LOG` Contents write; the Worker reads the current file SHA, appends the JSONL row (or resets the file for `run-start`), and commits the updated file. Event IDs make retries idempotent. Removed the end-of-run PULL.log publisher to prevent it overwriting the per-entry commits. The Worker also stores the current run in its Durable Object for dashboard reads every 3 seconds.

The runner now mints and refreshes its own LOG-only installation token during long runs because GitHub installation tokens expire after one hour. Changes were pushed as `75cc8d7` and `db2e277`; Worker version `6fe5991f-62e2-4deb-a899-50301323647d` is deployed. Pages run [47576585106](https://github.com/jayreck996/py-job/actions/runs/47576585106) succeeded. The protected report endpoint was checked without credentials and returned HTTP 401. A full event-to-GitHub-commit run has not yet been triggered after deployment; the next normal workflow run will exercise it.

## ASSET:py-job 2026-12-06 10:43 → Polling log live-update path audited

The pending workflow submits an asynchronous apply task to the Mac mini listener, then polls its task endpoint every 10 seconds. It appends each state change (and a periodic heartbeat) to `LOG/PY-JOB/PULL.log` in the GitHub Actions runner; the workflow publishes that file to the LOG repository at the end of the run. The Mac mini does not push the log to GitHub Actions.

There are two separate log paths. For live display, the running GitHub Actions runner sends each poll event directly to the Cloudflare Worker about every 10 seconds; the Worker validates and stores it in a SQLite-backed Durable Object, and the signed-in dashboard fetches those events every 3 seconds. The dashboard does not wait for a GitHub commit. Separately, the Action accumulates the same events in `LOG/PY-JOB/PULL.log` and commits that file to the LOG repository once at workflow completion as the durable history. This avoids creating a GitHub commit for every poll. The Worker remains part of the dashboard for OAuth and private data/API access; only the live-log cache uses the Durable Object.

Commit `b4d8151` is pushed to `main` and was fast-forwarded on the Mac mini. Pages run [47571578801](https://github.com/jayreck996/py-job/actions/runs/47571578801) initially failed with a generic Pages service error after artifact upload; rerunning it succeeded. Live page inspection confirmed the polling panel and 3-second refresh. The Worker was deployed from the Mac mini as version `216774e0-8ced-4eb7-86c4-5d578ec16f59`, with the `PULL_LOG` Durable Object binding. An unauthenticated POST to `/api/pull-log/report` returned HTTP 401, confirming the route is active and protected. End-to-end delivery of an authenticated event to the dashboard remains to be confirmed by the next real workflow run; no scrape/apply workflow was triggered solely for verification.

## ASSET:py-job 2026-12-05 18:35 → Application field handling and confirmed profile answers deployed

Fixed false applied results by requiring visible submission confirmation and checking the posting again after submission. Removed assumptions that a missing modal or Easy Apply button proves success. Verification timeouts and script errors return needs-review. Unconfirmed results clear applied_at.

Live inspection of FindCore job 4489344690 and Harrington Starr job 4496338036 found single-page forms with selected uploaded CVs and empty required telephone inputs using generated IDs. Added form_fields.py to identify controls through labels, accessibility attributes, input types, title and autocomplete clues. Existing uploaded CV selections are preserved. Required values use configured answers, native validity and inline errors are checked, and unresolved questions record their options for review. Removed arbitrary first-option and NA fallbacks and generated screening answers. Corrected invalid YAML structure in profile.yml that had caused profile loading to fall back to an empty dictionary.

Extended handling to accessible custom dropdowns, radio buttons and checkboxes, with bounded rescanning for conditional fields and change/blur notifications. Added optional comma-separated job_ids input to review.yml for targeted retries. Repeated work/education sections and unfamiliar custom widgets still require further coverage. Matching accuracy across live applications has not been measured.

Verification on the Mac mini passed all 23 tests, including Chrome fixtures for phone filling, CV selection, dropdown/radio answers, validation, custom dropdowns and conditional fields. Targeted review run https://github.com/jayreck996/py-job/actions/runs/47470483765 retried the two jobs with configured contact details. Both final records remained needs-review with “submission not confirmed: no explicit applied status”. Application-history verification remains outstanding before another retry.

Used CVs in md-repo/jay to add identity and education answers and update the current role to HR Systems & AI Intern. User confirmed LinkedIn URL https://www.linkedin.com/in/jayreck/ and immediate availability; both are now configured. Other conflicting CV details, country-specific authorization, sponsorship and skill-specific experience require confirmation.

Code and profile changes were pushed and synchronized to the Mac mini through commit 1004b44. Field-control changes include cdf72df; targeted review support is a5fbed5. The local schedule-summary UI changes remain uncommitted and undeployed.


## ASSET:py-job 2026-12-04 → local_dashboard.py upgraded to full worker replica

`local_dashboard.py` previously served only the two read-only feeds (`/api/jobs`, `/api/logs`) and returned 404 for all other worker endpoints. The file was rewritten to replicate every endpoint the Cloudflare Worker exposes, using the signed-in `gh` CLI as the auth layer instead of OAuth sessions.

New endpoints added: `GET /api/workflows?workflow=` (last 5 runs for a given workflow), `GET /api/workflow-run?run_id=` (single run status for polling), `POST /api/workflows/dispatch` (triggers a `workflow_dispatch` event on the target workflow with `ref=main`), `POST /api/jobs/delete` (reads the jobs CSV, removes selected `job_id` rows using Python's `csv` module for correct quoted-field handling, and PUTs the updated file back via the GitHub Contents API with up to 5 conflict retries).

`/api/jobs` and `/api/logs` now also return `sha` alongside `text` to match the worker response shape exactly.

A single `_gh(path, method, body)` helper replaces the old `_gh_text` function; it passes JSON bodies via `--input -` on stdin. `do_POST` was added alongside the existing `do_GET`. Verified: `/api/session` returns `authenticated: true`, `/api/workflows?workflow=scrape.yml` returns 5 runs. Workflow dispatch and job delete were not exercised during this session. Start with `python3 local_dashboard.py`.

## ASSET:py-job 2026-12-04 → OAuth sign-in repaired and private dashboard verified

The dashboard returned `?auth=failed` because the py-job GitHub App had no OAuth client secret. Created an OAuth client secret and uploaded it to the Cloudflare py-job Worker as encrypted `GITHUB_CLIENT_SECRET`. Removed the temporary local transfer file after upload.

Opened the Worker login route and verified successful return to the dashboard with a signed-in session. The page loaded 51 jobs and private scrape/write logs. This verifies OAuth callback and authenticated XLS/LOG reads. Dashboard deletion and workflow dispatch were not exercised during this verification. OAuth credentials are separate from the Actions App private keys used to mint installation tokens.



## ASSET:py-job 2026-12-04 → Remaining workflow PAT migration deployed

Expanded the py-job App installation to YML. The four pipeline workflows now use an installation token with Contents read permission for YML, alongside the previously migrated XLS/LOG tokens. Removed YML_PAT from Actions secrets. The final secret-name audit found an unused PDF_PAT entry still present. Production changes were committed and pushed to main as `27783a4`.

**Verification:** Minted installation tokens using each repository's App key. Verified py-job read access to YML. Verified py-post read access and temporary branch creation/deletion in YML, JSON, JSONL, PROTO, IMG and PDF. Deleted the temporary branches and revoked verification tokens. Workflow diffs passed whitespace checks. Full application workflows have not been executed after this cutover.

**Credential status:** App IDs remain in Actions variable `DATA_APP_ID`; private keys remain in encrypted Actions secret `DATA_APP_PRIVATE_KEY`. Removing PAT secret entries does not revoke the underlying personal tokens. Generated App PEM files remain in Windows Downloads. Worker OAuth configuration is managed separately.



## ASSET:py-job 2026-12-04 → Production GitHub App installation token migration

The scrape, pending, review, and applied workflows now mint installation tokens scoped to XLS and LOG with Contents write permission. PDF is public and its checkout uses the workflow GitHub token. Removed the XLS_PAT and LOG_PAT repository secret entries. Production cutover committed and pushed to main as `e736502`.

Each repository has its own GitHub App ID in the Actions variable `DATA_APP_ID` and its App private key in encrypted Actions secret `DATA_APP_PRIVATE_KEY`. The workflows use the pinned `actions/create-github-app-token` v2 action. The temporary rollout gate and PAT fallback were removed during cutover.

**Verification:** Successfully minted each App's installation token and read the main branch of its target data repositories. Created and deleted a temporary branch reference in each target repository to verify write access without changing data files. Revoked the verification tokens afterward. GitHub secret-name checks confirmed that neither py-job nor py-post retains XLS_PAT or LOG_PAT. Workflow diffs passed whitespace checks. Full application workflows have not been executed after cutover.

**Credential scope and remaining items:** Removing repository secret entries does not revoke the underlying personal access token, which may still support other repositories. Generated App key PEM files remain in Windows Downloads. The Worker OAuth client secret and account sign-in configuration are separate from this Actions installation-token migration.

## ASSET:py-job 2026-12-04 → GitHub App OAuth dashboard proxy

Created a dedicated GitHub App for `py-job` and installed it only on `py-job`, `XLS`, and `LOG`, with Contents read/write and Actions read/write permissions. Added a Cloudflare Worker OAuth proxy (`worker/src/index.js`) with KV-backed, expiring sessions. The dashboard now fetches private jobs/log CSVs, deletes selected jobs, and lists/dispatches the allowlisted workflows through the Worker; its browser storage contains only an opaque session ID. `deploy-pages.yml` no longer copies private CSVs into the public Pages artifact and deploys on pushes to `main`.

**Deployment status:** The Worker and KV namespace are deployed. OAuth is not operational until the GitHub App client secret is created and stored in the Cloudflare Worker as the encrypted `GITHUB_CLIENT_SECRET`; Browser MCP was unavailable while attempting that step. Do not put the secret in this repository or chat. Scheduled backend workflows still use their existing GitHub Actions secrets; this change removes private CSV copies from Pages, not those workflow credentials.

## ASSET:py-job 2026-12-03 → Token exposure audit + env-to-GitHub context

**Token exposure (LOG_PAT / XLS_PAT in GitHub Pages):**
`deploy-pages.yml` uses `sed -i` to substitute real PAT values directly into `docs/index.html` before uploading the Pages artifact. The substituted HTML is served publicly at `jayreck996.github.io/py-job/` — anyone viewing page source sees the literal token values in the JS `Authorization: Bearer …` headers (lines ~524 and ~650 of `index.html`). Both `LOG_PAT` and `XLS_PAT` are affected. Tokens should be treated as compromised; revoke and regenerate via GitHub Settings → Developer settings → Personal access tokens, then update repo secrets. Fix: replace client-side PAT injection with a server-side proxy (e.g. Cloudflare Worker) so tokens never reach the browser.

**env-to-GitHub — why it fails and how to unblock:**
There are two separate env stores; they update through different paths and cannot be committed via git.
- `mac-mini/.env` (`LISTENER_SHARED_SECRET`, `ANTHROPIC_API_KEY`) — gitignored by design. Must be edited directly on the Mac mini via SSH: `ssh macmini` → `ssh.toigroup.co.nz`, user `jayreck`, path `~/Documents/GitHub/py-job/mac-mini/.env`.
- GitHub Actions secrets (`XLS_PAT`, `LOG_PAT`, `YML_PAT`, `PY_JOB_PHONE`, `PY_JOB_APPLY_URL`, `PY_JOB_SHARED_SECRET`, `CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET`) — set via `gh secret set SECRET_NAME --repo jayreck996/py-job --body "value"` or GitHub web UI. Cannot be updated through git commits.

**LOG.log run coverage (Dec 3):**
All 9 `pending.yml` runs have entries. Review run #47019530345 (02:25Z) has no entry because the run itself failed — `publish-changes.sh` hit a rebase conflict pushing to XLS (a concurrent run had pushed between checkout and push). Review run #47020805459 was cancelled. Entry at `01:53:45Z` shows `type=pending` but was actually the first review run (#47015263945) — ran before the `RUN_MODE` fix was pulled to Mac mini. Entry `00:51:20Z` shows `0,0,0` legitimately — no pending jobs remained when that run executed.
## ASSET:py-job 2026-12-03 14:53 → Stuck-page detection, log snapshot fix, unlimited cap, minlength, table sort

**Stuck-page detection (`mac-mini/apply_linkedin_job.py`):**
`handle_form` now snapshots modal inner text before each Next click and compares it on the following iteration. If the page didn't advance, returns `needs-review` immediately with validation detail instead of exhausting all pages. Diagnostic runs confirmed all stuck jobs are blocked on form page 1 (Contact Information) — silent validation, no readable error text (LinkedIn uses hashed CSS module class names). Page text dump in notes identifies the city/location field as the likely blocker (explicitly blanked in `profile.yml` to avoid autocomplete hang; if required the form silently rejects the page).

**Log column semantics (`pending.py`, `apply.py`):**
All three log columns now write a post-run CSV snapshot (not deltas). `pending` is zeroed for `needs-review` and `applied` runs. Run `type` now reflects `RUN_MODE` correctly (`needs-review` vs `pending`).

**Apply cap lifted (`pending.yml`, `review.yml`):**
`APPLY_CAP=0` hardcoded in both workflows — processes all matching jobs per run. `applied.yml` was already unlimited.

**`minlength` support:** Required text fields with no keyword match now use `profile.summary` as fallback when `minlength > 2`. Keyword-matched answers also padded if too short, truncated to `maxlength` if set.

**Table sort (`docs/index.html`):** Default sort changed to `applied_at ?? scraped_at` (latest update first). Clicking Scraped/Applied column headers still sorts by those fields individually.

**Review run results:** 7 applied (FindCore, Harrington Starr, Manpower Singapore, Ampstek, Propel, Prime Strategies Group, Robert Half), 18 still needs-review — all stuck on Contact Information page 1.

**Commits:** `dd48add`, `440451a`, `6d00a0b`, `93cee2b`, `40cbd2c`, `82d10a0`, `c661f4f`, `f508da8`, `3d9fcb9`
## ASSET:py-job 2026-12-02 09:00 → Dashboard overhaul, log schema migration, pipeline hardening

**Dashboard (docs/index.html):**
- Scraped column shows date + time (`fmtDate` → `fmtDateTime`)
- Scrape log table: added Found column (total jobs scraped from LinkedIn, separate from New)
- Refresh button moved to first position, icon-only
- All buttons pill-style (`border-radius: 20px`)
- Bulk-delete checkboxes on main jobs table: two-stage confirm (4s auto-revert), fire-and-forget GitHub Contents API PUT with rebase-on-conflict retry (up to 4 attempts)
- Confirm state added to all workflow trigger buttons (Scrape, Apply pending, Applied) — first click shows "Confirm?", second click executes
- Refresh button now disabled while any workflow button is spinning
- Polling pinned to specific GitHub Actions run ID via `_discoverRunId` — prevents drift when multiple runs exist for the same workflow

**Log schema (LOG_FIELDS):**
- Added `found` as sixth column: `["run","type","pending","flagged","applied","found"]`
- `_remap_old_row(r, existing_fields)` migrates history on schema mismatch — branches on `"run" in existing_fields` to handle near-new vs very-old schema without wiping rows
- Log history recovered twice from git commits after accidental `p.unlink()` wipes during schema migration

**Pending log math fix:**
- `pending.py` was logging `len(to_apply)` (input list incl. skipped jobs); now logs `applied + flagged` so Pending = Flagged + Applied always holds

**publish-changes.sh:**
- Removed bail-out when upstream changed same files; now always attempts rebase
- 5-attempt retry loop with exponential back-off; exits only on history divergence or rebase conflict

**applied.yml:** Added missing `py-job-write` concurrency group (prevents applied running concurrently with scrape/pending)

**scrape_jobs.py:** Added 3-attempt retry with 15/30/60s back-off on HTTP 502/503/429 and network errors

**Mac mini — LinkedIn post-filter (UK/Singapore):**
- LinkedIn `f_WT=2` parameter doesn't filter server-side; added post-filter in `scrape_linkedin_jobs.py`
- Safe guard: only drops job when `(on-site)` or `(hybrid)` marker is present in location string; plain-format locations (no marker) are kept

**Mac mini — SSH & deployment:**
- SSH credentials found at `md-repo/ssh/MIGHT/ASSET-2026Q4.md` — `ssh macmini` via Cloudflare toigroup tunnel (`ssh.toigroup.co.nz`)
- All Mac mini changes deployed via SSH `git pull` during session

**Infrastructure fix — duplicate Cloudflare tunnel:**
- Duplicate `com.cloudflared.py-job.plist` created accidentally (pre-existing `com.py-job.linkedin-tunnel.plist` already managed the tunnel). Two cloudflared processes fighting over the same tunnel ID caused persistent 502s across all scrape runs (08:05–08:52 UTC). Removed duplicate; single process restored.
- Current 502s: LinkedIn 429 rate-limit from repeated test scrapes — temporary, unblocks after ~30 min

**Commits:** `2c84ec6`, `2751388`, `b001e80`, `b61a3ee`
## ASSET:py-job 2026-12-02 04:12 → Check run: 10 confirmed applied, 0 requeued

`check.yml` dispatched manually. Checked 10 applied jobs via `/check` endpoint — all 10 confirmed as legitimate applications, 0 downgraded to needs-review/pending.

## ASSET:py-job 2026-12-02 04:02 → Pending run: 4 applied, 5 needs-review (9 jobs remaining)

Second pending dispatch of the session. 9 pending jobs remaining after earlier run. Results: 4 applied (GTN Solutions, Ignite Talent Group, Inter Island Group, Stefanini), 5 needs-review (silent timeouts).

## ASSET:py-job 2026-12-02 03:25 → Pending run: 2 applied, 8 needs-review

First pending dispatch. 19 pending jobs, cap 10. Results: 2 applied (Nextech Group, Harvey Nash), 8 needs-review. Excis Compliance failed due to known CSS selector apostrophe bug (`input[type='radio'][value='Bachelor's Degree']`). 7 silent timeouts.

## ASSET:py-job 2026-12-02 03:00 → XLS direct fetch, standalone dispatch workflows, local-config.js, docs/jobs.csv retired

**Dashboard — XLS direct fetch:**
Dashboard now fetches `jobs.csv` directly from `jayreck996/XLS` via GitHub Contents API using `XLS_PAT` injected at Pages deploy time (same pattern as `LOG_PAT`). `fetchJobsCSV()` fallback to `docs/jobs.csv` removed — API only. `docs/jobs.csv` deleted from repo; "Publish docs/jobs.csv" steps removed from both pending and check jobs in `run-jobs.yml`.

**Standalone dispatch workflows:**
Four new dispatch-only workflows added alongside `run-jobs.yml` (which remains the daily cron):
- `scrape.yml` — runs `scrape_jobs.py` only
- `pending.yml` — runs `pending.py` only
- `check.yml` — runs `apply.py` only
- `deploy-pages.yml` — injects secrets and deploys GitHub Pages

**Local dev credentials (`local-config.js`):**
`docs/local-config.js` (gitignored) sets `window._LOCAL_LOG_PAT` and `window._LOCAL_XLS_PAT` before the main script loads. Constants fall back: `const LOG_PAT = window._LOCAL_LOG_PAT || '__LOG_PAT_PLACEHOLDER__'`. `docs/local-config.example.js` committed as template. Allows localhost:8080 to fetch from both private repos without deployment.

**GitHub Pages source:** Switched from "Deploy from branch" to "GitHub Actions" via `gh api --method PUT repos/jayreck996/py-job/pages -f build_type=workflow`.
## ASSET:py-job 2026-12-02 → Dashboard LOG_PAT injected via GitHub Actions Pages deploy

Removed the GitHub PAT from the client-side gate. The dashboard `docs/index.html` now contains the literal string `__LOG_PAT_PLACEHOLDER__` in source. A new `pages` job (`needs: check`) in `run-jobs.yml` runs `sed -i` to substitute `${{ secrets.LOG_PAT }}` before deploying via `actions/upload-pages-artifact` + `actions/deploy-pages`. The token only exists in the deployed GitHub Pages artifact — not in git history, not in localStorage.

Gate simplified to email-only (PAT field removed). Locally (localhost:8080) the placeholder is never substituted so log tables show "No runs yet", which is acceptable.

Workflow permissions expanded: `pages: write` and `id-token: write` added at the workflow level alongside `contents: write`.

**Next action:** In py-job repo Settings → Pages, change Source from "Deploy from a branch" to **GitHub Actions** to enable `actions/deploy-pages`.

## ASSET:py-job 2026-12-02 02:10 → Pipeline consolidated to run-jobs.yml + private LOG repo

**Workflow consolidation:**
Four separate workflow files (`scrape-jobs.yml`, `pending.yml`, `apply.yml`, `write-jobs.yml`) retired and replaced with a single `run-jobs.yml` with three sequential jobs using `needs:`: `read` → `pending` → `check`. Single daily cron at 08:00 UTC. Each job checks out the YML, XLS, and LOG repos independently.

**Private LOG repo:**
Created `jayreck996/LOG` with path `PY-JOB/LINKEDIN/LOG.log`. Unified CSV schema: `run_at,job,type,applied,flagged,confirmed,requeued,found,new`. Each script appends its relevant columns and leaves others blank. `scrape_jobs.py` fills `found`/`new`; `pending.py` fills `applied`/`flagged`; `apply.py` fills `confirmed`/`requeued`. `LOG_PAT` secret added to py-job repo for checkout and GitHub Contents API access.

**Dashboard log tables:**
Two run-history tables added above the stats cards in `docs/index.html`: Scrape Runs (Run / Found / New) and Write Runs (Run / Type / ✓ / ✗). Capped at 10 most recent rows each. Coloured numbers: green = positive outcome, yellow = flagged/requeued, muted = zero.

**Config changes (YML.yml):**
`max_results: 0` (unlimited scrape, was 50); `apply_cap_per_run: 10`.

**First full run (2026-12-02T02:10Z):**
`scrape` → 65 found, 29 new. `pending` → 2 applied, 8 flagged. `check` → 10 confirmed, 0 requeued. LOG.log populated with 3 rows.
## ASSET:py-job 2026-12-01 08:10 → LinkedIn account temporarily restricted, verification completed

LinkedIn account was temporarily restricted mid-session, likely triggered by the combination of check runs and the pending run (6 jobs attempted in quick succession). User completed the LinkedIn identity verification manually via browser.

**Next actions required:**
1. Re-save LinkedIn session on Mac mini — verification likely invalidated the existing `linkedin_storage_state.json`. SSH in and run `python3 login_linkedin.py` to capture a fresh session.
2. Trigger `apply.yml` to re-check the 6 `needs-review` jobs that were false positives downgraded by the failed pending run (46599122065).
3. If check passes clean, trigger `pending.yml` to retry the 6 original false positives (Kami, FindCore, Harrington Starr, Sharon AI, Hexaware, Stefanini).
## ASSET:py-job 2026-12-01 07:35 → Three-script split, false-positive check, 13 jobs restored to applied

**Architecture changes (this session):**

1. `apply_jobs.py` split into three scripts with hardcoded run modes:
   - `pending.py` (`RUN_MODE="pending"`) — daily bot retry queue
   - `review.py` (`RUN_MODE="needs-review"`) — manual retry of flagged jobs
   - `apply.py` — check mode: calls `/check` endpoint on Mac mini to verify applied status
   Three matching workflows: `pending.yml` (daily cron 09:00 UTC + dispatch), `review.yml` (dispatch only), `apply.yml` (dispatch only).

2. `failed` status eliminated from CSV. All `failed` returns from Mac mini coerced to `needs-review` in `pending.py`/`review.py`. Dashboard Flagged card counts both `needs-review` and `failed` rows.

3. False-positive detection pipeline added:
   - `mac-mini/check_applied.py` — Playwright script visiting each applied job page
   - Logic: session expired → `needs-review`; Easy Apply button still active → `pending` (false positive); no Easy Apply button → `applied` (confirmed: LinkedIn removes button after submission)
   - `mac-mini/listener.py` — new `/check` POST endpoint added alongside `/apply`
   - `apply.py` (GH Actions) — calls `/check`, HTTP errors default to `pending` (not `applied`) to prevent false confirmations

4. Dashboard improvements: dark/light mode toggle with localStorage persistence (light default), cell truncation on all table cells, stat card order: Total → Pending → Flagged → Applied.

**Run results (this session):**
- apply-check run (46598852778): 13/13 confirmed applied — new "no Easy Apply = applied" logic working end-to-end
- pending run (46599122065): 6 false-positive pending jobs → all returned "Easy Apply button not found" → moved to needs-review. Possible account lockout — needs LinkedIn session check on Mac mini.

**Manual CSV fix:**
- 13 jobs downgraded to `pending` by a previous check run (old fallback logic) were manually restored to `applied` in both XLS and py-job repos (commits 334205b, 865c42b). The 6 confirmed false positives (Kami, FindCore, Harrington Starr, Sharon AI, Hexaware, Stefanini) remain `pending`.

**Known bugs (open):**
- CSS selector crash: `input[type='radio'][value='Bachelor's Degree']` — quote in answer value breaks `query_selector`. Affects SISL Global (4495292963). Needs CSS.escape or quote-stripping before selector construction.
- LinkedIn account may be locked/session expired — all 6 pending jobs returned "Easy Apply button not found" in latest run. Re-login via Chrome Remote Desktop required before next pending run.
## ASSET:py-job 2026-12-01 05:50 → Datacom form fixes, run_mode dispatch, GitHub Pages dashboard

**Bugs fixed this session (commits 85974c6 → 297ce0c):**

1. `select_option` infinite hang — the keyword `"right to work | legal right to work": "Yes"` matched the Datacom full-sentence SELECT label before the more specific `"right to work in australia"` key was checked. Playwright's `select_option(label="Yes")` retried forever waiting for a "Yes" option that doesn't exist, stacking across 20 form iterations to reach the 300s listener kill. Fix: moved `"right to work in australia"` above `"right to work"` in `profile.yml` and capped all `select_option` calls at `timeout=5000`.

2. City autocomplete Claude fallback — the Datacom Functional Consultant form has an `'Enter city or location'` autocomplete field (accessed only via `aria-labelledby`, not `label[for]`) that the Field Engineer form lacks. With no keyword match the bot fell through to Claude which returned "Auckland", triggering LinkedIn's async dropdown. Fix: added `"city or location | enter city": ""` to `prefill` so the bot explicitly skips the field.

3. Form AJAX not settling — after clicking Next, the bot's `STEP_PAUSE_S=1.5s` sleep fires at the top of the next iteration, leaving only 1.5s between click and DOM re-read. LinkedIn's form AJAX takes ~2–3s to transition pages; at 1.5s the DOM still shows the previous page content and the bot loops. Fix: added `time.sleep(2)` immediately after `next_btn.click()` (total transition wait now 3.5s).

**Pipeline changes:**
- `apply_cap_per_run: 0` in `YML.yml` (unlimited); `apply_jobs.py` treats `APPLY_CAP ≤ 0` as "process all".
- `workflow_dispatch` now exposes a `run_mode` input (`pending` | `needs-review`). Cron defaults to `pending`. `needs-review` retries flagged jobs without manual CSV resets.
- GitHub Pages dashboard live at `https://jayreck996.github.io/py-job/` — `docs/index.html` parses `docs/jobs.csv` directly in JS (dark theme, status badge filter cards, sortable columns). `apply-jobs.yml` copies `jobs.csv` → `docs/` and commits after each run.

**Run results (run 46583777008, 43 pending, unlimited cap):**
- `applied` × 9, `needs-review` × 33, `failed` × 1
- No TIMEOUTs, no 524 cascades
- 1 failed: CSS selector parse error on a radio button value containing a quote character — minor bug in `query_selector(f"input[type='radio'][value='{answer_val}']")` when answer contains `'`; unblocks separately
- Total applied to date: 19 jobs
## ASSET:py-job 2026-12-01 02:38 → apply-jobs end-to-end verified: dialog selector fix

**Bug fixed:** LinkedIn's Easy Apply modal uses a native `<dialog>` HTML element (not `div[role='dialog']` or `.artdeco-modal`). All prior Playwright selectors returned 0 results even though the modal was visually open. Debug script confirmed `tag=DIALOG` with no `role` attribute. Fix: added `dialog` as the first entry in `MODAL_SEL` in `mac-mini/apply_linkedin_job.py` (commit 7cdb220).

**Test run results (run 46561786509, 10 jobs):**
- `applied` × 4: Ampstek Service Desk, Kami Customer Support Specialist, Tribe Group Technical Contact Centre Rep, Tribe Group Systems Administrator
- `needs-review` × 6: forms with unanswerable text questions (correct — modal was detected, pages navigated, flagged when Claude API not configured)
- 64 jobs remain `pending` for daily runs

**Pipeline status:** both `scrape-jobs` and `apply-jobs` workflows are fully operational. Daily schedule: scrape at 08:00 UTC, apply at 09:00 UTC.

## ASSET:py-job 2026-12-01 14:30 → Remote access to Mac mini via Chrome Remote Desktop

Chrome Remote Desktop is now set up on the Mac mini (shows Online), as the route for remote re-login with `mac-mini/login_linkedin.py` when the LinkedIn session expires. This replaces the ARD/VNC attempt in the 2026-11-30 entry. A connection from another device, including screen permissions, is not yet verified. Setup details: `md-repo/crd/could/ASSET-2026Q4.md`.

Open: `apply-jobs` remains scheduled daily at 09:00 UTC and has not yet run against real jobs.

## ASSET:py-job 2026-12-01 14:10 → Pipeline unblocked: Cloudflare 1010, LinkedIn re-login, scraper rewrite

The two blockers from the 2026-11-30 entry are resolved and the scrape workflow now runs end to end (run 46550522319: 24 jobs scraped and published to the XLS repo). That entry's Cloudflare diagnosis was wrong. Error 1010 is Cloudflare's browser-signature block, which fires on the default `Python-urllib` User-Agent, so no Access service token was needed. `scrape_jobs.py` and `apply_jobs.py` now send `User-Agent: py-job-actions/1.0` via a shared `_auth_headers()` helper, with optional `CF-Access-Client-Id` / `CF-Access-Client-Secret` headers used only when the `CF_ACCESS_CLIENT_ID` / `CF_ACCESS_CLIENT_SECRET` secrets are set (30f51a9). `publish-changes.sh` now skips target files that do not exist, so an empty scrape no longer fails the run (9fcb2e8).

LinkedIn: `login_linkedin.py` was added to `mac-mini/` so py-job saves its own `linkedin_storage_state.json` instead of depending on py-asis (156293b); login was done at the Mac mini's screen and the new `li_at` cookie is valid until 2027-12-01. Even with a valid session the scraper returned 0 jobs, because LinkedIn's new `/jobs/search-results` page ignores free-text `?location=` values and silently falls back to a default area. `scrape_linkedin_jobs.py` now passes a numeric `geoId` (default 105490917, New Zealand), reads job ids from each card's `componentkey="job-card-component-ref-<id>"` attribute, skips cards already marked Applied, and reports an expired session clearly (48e0c48). `.gitignore` now covers `mac-mini/.env`, the storage state files, the logs and `__pycache__/`.

Open items: the daily `apply-jobs` run (09:00 UTC) will now submit up to 10 real Easy Apply applications using `profile.yml`, a path that has not yet run against real jobs. The Screen Recording (TCC) permission for remote screen access to the Mac mini is still ungranted. `ISSUE-2026Q4.md` was deleted at the user's request and the deletion is not committed.

## ASSET:py-job 2026-11-30 11:00 → Mac mini deployment + pipeline blockers

Mac mini fully deployed. Two outstanding blockers prevent the pipeline from running.

**Deployed and working:**
- Listener running on port 8789 (`~/Documents/GitHub/py-job/mac-mini/`) via launchd `com.py-job.linkedin-listener.plist`.
- Cloudflare Tunnel active: `py-job.toigroup.co.nz` → `127.0.0.1:8789` (tunnel ID `71775e11-a549-4588-acda-fc1e6974e321`) via launchd `com.py-job.linkedin-tunnel.plist`.
- Resume PDF committed to `jayreck996/PDF` at `PY-JOB/LINKEDIN/resume.pdf` (Jay_Reck_CV_Helpdesk, email `md.repo.jay@gmail.com`).
- `profile.yml` deployed with email `md.repo.jay@gmail.com`, phone passed via `PY_JOB_PHONE` secret.
- venv created with Homebrew Python 3.14 (`xattr -r -d com.apple.quarantine` applied to fix launchd PermissionError).
- Port corrected from 8788 → 8789 (8788 is py-asis).

**Blocker 1 — Cloudflare Access 403:**
Scrape workflow returns HTTP 403 (`error code: 1010`) from Cloudflare Access on `py-job.toigroup.co.nz`. py-asis uses `CF-Access-Client-Id` / `CF-Access-Client-Secret` headers. py-job has no Access bypass policy or service token configured yet.
Fix: add a Cloudflare Access service token for `py-job.toigroup.co.nz` and add `CF-Access-Client-Id` / `CF-Access-Client-Secret` headers to `scrape_jobs.py` and `apply_jobs.py` (mirror py-asis pattern).

**Blocker 2 — LinkedIn session expired:**
`linkedin_storage_state.json` (copied from py-asis) has an expired session — Playwright navigates to the sign-up page. Needs re-login via `login_linkedin.py` (py-asis), which requires a visible Chrome window on the Mac mini.
Fix attempted: ARD/Remote Management activated via `kickstart`, TightVNC installed on Windows, SSH tunnel established. Blocked by macOS Sequoia 15.6 TCC Screen Recording permission — VNC connects but shows a black screen. TCC database at `/Library/Application Support/com.apple.TCC/TCC.db` is read-only even with sudo (SIP protected). Requires physical access to System Settings → Privacy & Security → Screen Recording to enable ARD Agent, or MDM profile.

**Next actions:**
1. Grant Screen Recording to ARD Agent (physical Mac mini access or MDM) → re-login LinkedIn → copy `linkedin_storage_state.json` to `mac-mini/`.
2. Configure Cloudflare Access service token for `py-job.toigroup.co.nz` → add CF-Access headers to workflow scripts.
3. Re-run `scrape-jobs` workflow to validate end-to-end.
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

## ASSET:py-job 2026-12-03 → GitHub token exposure response and local dashboard

The public Pages deployment had embedded `LOG_PAT` and `XLS_PAT` in `docs/index.html`. The token injection step was removed from `.github/workflows/deploy-pages.yml` and the dashboard redeployed (commit `3b6adc7`). The live page now serves placeholders, and the workflow no longer references either token. Both old token values were recovered from the pre-fix Pages artifacts and submitted to GitHub's credential revocation endpoint. Subsequent read-only checks against the GitHub API returned 401 for both. The replacement key from `Downloads/jayreck996.txt` was set as both repository Actions secrets. Read access to the LOG log and XLS jobs CSV and workflow listing was verified. Replacement write permissions were not tested. Usage of the old tokens before revocation remains unknown.

For local development, `docs/local-config.js` contained local browser credentials and the dashboard used direct authenticated GitHub API calls. The existing port 8080 server was a generic Python static server exposing the docs directory. It was stopped and replaced with `local_dashboard.py`, bound to loopback. This serves the dashboard without `local-config.js` and proxies read-only jobs and log requests through the signed-in GitHub CLI. Windows checks verified 51 job rows, 38 log rows, and a 404 response for `/local-config.js`. The local proxy does not implement dashboard writes or workflow dispatch. Start it from this repository with `python3 local_dashboard.py`.
