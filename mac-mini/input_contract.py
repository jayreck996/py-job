"""Versioned JSON descriptions and value checks for LinkedIn form controls."""
import hashlib
import json
import re
import math
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

TYPES = {'text', 'email', 'tel', 'number', 'url', 'password', 'search',
         'date', 'datetime', 'datetime-local', 'month', 'week', 'time', 'range', 'color',
         'select', 'combobox', 'radio', 'checkbox', 'file', 'hidden', 'button', 'submit',
         'reset', 'image', 'textarea', 'unknown'}

_CONTROL_CHARS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


def clean_text(value, limit=2000):
    """Normalize untrusted browser/profile text before putting it in a contract."""
    if value is None:
        return ''
    text = _CONTROL_CHARS.sub(' ', str(value))
    return re.sub(r'\s+', ' ', text).strip()[:limit]


def sanitize_json(value, depth=0):
    """Return bounded, JSON-only data while preserving scalar/list structure."""
    if depth > 8:
        return clean_text(value, 4000)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return clean_text(value, 4000)
    if isinstance(value, (list, tuple)):
        return [sanitize_json(item, depth + 1) for item in value[:1000]]
    if isinstance(value, dict):
        result = {}
        for raw_key, item in list(value.items())[:1000]:
            key = clean_text(raw_key, 256)
            if not key:
                continue
            if key in result:
                key = f'{key}#{len(result)}'
            result[key] = sanitize_json(item, depth + 1)
        return result
    return clean_text(value, 4000)

_RADIO_QUESTION_SCRIPT = """(e, data) => {
  const clean = value => (value || '').replace(/\\s+/g, ' ').trim();
  const optionTexts = new Set(data.options.map(value => clean(typeof value === 'string' ? value : value.label).toLocaleLowerCase()));
  const radioIds = new Set(data.ids.filter(Boolean));
  const modal = e.closest('dialog,[role="dialog"]');
  const group = e.closest('fieldset,[role="radiogroup"],[role="group"],.fb-dash-form-element,.jobs-easy-apply-form-section__grouping') || e.parentElement;
  const boundary = group?.parentElement || e.parentElement?.parentElement?.parentElement || modal;
  const isOptionLabel = node => node.tagName === 'LABEL' && (
    node.querySelector('input[type="radio"],[role="radio"]') || radioIds.has(node.htmlFor)
  );
  const usable = value => {
    const text = clean(value);
    return text && !optionTexts.has(text.toLocaleLowerCase()) ? text : '';
  };
  for (let node = e; node && node !== modal; node = node.parentElement) {
    const refs = (node.getAttribute('aria-labelledby') || '').split(/\\s+/);
    for (const id of refs) {
      const label = document.getElementById(id);
      const text = label ? usable(label.innerText || label.textContent) : '';
      if (text) return text;
    }
    const aria = usable(node.getAttribute('aria-label'));
    if (aria) return aria;
    const candidates = node.querySelectorAll(
      'legend,[data-test-form-element-label],.fb-dash-form-element__label,' +
      '.jobs-easy-apply-form-section__grouping-label,.jobs-easy-apply-form-element__label,' +
      '[class*="form-element__label"],[class*="grouping-label"],label'
    );
    for (const candidate of candidates) {
      if (isOptionLabel(candidate)) continue;
      const text = usable(candidate.innerText || candidate.textContent);
      if (text) return text;
    }
    if (node === boundary) break;
  }
  return '';
}"""


