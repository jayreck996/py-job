"""Unit tests for pull_log.py's direct-to-LOG commit path.

The pull-log relay used to live in the Worker; it now commits straight to the
LOG repo from pull_log.py. These tests cover the dedup-by-event_id and
run-start-truncation logic that moved out of the Worker, with the GitHub
contents API faked so no network or GitHub App credentials are needed.
"""

import base64
import io
import json
import os
import sys
import types
import unittest
import urllib.error
from pathlib import Path

# pull_log imports PyJWT at module load; stub it so the test needs no crypto deps.
sys.modules.setdefault("jwt", types.ModuleType("jwt"))
os.environ["PULL_APP_ID"] = "123"
os.environ["PULL_APP_PRIVATE_KEY"] = "test-key"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github" / "scripts"))

import pull_log  # noqa: E402


class FakeContents:
    """Minimal stand-in for the GitHub contents API used by _commit_record."""

    def __init__(self):
        self.content = None  # None => file absent (404)
        self.puts = 0

    def __call__(self, url, token, method="GET", body=None):
        if method == "GET":
            if self.content is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
            return {"sha": "sha", "content": base64.b64encode(self.content.encode()).decode()}
        self.puts += 1
        self.content = base64.b64decode(body["content"]).decode()
        return {"commit": {"sha": "commit"}}


class DirectCommitTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeContents()
        pull_log._github_json = self.gh
        pull_log._github_write_token = lambda: "token"

    def _events(self):
        return [json.loads(line) for line in self.gh.content.splitlines() if line.strip()]

    def _row(self, event, event_id):
        return {"event": event, "event_id": event_id, "workflow": "scrape", "run_id": "1"}

    def test_run_start_truncates_prior_content(self):
        self.gh.content = json.dumps({"event": "stale", "event_id": "old"}) + "\n"
        pull_log._commit_record(self._row("run-start", "a"))
        self.assertEqual([e["event"] for e in self._events()], ["run-start"])

    def test_events_append_in_order(self):
        pull_log._commit_record(self._row("run-start", "a"))
        pull_log._commit_record(self._row("scrape-job", "b"))
        self.assertEqual([e["event_id"] for e in self._events()], ["a", "b"])

    def test_duplicate_event_id_is_skipped(self):
        pull_log._commit_record(self._row("scrape-job", "b"))
        pull_log._commit_record(self._row("run-start", "a"))
        writes = self.gh.puts
        pull_log._commit_record(self._row("run-start", "a"))  # retry of same event
        self.assertEqual(self.gh.puts, writes)  # no extra write

    def test_missing_file_is_created(self):
        self.assertIsNone(self.gh.content)
        pull_log._commit_record(self._row("run-start", "a"))
        self.assertEqual(len(self._events()), 1)


if __name__ == "__main__":
    unittest.main()
