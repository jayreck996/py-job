"""Append current job totals to CSV with optimistic concurrency and event deduplication."""
import base64
import csv
import io
import json
import os
import urllib.request
import urllib.error
from datetime import datetime, timezone

FIELDS = ['timestamp', 'type', 'pending', 'reviewed', 'applied', 'archived', 'deleted', 'event_id', 'mode']


def snapshot(jobs, history, kind, event_id, deleted=0, mode="manual"):
    if mode not in ("manual", "auto", "unknown"):
        raise ValueError("Invalid invocation mode.")
    if any(r.get('event_id') == event_id for r in history):
        return None
    counts = {k: 0 for k in ['pending', 'reviewed', 'applied', 'archived']}
    for job in jobs:
        status = job.get('status', '')
        status = 'reviewed' if status == 'needs-review' else status
        if status in counts:
            counts[status] += 1
    return {'timestamp': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'type': kind, **counts,
            'deleted': max([int(r.get('deleted') or 0) for r in history] or [0]) + deleted,
            'event_id': event_id, 'mode': mode}


def record(request, jobs_endpoint, history_endpoint, kind, event_id, deleted=0, mode="manual"):
    for _ in range(5):
        # Read history before jobs: a concurrent history update invalidates our SHA.
        history_file = request(history_endpoint)
        reader = csv.DictReader(io.StringIO(base64.b64decode(history_file['content']).decode('utf-8-sig')))
        if reader.fieldnames not in (FIELDS, FIELDS[:-1]):
            raise ValueError('Unexpected snapshot CSV columns.')
        history = [{**row, "mode": row.get("mode") or "unknown"} for row in reader]
        jobs_file = request(jobs_endpoint)
        jobs = list(csv.DictReader(io.StringIO(base64.b64decode(jobs_file['content']).decode('utf-8-sig'))))
        row = snapshot(jobs, history, kind, event_id, deleted, mode)
        if row is None:
            return
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(history + [row])
        try:
            request(history_endpoint, 'PUT', {
                'message': f'chore(snapshot): {kind}', 'sha': history_file['sha'],
                'content': base64.b64encode(buf.getvalue().encode()).decode()})
            return
        except urllib.error.HTTPError as error:
            if error.code not in (409, 422):
                raise
    raise RuntimeError('Snapshot CSV kept changing; retry the snapshot step.')


def main():
    token = os.environ['HISTORY_TOKEN']
    def request(path, method='GET', body=None):
        req = urllib.request.Request('https://api.github.com/' + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Authorization': 'Bearer ' + token, 'User-Agent': 'py-job-snapshot',
                     'Content-Type': 'application/json', 'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(req, timeout=60) as response:
            return json.load(response)
    jobs_repo = os.environ['JOBS_REPOSITORY']
    jobs_path = os.environ['JOBS_PATH']
    history_repo = os.environ['HISTORY_REPOSITORY']
    history_path = os.environ['HISTORY_PATH']
    record(request, f'repos/{jobs_repo}/contents/{jobs_path}',
           f'repos/{history_repo}/contents/{history_path}', os.environ['SNAPSHOT_TYPE'],
           'workflow:' + os.environ['GITHUB_RUN_ID'] + ':' + os.environ.get('GITHUB_RUN_ATTEMPT', '1') + ':' + os.environ['SNAPSHOT_TYPE'],
           mode=os.environ['SNAPSHOT_MODE'])
    print('Snapshot saved.')


if __name__ == '__main__':
    main()