def field_record(question, field_type='text', options=(), required=False, constraints=None):
    kind = field_type if isinstance(field_type, str) and field_type in TYPES else 'unknown'
    question = clean_text(question)
    constraints = sanitize_json(constraints or {})
    if not isinstance(constraints, dict):
        constraints = {}
    normalized = []
    used_ids = set()
    if not isinstance(options, (list, tuple)):
        options = ()
    for index, option in enumerate(options[:1000]):
        if isinstance(option, dict):
            label = clean_text(option.get('label') or option.get('value') or option.get('aria_label') or '', 1000)
            option_id = clean_text(option.get('id') or f'o{index}', 128)
            value = option.get('value')
        else:
            label = clean_text(option, 1000)
            option_id = f'o{index}'
            value = None
        if not option_id:
            option_id = f'o{index}'
        if option_id in used_ids:
            option_id = f'{option_id}-{index}'
        used_ids.add(option_id)
        item = {'id': option_id, 'label': label}
        if value is not None:
            item['value'] = clean_text(value, 1000)
        normalized.append(item)
    identity_data = {'type': kind, 'question': question, 'required': bool(required),
                     'options': normalized, 'constraints': constraints or {}}
    identity = hashlib.sha256(json.dumps(identity_data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    record = {
        'schema_version': 3,
        'field_id': identity,
        'type': kind,
        'question': question,
        'required': bool(required),
        'options': normalized,
        'constraints': constraints or {},
    }
    return adapt_field(record)


def adapt_field(field):
    """Normalize a browser field record into the typed JSON contract sent to Ollama."""
    adapted = dict(field) if isinstance(field, dict) else {}
    kind = adapted.get('type', 'unknown')
    constraints = sanitize_json(adapted.get('constraints') or {})
    if not isinstance(constraints, dict):
        constraints = {}
    options = []
    seen_ids = set()
    raw_options = adapted.get('options') or []
    if not isinstance(raw_options, (list, tuple)):
        raw_options = []
    for index, option in enumerate(raw_options[:1000]):
        if not isinstance(option, dict):
            option = {'label': option}
        label = clean_text(option.get('label') or option.get('value') or option.get('aria_label') or '', 1000)
        option_id = clean_text(option.get('id') or f'o{index}', 128)
        if not option_id:
            option_id = f'o{index}'
        if option_id in seen_ids:
            option_id = f'{option_id}-{index}'
        seen_ids.add(option_id)
        item = {'id': option_id, 'label': label}
        if option.get('value') is not None:
            item['value'] = clean_text(option['value'], 1000)
        options.append(item)
    multiple = constraints.get('multiple') is True or str(constraints.get('multiple', '')).lower() in ('true', '1', 'multiple')
    adapted.update({
        'schema_version': 3,
        'adapter_version': 1,
        'type': kind if kind in TYPES else 'unknown',
        'question': clean_text(adapted.get('question') or ''),
        'required': adapted.get('required') is True or str(adapted.get('required', '')).lower() in ('true', '1'),
        'options': options,
        'constraints': constraints,
        'answer_format': constraints.get('expected_format') or
                         ('option_ids[]' if multiple else ('option_id' if options else 'scalar')),
    })
    identity_data = {key: adapted[key] for key in ('type', 'question', 'required', 'options', 'constraints')}
    adapted['field_id'] = hashlib.sha256(
        json.dumps(identity_data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')
    ).hexdigest()[:16]
    return adapted


def describe(control, question):
    metadata = control.evaluate("""e => ({
      type: e.getAttribute('role') === 'combobox' || ['list','both'].includes(e.getAttribute('aria-autocomplete')) ? 'combobox' :
        e.tagName === 'SELECT' ? 'select' : e.tagName === 'TEXTAREA' ? 'textarea' :
        (e.isContentEditable || e.getAttribute('role') === 'textbox') ? 'text' :
        e.type || e.getAttribute('role') || 'unknown',
      required: !!e.required || e.getAttribute('aria-required') === 'true',
      constraints: Object.fromEntries(['min','max','step','minlength','maxlength','pattern','accept','multiple',
        'inputmode','autocomplete','readonly','aria-autocomplete']
        .filter(name => e.hasAttribute(name)).map(name => [name,e.getAttribute(name) || true])),
      contenteditable: e.isContentEditable,
      role: e.getAttribute('role') || ''
    })""")
    options = control.evaluate("""e => e.tagName === 'SELECT'
      ? [...e.options].filter(o => o.value !== '' && !o.disabled).map((o,i) => ({id:o.id || `o${i}`, label:(o.label || o.innerText || '').trim(), value:o.value}))
      : []""")
    constraints = metadata['constraints']
    if metadata.get('contenteditable'):
        constraints['contenteditable'] = True
    if metadata.get('role'):
        constraints['aria_role'] = metadata['role']
    question_words = set(re.findall(r'\w+', str(question).casefold()))
    salary_single_figure = (
        'salary' in question_words and question_words & {'expectation', 'expectations', 'expected'}
        and not question_words & {'range', 'minimum', 'current', 'currency', 'comments', 'package'}
    )
    if (metadata['type'] in {'number', 'range'} or salary_single_figure or
            re.search(r'\b(?:numeric(?:al)?\s+(?:figure|value)|number\s+only)\b', question, re.IGNORECASE)):
        constraints['expected_format'] = 'number'
    elif str(constraints.get('inputmode', '')).casefold() in ('numeric', 'decimal') and metadata['type'] == 'text':
        constraints['expected_format'] = 'number'
    if metadata['type'] == 'select' and control.evaluate('e => e.multiple'):
        constraints['multiple'] = True
    return field_record(question, metadata['type'], options, required=metadata['required'],
                        constraints=constraints)


def validate_value(field, value):
    """Return a short reason when a preset cannot safely fit the HTML field."""
    kind = field.get('type', 'unknown')
    constraints = field.get('constraints') or {}
    if kind in {'password', 'file', 'hidden', 'button', 'submit', 'reset', 'image', 'unknown'}:
        return f'{kind} fields need explicit browser-side handling'
    if value is None or isinstance(value, (dict, list)):
        return 'preset is not a scalar value'
    text = str(value).strip()
    if not text:
        return 'preset is empty'

    if constraints.get('expected_format') == 'number':
        try:
            number = Decimal(text)
            if not number.is_finite():
                return 'value is not a finite number'
        except (InvalidOperation, TypeError, ValueError, OverflowError):
            return 'value must contain a numeric figure only'

    try:
        if kind in {'number', 'range'}:
            number = Decimal(text)
            if not number.is_finite():
                return 'value is not a finite number'
            minimum = constraints.get('min')
            maximum = constraints.get('max')
            step = constraints.get('step')
            if minimum not in (None, '') and number < Decimal(str(minimum)):
                return 'value is below the field minimum'
            if maximum not in (None, '') and number > Decimal(str(maximum)):
                return 'value is above the field maximum'
            if step not in (None, '', 'any'):
                step_value = Decimal(str(step))
                base = Decimal(str(minimum)) if minimum not in (None, '') else Decimal(0)
                if step_value > 0 and (number - base) % step_value != 0:
                    return 'value does not match the field step'
        elif kind == 'date':
            parsed = date.fromisoformat(text)
            minimum, maximum = constraints.get('min'), constraints.get('max')
            if minimum and parsed < date.fromisoformat(str(minimum)):
                return 'value is below the field minimum'
            if maximum and parsed > date.fromisoformat(str(maximum)):
                return 'value is above the field maximum'
        elif kind in {'datetime-local', 'datetime'}:
            parsed = datetime.fromisoformat(text)
            minimum, maximum = constraints.get('min'), constraints.get('max')
            if minimum and parsed < datetime.fromisoformat(str(minimum)):
                return 'value is below the field minimum'
            if maximum and parsed > datetime.fromisoformat(str(maximum)):
                return 'value is above the field maximum'
        elif kind == 'time':
            parsed = time.fromisoformat(text)
            minimum, maximum = constraints.get('min'), constraints.get('max')
            if minimum and parsed < time.fromisoformat(str(minimum)):
                return 'value is below the field minimum'
            if maximum and parsed > time.fromisoformat(str(maximum)):
                return 'value is above the field maximum'
        elif kind == 'month' and not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', text):
            return 'month must use YYYY-MM format'
        elif kind == 'week' and not re.fullmatch(r'\d{4}-W(0[1-9]|[1-4]\d|5[0-3])', text):
            return 'week must use YYYY-Www format'
        elif kind == 'email' and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', text):
            return 'value is not a valid email address'
        elif kind == 'url':
            parsed = urlsplit(text)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
                return 'URL must include http(s) and a host'
        elif kind == 'color' and not re.fullmatch(r'#[0-9a-fA-F]{6}', text):
            return 'color must be a hexadecimal value'
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return f'value does not match {kind} format'

    minimum_length = constraints.get('minlength')
    maximum_length = constraints.get('maxlength')
    try:
        if minimum_length not in (None, '') and len(text) < int(minimum_length):
            return 'value is shorter than the field minimum length'
        if maximum_length not in (None, '') and len(text) > int(maximum_length):
            return 'value exceeds the field maximum length'
    except (TypeError, ValueError):
        return 'field length constraints could not be validated'
    pattern = constraints.get('pattern')
    if pattern:
        try:
            if not re.fullmatch(str(pattern), text):
                return 'value does not match the field pattern'
        except re.error:
            return 'field pattern could not be validated'
    return ''


def radio_record(controls):
    """Extract one consistent radio question and option list for matching and Ollama."""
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
        options.append({'id': control.get_attribute('id') or f'o{len(options)}',
                        'label': text, 'value': control.get_attribute('value') or ''})
    radio_ids = [control.get_attribute('id') or '' for control in controls]
    question = controls[0].evaluate(_RADIO_QUESTION_SCRIPT, {'options': options, 'ids': radio_ids})
    is_required = any(control.evaluate("""e => e.required || e.getAttribute('aria-required') === 'true' ||
      [...(e.labels || [])].some(label => label.innerText.includes('*'))""") for control in controls)
    is_required = is_required or controls[0].evaluate("""e => {
      const g=e.closest('fieldset,[role="radiogroup"],[role="group"],.fb-dash-form-element,.jobs-easy-apply-form-section__grouping');
      return !!g && (g.required === true || g.getAttribute('aria-required') === 'true' || !!g.querySelector('legend')?.innerText.includes('*'));
    }""")
    return field_record(question or 'Unanswered radio question', 'radio', options, required=is_required)


def checkbox_group_record(controls):
    """Build one field contract for a native group of checkbox options."""
    options = []
    for control in controls:
        text = control.evaluate("""e => {
          const labels=[...(e.labels||[])].map(l=>l.innerText.trim()).filter(Boolean);
          return labels.join(' ') || e.getAttribute('aria-label') || '';
        }""")
        options.append({'id': control.get_attribute('id') or f'o{len(options)}',
                        'label': text, 'value': control.get_attribute('value') or ''})
    ids = [control.get_attribute('id') or '' for control in controls]
    question = controls[0].evaluate(_RADIO_QUESTION_SCRIPT, {'options': options, 'ids': ids})
    is_required = any(control.evaluate("e => e.required || e.getAttribute('aria-required') === 'true'")
                      for control in controls)
    is_required = is_required or controls[0].evaluate("""e => {
      const g=e.closest('fieldset,[role="group"]');
      return !!g && (g.getAttribute('aria-required') === 'true' || !!g.querySelector('legend')?.innerText.includes('*'));
    }""")
    return field_record(question or 'Unanswered checkbox group', 'checkbox', options,
                        required=is_required, constraints={'multiple': True})


def custom_radio_record(control):
    """Build the same question/options contract for ARIA radio groups."""
    data = control.evaluate("""e => {
      const modal = e.closest('dialog,[role="dialog"]');
      const group = e.closest('[role="radiogroup"],[role="group"],fieldset') || e.parentElement;
      const radios = [...(group?.querySelectorAll('[role="radio"]') || [e])];
      const options = radios.map((r,i) => ({id:r.id || `o${i}`, label:(r.getAttribute('aria-label') || r.innerText || '').trim(), value:r.getAttribute('data-value') || ''}));
      return {
        options,
        ids: radios.map(r => r.id || ''),
        required: group?.getAttribute('aria-required') === 'true' || group?.required === true || e.getAttribute('aria-required') === 'true',
        selected: radios.findIndex(r => r.getAttribute('aria-checked') === 'true' || r.getAttribute('aria-selected') === 'true'),
        groupId: group?.id || ''
      };
    }""")
    question = control.evaluate(_RADIO_QUESTION_SCRIPT, {'options': data['options'], 'ids': data['ids']})
    field = field_record(question or 'Unanswered radio question', 'radio', data['options'], required=data['required'])
    field['selected_index'] = data['selected']
    field['group_id'] = data['groupId']
    return field


def custom_checkbox_group_record(control):
    """Build one field contract for a custom ARIA checkbox group."""
    data = control.evaluate("""e => {
      const group=e.closest('[role="group"],fieldset') || e.parentElement;
      const boxes=[...(group?.querySelectorAll('[role="checkbox"]') || [e])];
      const options=boxes.map((box,i)=>({id:box.id || `o${i}`, label:(box.getAttribute('aria-label') || box.innerText || '').trim(), value:box.getAttribute('data-value') || ''}));
      return {options, ids:boxes.map(box=>box.id || ''), required:group?.getAttribute('aria-required') === 'true' || boxes.some(box=>box.getAttribute('aria-required') === 'true'), selected:boxes.map((box,i)=>(box.getAttribute('aria-checked') === 'true' || box.getAttribute('aria-selected') === 'true') ? i : -1).filter(i=>i>=0)};
    }""")
    question = control.evaluate(_RADIO_QUESTION_SCRIPT, {'options': data['options'], 'ids': data['ids']})
    field = field_record(question or 'Unanswered checkbox group', 'checkbox', data['options'],
                         required=data['required'], constraints={'multiple': True})
    field['selected_indices'] = data['selected']
    return field


def check_radio(control):
    """Use the visible label for styled, visually hidden native radio inputs."""
    frame = control.owner_frame()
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
    # Playwright's check/click can trigger a React rerender and detach this handle.
    # `check()` already verifies the resulting state; do not inspect a stale handle.
    return True
