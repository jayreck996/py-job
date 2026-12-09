import base64
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

SCRIPTS = Path(__file__).resolve().parents[1] / '.github/scripts'
sys.path.insert(0, str(SCRIPTS))


def load(name):
    spec = importlib.util.spec_from_file_location('runner_' + name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {'APPLY_URL': 'https://example.test/apply', 'JOBS_CSV': 'jobs.csv'}):
        spec.loader.exec_module(module)
    return module


class RunnerTests(unittest.TestCase):
    def test_absent_button_cannot_confirm_application(self):
        runner = load('pending')
        for status in ['failed', 'needs-review', 'applied']:
            result = runner._classify_apply_result({'status': status, 'notes': 'Easy Apply button not found on this job page'})
            self.assertEqual(result['status'], 'needs-review')
            self.assertEqual(runner._apply_reason_code(result['status'], result['notes']), 'job_page_unconfirmed')
        for note in ['job unavailable — application cannot be confirmed', 'Page not found']:
            self.assertEqual(runner._classify_apply_result({'status': 'applied', 'notes': note})['status'], 'archived')
        self.assertEqual(runner._classify_apply_result({'status': 'failed', 'notes': 'HTTP 404: Page not found'})['status'], 'needs-review')
        self.assertEqual(runner._classify_apply_result({'status': 'applied', 'notes': 'confirmed: explicit LinkedIn application submitted status'})['status'], 'applied')
        self.assertEqual(runner._classify_apply_result({'status': 'failed', 'notes': 'job no longer accepting applications'})['status'], 'archived')

    def test_review_saves_unconfirmed_job_with_no_applied_date(self):
        r = load('pending')
        row = dict.fromkeys(r.FIELDNAMES, '')
        row.update(job_id='4496758789', status='needs-review', title='Test job', company='Test')
        with tempfile.TemporaryDirectory() as directory, patch.object(r, 'fetch_latest_jobs', return_value=[row]), \
             patch.object(r, 'load_resume_b64', return_value=''), patch.object(r, 'load_profile', return_value={}), \
             patch.object(r, 'apply_one', return_value=r._classify_apply_result({'status':'failed','notes':'Easy Apply button not found on this job page'})), \
             patch.object(r, 'append_pull_record'), patch.object(r, 'RUN_MODE', 'needs-review'), \
             patch.object(r, 'JOBS_CSV', Path(directory)/'jobs.csv'):
            r.main()
            with r.JOBS_CSV.open(newline='') as f: saved = list(csv.DictReader(f))
            self.assertEqual(saved[0]['status'], 'needs-review')
            self.assertEqual(saved[0]['applied_at'], '')

    def test_applied_check_archives_unavailable_job(self):
        r = load('apply')
        row = dict.fromkeys(r.FIELDNAMES, '')
        row.update(job_id='123', status='applied', applied_at='2026-12-09')
        with tempfile.TemporaryDirectory() as directory, patch.object(r, 'fetch_latest_jobs', return_value=[row]), \
             patch.object(r, 'check_one', return_value={'status':'needs-review','notes':'job unavailable — application cannot be confirmed'}), \
             patch.object(r, 'append_pull_record'), patch.object(r, 'JOBS_CSV', Path(directory)/'jobs.csv'):
            r.main()
            with r.JOBS_CSV.open(newline='') as f: saved = list(csv.DictReader(f))
            self.assertEqual(saved[0]['status'], 'archived')
            self.assertEqual(saved[0]['applied_at'], '')

    def test_applied_runner_fetch_and_save_schema(self):
        r = load('apply')
        row = dict.fromkeys(r.FIELDNAMES, '')
        row.update(job_id='123', status='applied')
        buf = io.StringIO();w = csv.DictWriter(buf, fieldnames=r.FIELDNAMES);w.writeheader();w.writerow(row)
        response = Mock();response.__enter__ = Mock(return_value=response);response.__exit__ = Mock(return_value=False)
        response.read.return_value=json.dumps({'content':base64.b64encode(buf.getvalue().encode()).decode()}).encode()
        with patch.object(r, 'XLS_PAT', 'test'), patch.object(r, 'XLS_REPO', 'test/XLS'), patch.object(r.urllib.request, 'urlopen', return_value=response):
            self.assertEqual(r.fetch_latest_jobs()[0]['job_id'], '123')
        with tempfile.TemporaryDirectory() as directory, patch.object(r,'JOBS_CSV',Path(directory)/'jobs.csv'):
            r.save_jobs({'123':row})
            with r.JOBS_CSV.open(newline='') as f: self.assertEqual(list(csv.DictReader(f))[0]['status'],'applied')


if __name__ == '__main__': unittest.main()
