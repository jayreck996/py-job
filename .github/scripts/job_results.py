"""Shared classification of explicit unavailable-job messages."""
UNAVAILABLE_JOB_NOTES = (
    'job no longer accepting applications',
    'no longer accepting applications',
    'job unavailable',
    'job is no longer available',
    'page not found',
)


def job_unavailable(notes):
    note = str(notes or '').strip().casefold()
    if note.startswith(('http ', 'check http ', 'check request failed:')):
        return False
    return any(fragment in note for fragment in UNAVAILABLE_JOB_NOTES)
