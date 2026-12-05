import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mac-mini'))
from application_tasks import ApplicationTasks


class TaskTests(unittest.TestCase):
    def test_duplicate_submission_and_persisted_result(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ApplicationTasks(directory)
            started = threading.Event()
            finish = threading.Event()
            def execute():
                started.set()
                finish.wait(5)
                return {'status': 'applied', 'notes': 'confirmed'}
            first = store.submit('123', 'run:123', execute)
            self.assertTrue(started.wait(2))
            duplicate = store.submit('123', 'another-run:123', execute)
            self.assertEqual(first['task_id'], duplicate['task_id'])
            finish.set()
            for _ in range(100):
                result = store.get(first['task_id'])
                if result['state'] == 'completed':
                    break
                time.sleep(.01)
            self.assertEqual(result['result']['status'], 'applied')
            restored = ApplicationTasks(directory)
            self.assertEqual(restored.submit('123', 'run:123', execute)['task_id'], first['task_id'])

    def test_restart_flags_unfinished_task(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'test.json').write_text(
                '{"task_id":"test","job_id":"1","request_key":"r","state":"running"}')
            store = ApplicationTasks(directory)
            self.assertEqual(store.get('test')['result']['status'], 'needs-review')
