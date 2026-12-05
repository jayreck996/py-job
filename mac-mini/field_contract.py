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


def radio_record(controls):
    """Separate shared question ARIA labels from per-option visible text."""
    shared = {control.get_attribute('aria-label') for control in controls}
    question = next(iter(shared)) if len(shared) == 1 and None not in shared else ''
    if not question:
        question = controls[0].evaluate("""e => {
          const group=e.closest('fieldset,[role="radiogroup"],[role="group"],.fb-dash-form-element');
          if (!group) return '';
          const ids=(group.getAttribute('aria-labelledby')||'').split(/\\s+/);
          return group.querySelector('legend')?.innerText ||
            ids.map(id=>document.getElementById(id)?.textContent||'').join(' ').trim() ||
            group.getAttribute('aria-label') || '';
        }""")
    options = []
    for control in controls:
        text = control.evaluate("""e => {
          const labels=[...(e.labels||[])].map(l=>l.innerText.trim()).filter(Boolean);
          if(labels.length) return labels.join(' ');
          for(let p=e.parentElement;p && !p.matches('dialog,[role="dialog"],fieldset');p=p.parentElement) {
            if(p.querySelectorAll('input[type="radio"]').length!==1) break;
            const text=p.innerText.trim();
            if(text) return text;
          }
          return e.getAttribute('aria-label') || '';
        }""")
        options.append(text)
    return field_record(question or 'Unanswered radio question', 'radio', options, required=True)


def check_radio(control):
    """Use the visible label for styled, visually hidden native radio inputs."""
    frame = control.owner_frame()
    expected = radio_record([control])
    if control.is_visible():
        control.check(timeout=5000)
    else:
        target = control.evaluate_handle("""e => {
          for(const label of e.labels || []) {
            if(label.getClientRects().length && (label.offsetWidth || label.offsetHeight)) return label;
          }
          for(let p=e.parentElement;p && !p.matches('dialog,[role="dialog"],fieldset');p=p.parentElement) {
            if(p.querySelectorAll('input[type="radio"]').length!==1) break;
            if(p.innerText.trim() && p.getClientRects().length) return p;
          }
          return null;
        }""").as_element()
        if target is None:
            raise ValueError('No visible radio label found')
        target.click(timeout=5000)
    for candidate in frame.query_selector_all('input[type="radio"]:checked'):
        actual = radio_record([candidate])
        if actual['question'] == expected['question'] and actual['options'] == expected['options']:
            return True
    raise ValueError('Radio selection did not take effect')
