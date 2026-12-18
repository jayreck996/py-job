"""Durable application results with idempotent, serialized background execution."""
import json
import threading
import traceback
import uuid
from pathlib import Path


class ApplicationTasks:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.tasks = {}
        for path in self.directory.glob('*.json'):
            task = json.loads(path.read_text())
            if task['state'] in ('queued', 'running'):
                task.update(state='completed', result={
                    'status': 'needs-review',
                    'notes': 'Listener restarted during task; verify application before retrying'})
                self._save(task)
            self.tasks[task['task_id']] = task

    def _save(self, task):
        path = self.directory / (task['task_id'] + '.json')
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(task))
        temporary.replace(path)

    def get(self, task_id):
        with self.lock:
            task = self.tasks.get(task_id)
            return dict(task) if task else None

    def submit(self, job_id, request_key, execute):
        with self.lock:
            for task in self.tasks.values():
                if task['job_id'] == job_id and (
                    task['state'] in ('queued', 'running') or task['request_key'] == request_key):
                    return dict(task)
            task = dict(task_id=uuid.uuid4().hex, job_id=job_id,
                        request_key=request_key, state='queued')
            self._save(task)
            self.tasks[task['task_id']] = task
            threading.Thread(target=self._run, args=(task, execute), daemon=True).start()
            return dict(task)

    def _run(self, task, execute):
        with self.lock:
            task['state'] = 'running'
            self._save(task)
        try:
            result = execute()
            if not isinstance(result, dict) or result.get('status') not in ('applied', 'needs-review', 'archived'):
                raise ValueError('Invalid application result')
        except Exception as error:
            result = dict(status='needs-review', notes='Background task failed: ' + type(error).__name__ + '\n' + traceback.format_exc())
        with self.lock:
            task.update(state='completed', result=result)
            self._save(task)
