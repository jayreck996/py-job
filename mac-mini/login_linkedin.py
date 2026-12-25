#!/usr/bin/env python3
"""
Interactive LinkedIn login for the py-job Mac mini listener.

Usage:
    python3 login_linkedin.py           # login and save session
    python3 login_linkedin.py --check   # inspect current session, no browser
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

HERE          = Path(__file__).resolve().parent
STORAGE_STATE = HERE / "linkedin_storage_state.json"

ENV_REPO      = 'jayreck996/ENV'
ENV_PATH      = 'PY-JOB/LINKEDIN/ENV.env'
AGE_PUBKEY    = 'age1me82ae69tpjzh7z5rrk22vlzj50jg5q0d4vd3nnpd2fvc56zd5us53kn5f'
KEEP_BACKUPS  = 2


# ── helpers ───────────────────────────────────────────────────────────────────

def _sops_bin() -> str:
    return os.environ.get('SOPS_BIN', str(Path.home() / '.local/bin/sops'))


def _load_env_token() -> str:
    env_file = HERE / '.env'
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith('ENV_GITHUB_TOKEN='):
                return line.split('=', 1)[1].strip()
    return os.environ.get('ENV_GITHUB_TOKEN', '')


def _gh_headers(token: str) -> dict:
    return {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'py-job-login',
    }


def _sops_decrypt(content: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix='.env', delete=False) as f:
        f.write(content)
        tmp = f.name
    try:
        result = subprocess.run(
            [_sops_bin(), '--decrypt', tmp],
            capture_output=True, text=True, timeout=15, env=os.environ,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[-400:])
        return result.stdout
    finally:
        Path(tmp).unlink(missing_ok=True)


def _sops_encrypt(plaintext: str) -> bytes:
    with tempfile.NamedTemporaryFile(suffix='.env', delete=False, mode='w') as f:
        f.write(plaintext)
        tmp = f.name
    try:
        result = subprocess.run(
            [_sops_bin(), '--encrypt', '--age', AGE_PUBKEY,
             '--input-type', 'dotenv', '--output-type', 'dotenv', tmp],
            capture_output=True, text=True, timeout=15, env=os.environ,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[-400:])
        return result.stdout.encode()
    finally:
        Path(tmp).unlink(missing_ok=True)


# ── feature 1: session health check ──────────────────────────────────────────

def check_session() -> None:
    if not STORAGE_STATE.exists():
        print("No session file found — run login_linkedin.py to create one.")
        sys.exit(1)

    with open(STORAGE_STATE) as f:
        state = json.load(f)

    cookies = {c['name']: c for c in state.get('cookies', [])}
    now     = time.time()
    mtime   = datetime.fromtimestamp(STORAGE_STATE.stat().st_mtime)

    print(f"Session file:  {STORAGE_STATE.name}")
    print(f"Last modified: {mtime.strftime('%Y-%m-%d %H:%M')}")
    print(f"Total cookies: {len(state.get('cookies', []))}")
    print()

    li_at = cookies.get('li_at')
    if not li_at:
        print("li_at:   MISSING — session is invalid, re-login required")
        sys.exit(1)

    exp   = li_at.get('expires', -1)
    if exp < 0:
        print("li_at:   no expiry (session cookie) — OK")
    else:
        hours = (exp - now) / 3600
        if hours < 0:
            print(f"li_at:   EXPIRED {abs(hours):.0f}h ago — re-login required")
            sys.exit(1)
        elif hours < 24 * 7:
            print(f"li_at:   expires in {hours:.0f}h — renew soon")
        else:
            print(f"li_at:   expires in {hours:.0f}h ({hours / 24:.0f} days) — OK")

    for name in ('bcookie', 'lidc'):
        status = 'present' if name in cookies else 'MISSING'
        print(f"{name}:{'':>{8 - len(name)}}{status}")


# ── feature 2: backup pruning ─────────────────────────────────────────────────

def prune_backups() -> None:
    baks = sorted(HERE.glob('linkedin_storage_state.json.bak.*'))
    for old in baks[:-KEEP_BACKUPS]:
        old.unlink()
        print(f"Removed old backup: {old.name}")


# ── feature 3: one-way ENV repo backup ───────────────────────────────────────

def push_session_to_env(session_json: str) -> None:
    token = _load_env_token()
    if not token:
        print("ENV_GITHUB_TOKEN not set in .env — skipping ENV repo backup.")
        return

    print("Pushing session to ENV repo as cold backup…")
    url = f'https://api.github.com/repos/{ENV_REPO}/contents/{ENV_PATH}'
    req = urllib.request.Request(url, headers=_gh_headers(token))
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read())
    enc, sha = base64.b64decode(data['content']), data['sha']

    plaintext = _sops_decrypt(enc)
    session_oneline = json.dumps(json.loads(session_json), separators=(',', ':'))
    lines, replaced = [], False
    for line in plaintext.splitlines():
        if line.startswith('LINKEDIN_STATE='):
            lines.append(f'LINKEDIN_STATE={session_oneline}')
            replaced = True
        else:
            lines.append(line)
    if not replaced:
        lines.append(f'LINKEDIN_STATE={session_oneline}')
    new_plaintext = '\n'.join(lines) + '\n'

    new_enc = _sops_encrypt(new_plaintext)
    payload = json.dumps({
        'message': 'chore(linkedin): refresh LINKEDIN_STATE from Mac mini login',
        'content': base64.b64encode(new_enc).decode(),
        'sha': sha,
    }).encode()
    headers = {**_gh_headers(token), 'Content-Type': 'application/json'}
    req2 = urllib.request.Request(url, data=payload, method='PUT', headers=headers)
    with urllib.request.urlopen(req2, timeout=15) as resp:
        resp.read()
    print("ENV repo backup updated.")


# ── main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    if '--check' in sys.argv:
        check_session()
        return

    if STORAGE_STATE.exists():
        # channel="chrome" uses real installed Google Chrome — Playwright's
        # bundled Chromium carries automation markers that trip LinkedIn's
        # "this browser may not be secure" block before login runs.
        backup = HERE / f"linkedin_storage_state.json.bak.{int(time.time())}"
        shutil.copy2(STORAGE_STATE, backup)
        print(f"Existing session backed up to {backup.name}")
        prune_backups()

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        context = browser.new_context()
        page    = context.new_page()
        page.goto("https://www.linkedin.com/login")
        print("Log into LinkedIn in the window that just opened.")
        print("Once you're on your feed/home page, come back here and press Enter.")
        input()
        context.storage_state(path=str(STORAGE_STATE))
        browser.close()

    print(f"Saved session to {STORAGE_STATE}")
    print("This file holds live LinkedIn session cookies — gitignored, "
          "never commit or copy off this machine.")

    try:
        push_session_to_env(STORAGE_STATE.read_text())
    except Exception as exc:
        print(f"ENV push failed (non-fatal): {exc}")


if __name__ == "__main__":
    main()
