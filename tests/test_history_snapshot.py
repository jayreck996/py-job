import base64
import csv
import importlib.util
import io
import json
from pathlib import Path
import unittest
import urllib.error
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('history_snapshot', Path(__file__).resolve().parents[1] / '.github/scripts/history_snapshot.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class SnapshotTests(unittest.TestCase):
    def test_totals_are_current_statuses_and_deleted_is_cumulative(self):
        jobs = [{'status': s} for s in ['pending', 'pending', 'needs-review', 'applied', 'archived', 'failed']]
        row = h.snapshot(jobs, [{'deleted': '4'}], 'review', 'run-1', 2)
        self.assertEqual([row[k] for k in ['pending', 'reviewed', 'applied', 'archived', 'deleted']], [2, 1, 1, 1, 6])
        self.assertIsNone(h.snapshot(jobs, [row], 'review', 'run-1', 2))

    def test_retry_refetches_jobs_and_preserves_concurrent_deletion(self):
        puts = []
        history = [dict(timestamp='now', type='delete', pending=1, reviewed=0, applied=0, archived=0, deleted=3, event_id='delete-1')]
        def file(rows, fields):
            buf = io.StringIO(); writer = csv.DictWriter(buf, fieldnames=fields);writer.writeheader();writer.writerows(rows)
            return {'content': base64.b64encode(buf.getvalue().encode()).decode(), 'sha': str(len(puts))}
        def request(path, method='GET', body=None):
            if method == 'PUT':
                puts.append(body)
                if len(puts) == 1:
                    history[0]['deleted'] = 5
                    raise urllib.error.HTTPError('url', 409, 'conflict', {}, None)
                return {}
            if path == 'history':return file(history, h.FIELDS)
            return file([{'status': 'applied' if puts else 'pending'}], ['status'])
        h.record(request, 'jobs', 'history', 'applied', 'run-2')
        rows = list(csv.DictReader(io.StringIO(base64.b64decode(puts[-1]['content']).decode())))
        self.assertEqual(rows[-1]['deleted'], '5')
        self.assertEqual(rows[-1]['applied'], '1')
        self.assertEqual(rows[-1]['pending'], '0')
        self.assertEqual(len(rows), 2)

    def test_manual_and_auto_modes(self):
        for mode in ['manual', 'auto']:
            self.assertEqual(h.snapshot([], [], 'scrape', mode, mode=mode)['mode'], mode)
        with self.assertRaises(ValueError):
            h.snapshot([], [], 'scrape', 'invalid', mode='scheduled')

    def test_pipeline_stages_have_distinct_ids_and_inherit_mode(self):
        env = dict(HISTORY_TOKEN='test', JOBS_REPOSITORY='owner/XLS', JOBS_PATH='jobs.csv',
                   HISTORY_REPOSITORY='owner/CSV', HISTORY_PATH='CSV.csv',
                   GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1', SNAPSHOT_MODE='auto')
        calls = []
        with patch.dict(h.os.environ, env), patch.object(h, 'record', side_effect=lambda *a, **kw: calls.append((a, kw))):
            for kind in ['scrape', 'pending', 'review', 'applied']:
                with patch.dict(h.os.environ, {'SNAPSHOT_TYPE': kind}):
                    h.main()
        self.assertEqual(len({a[4] for a, kw in calls}), 4)
        self.assertTrue(all(kw['mode'] == 'auto' for a, kw in calls))

    def test_all_workflows_publish_jobs_before_snapshot(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        for name in ['scrape', 'pending', 'review', 'applied']:
            workflow = yaml.safe_load((root / f'.github/workflows/{name}.yml').read_text())
            steps = next(iter(workflow['jobs'].values()))['steps']
            publish = next(i for i, s in enumerate(steps) if s.get('name') == 'Publish updated jobs CSV')
            snap = next(i for i, s in enumerate(steps) if s.get('name') == 'Save job status snapshot')
            self.assertLess(publish, snap)
            self.assertEqual(steps[snap]['env']['SNAPSHOT_TYPE'], name)
            self.assertEqual(steps[snap]['env']['SNAPSHOT_MODE'], "${{ github.event_name == 'workflow_dispatch' && 'manual' || 'auto' }}")
            self.assertEqual(next(s for s in steps if s.get('id') == 'data_token')['with']['repositories'], 'XLS,CSV,LOG')


if __name__ == '__main__':unittest.main()
