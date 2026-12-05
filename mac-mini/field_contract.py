"""Versioned JSON descriptions for browser controls sent to the answer selector."""
import hashlib

TYPES = {'text', 'email', 'tel', 'number', 'url', 'password', 'search',
         'date', 'datetime-local', 'month', 'week', 'time', 'range',
         'select', 'combobox', 'radio', 'checkbox', 'file', 'textarea', 'unknown'}


def field_record(question, field_type='text', options=(), required=False, constraints=None):
    kind = field_type if field_type in TYPES else 'unknown'
    identity = hashlib.sha256((kind + '\n' + question + '\n' + repr(tuple(options))).encode()).hexdigest()[:16]
    return {
        'schema_version': 1,
        'field_id': identity,
        'type': kind,
        'question': question,
        'required': bool(required),
        'options': [{'id': f'o{i}', 'label': value} for i, value in enumerate(options)],
        'constraints': constraints or {},
    }


def describe(control, question):
    metadata = control.evaluate("""e => ({
      type: e.getAttribute('role') === 'combobox' ? 'combobox' :
        e.tagName === 'SELECT' ? 'select' : e.tagName === 'TEXTAREA' ? 'textarea' :
        e.type || e.getAttribute('role') || 'unknown',
      required: !!e.required || e.getAttribute('aria-required') === 'true',
      constraints: Object.fromEntries(['min','max','step','minlength','maxlength','pattern','accept','multiple']
        .filter(name => e.hasAttribute(name)).map(name => [name,e.getAttribute(name)]))
    })""")
    return field_record(question, metadata['type'], required=metadata['required'],
                        constraints=metadata['constraints'])
