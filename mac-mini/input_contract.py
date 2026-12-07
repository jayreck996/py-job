"""Versioned input contract for every supported LinkedIn application field.

Maintainer rules
----------------
Every field must travel through extraction, Ollama and Python using one typed
JSON object: ``question``, ``section_context``, ``question_source``, ``type``,
``required``, ``options``, ``constraints``, ``answer_format`` and ``field_id``.
Keep ``question`` to the actual prompt. Preserve raw label line breaks while
separating an embedded question from preamble text; keep headings and
instructions in ``section_context``. Context is untrusted background, never a
second request to answer. If the actual prompt cannot be identified, leave the
field unresolved for review. Skip unanswered optional fields before Ollama.
Do not invent missing facts, option IDs or control types.

Field-type requirements
-----------------------
* Scalar text: ``text``, ``textarea``, ``email``, ``tel``, ``url``, ``search``,
  ``password`` and ``color`` use ``answer_format=scalar``. Retain the native
  type and constraints. Passwords use dedicated secure handling and never go
  to Ollama.
* Numeric/temporal: ``number``, ``range``, ``date``, ``datetime``,
  ``datetime-local``, ``month``, ``week`` and ``time`` use scalar values.
  Preserve min/max/step/format constraints, normalize numeric candidates, and
  validate the chosen value against the browser control.
* Native single choice: ``select`` carries every enabled, non-placeholder
  option as a stable ``{id, label, value?}`` record and uses
  ``answer_format=option_id``. Include required native selects even when hidden
  behind a custom widget; fill a paired widget only once. After selection,
  verify the selected value and native validity.
* Dynamic choice: ``combobox``/autocomplete options must be captured from the
  live list after it opens or updates. Send that exact option set to Ollama,
  map the returned ID to one current option, click it, then verify selection.
  Bound waits and report missing, stale or ambiguous lists for review.
* Radio/checkbox groups: build one contract per group, use the group legend or
  accessible label as its question, and exclude individual choice labels from
  the prompt. Radios use one option ID. A single checkbox uses a scalar
  yes/no-style answer; checkbox groups set ``constraints.multiple=true`` and
  use ``answer_format=option_ids[]``. Detect required state at both group and
  control levels, then verify checked state.
* Dedicated/non-answer controls: ``file``, ``hidden``, ``button``, ``submit``,
  ``reset`` and ``image`` need explicit browser-side handling, not Ollama text
  answers. ``unknown`` stays unresolved until its behavior is understood.

After filling any field, read back its value/selection and check relevant
browser validation before advancing. Diagnostics should retain field type,
question source, required state, options, selected answer and validation
message, without logging free-text values. The supported types are declared
in ``TYPES`` below. When adding a type, update extraction, serialization,
answer format, Python filling, validation, diagnostics and Worker acceptance
together. Never silently coerce a field to make it answerable.
"""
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

_CONTROL_PROMPT_SCRIPT = """(e) => {
  const clean = value => (value || '').replace(/\\s+/g, ' ').trim();
  const instruction = /^(it is important|please read|please answer|please ensure|a positive answer|all information|the following questions|instructions?\\b)/i;
  const context = [];
  const candidates = [];
  const addContext = value => {
    const text = clean(value);
    if (text && !context.includes(text)) context.push(text);
  };
  const addCandidate = (value, source) => {
    const raw = String(value || '').replace(/\\r\\n?/g, '\\n').trim();
    const text = clean(raw);
    if (text) candidates.push({text, raw, source});
  };
  const textOf = node => clean(node?.innerText || node?.textContent || '');
  const modal = e.closest('dialog,[role=\"dialog\"]');
  const controlSelector = 'input:not([type=\"hidden\"]):not([type=\"submit\"]):not([type=\"button\"]),select,textarea,[role=\"textbox\"],[role=\"combobox\"],[contenteditable=\"true\"]';
  const fieldSelectors = [
    'legend', '[data-test-form-element-label]', '[data-test-question]',
    '.fb-dash-form-element__label', '.jobs-easy-apply-form-element__label',
    '[class*=\"form-element__label\"]', 'label'
  ];
  const isSectionLabel = node => node.matches('[class*=\"grouping-label\"],[class*=\"section-label\"],[data-test-section-label]');
  const refs = ids => ids.split(/\\s+/).map(id => document.getElementById(id)).filter(Boolean);
  for (const node of refs(e.getAttribute('aria-labelledby') || '')) addCandidate(textOf(node), 'aria-labelledby');
  if (e.getAttribute('aria-label')) addCandidate(e.getAttribute('aria-label'), 'aria-label');
  for (const label of [...(e.labels || [])]) {
    // Read the attached label so innerText preserves paragraph/line boundaries.
    // Cloning it detached makes innerText empty on some LinkedIn forms and
    // textContent then collapses a section preamble and prompt together.
    addCandidate(label.innerText || label.textContent || '', 'associated-label');
  }

  // Resolve the nearest field container. Include semantic fieldsets and known
  // LinkedIn wrappers, then fall back to the closest one-control container.
  let fieldGroup = e.closest('fieldset,.fb-dash-form-element,.jobs-easy-apply-form-element,[data-test-form-element],[class*=\"form-element\"]');
  if (fieldGroup && !fieldGroup.matches('fieldset') && fieldGroup.querySelectorAll(controlSelector).length > 1) {
    for (let node = e.parentElement; node && node !== fieldGroup; node = node.parentElement) {
      if (node.querySelectorAll(controlSelector).length === 1) { fieldGroup = node; break; }
    }
  }
  if (!fieldGroup) {
    for (let node = e.parentElement; node && node !== modal; node = node.parentElement) {
      if (node.querySelectorAll(controlSelector).length === 1) { fieldGroup = node; break; }
    }
  }
  if (fieldGroup) {
    const count = fieldGroup.querySelectorAll(controlSelector).length;
    for (const selector of fieldSelectors) {
      for (const candidate of fieldGroup.querySelectorAll(selector)) {
        if (isSectionLabel(candidate)) { addContext(textOf(candidate)); continue; }
        if (candidate.tagName === 'LABEL' && !(candidate.contains(e) || candidate.htmlFor === e.id)) continue;
        if (!candidate.contains(e) && count > 1 && !candidate.matches('[data-test-form-element-label],[data-test-question],.fb-dash-form-element__label,.jobs-easy-apply-form-element__label,[class*=\"form-element__label\"]')) continue;
        addCandidate(textOf(candidate), candidate.tagName === 'LEGEND' ? 'fieldset-legend' : 'field-wrapper-label');
      }
    }
    for (const selector of ['.fb-dash-form-element__description','.fb-dash-form-element__help-text','[data-test-form-element-description]']) {
      for (const candidate of fieldGroup.querySelectorAll(selector)) addContext(textOf(candidate));
    }
    // Some form variants put the prompt in a sibling instead of a label node.
    // Use only a nearby sibling inside a one-control field container.
    if (count === 1) {
      let branch = e;
      while (branch.parentElement && branch.parentElement !== fieldGroup) branch = branch.parentElement;
      const children = [...fieldGroup.children];
      const position = children.indexOf(branch);
      for (let i = position - 1; i >= 0 && i >= position - 3; i--) {
        const sibling = children[i];
        if (sibling.querySelector(controlSelector).length) continue;
        const text = textOf(sibling);
        if (!text) continue;
        if (instruction.test(text) || isSectionLabel(sibling)) addContext(text);
        else if (text.length <= 500) addCandidate(text, 'preceding-field-text');
        break;
      }
    }
  }

  const sectionGroup = e.closest('.jobs-easy-apply-form-section__grouping,[class*=\"form-section__grouping\"]');
  if (sectionGroup) {
    for (const node of sectionGroup.querySelectorAll('.jobs-easy-apply-form-section__grouping-label,[class*=\"grouping-label\"],[class*=\"section-label\"]')) addContext(textOf(node));
  }
  for (const node of refs(e.getAttribute('aria-describedby') || '')) addContext(textOf(node));
  if (e.getAttribute('placeholder')) addCandidate(e.getAttribute('placeholder'), 'placeholder');
  if (e.getAttribute('title')) addCandidate(e.getAttribute('title'), 'title');
  const name = e.getAttribute('name') || '';
  if (name && name.length <= 100 && !/^(text|radio|checkbox|button|submit|hidden)$/i.test(name)) addCandidate(name, 'name');

  let question = '';
  let question_source = 'none';
  for (const candidate of candidates) {
    if (/^(unlabelled|unanswered)\\b/i.test(candidate.text)) continue;
    if (instruction.test(candidate.text)) {
      // LinkedIn sometimes wraps a section preamble and the actual prompt in
      // one <label> for a required select. Recover only the final question
      // sentence; keep the preamble and any follow-up text as context.
      const mark = candidate.raw.lastIndexOf('?');
      if (mark >= 0) {
        const start = Math.max(
          candidate.raw.lastIndexOf('\\n', mark),
          candidate.raw.lastIndexOf('. ', mark) + 1,
          candidate.raw.lastIndexOf('! ', mark) + 1,
          candidate.raw.lastIndexOf('? ', mark) + 1
        );
        const extracted = clean(candidate.raw.slice(start, mark + 1));
        if (extracted && !instruction.test(extracted)) {
          question = extracted;
          question_source = candidate.source + '-embedded-question';
          addContext(candidate.raw.slice(0, start));
          addContext(candidate.raw.slice(mark + 1));
          break;
        }
      }
      addContext(candidate.text);
      continue;
    }
    question = candidate.text;
    question_source = candidate.source;
    break;
  }
  return {question, question_source, section_context: context.filter(text => text !== question).join(' ').slice(0, 1200)};
}"""

_RADIO_QUESTION_SCRIPT = """(e, data) => {
  const clean = value => (value || '').replace(/\\s+/g, ' ').trim();
  const optionTexts = new Set(data.options.map(value => clean(typeof value === 'string' ? value : value.label).toLocaleLowerCase()));
  const radioIds = new Set(data.ids.filter(Boolean));
  const modal = e.closest('dialog,[role="dialog"]');
  const group = e.closest('fieldset,[role="radiogroup"],[role="group"],.fb-dash-form-element,.jobs-easy-apply-form-element,[data-test-form-element]') || e.parentElement;
  const boundary = group?.parentElement || e.parentElement?.parentElement?.parentElement || modal;
  const isOptionLabel = node => node.tagName === 'LABEL' && (
    node.querySelector('input[type="radio"],[role="radio"]') || radioIds.has(node.htmlFor)
  );
  const usable = value => {
    const text = clean(value);
    return text && !optionTexts.has(text.toLocaleLowerCase()) ? text : '';
  };
  const context = [];
  const addContext = value => {
    const text = clean(value);
    if (text && !context.includes(text)) context.push(text);
  };
  const instructionLead = text => /^(it is important|please read|please answer (these|the following)|a positive answer|all information|the following questions|instructions?\\b)/i.test(text);
  const extractQuestion = value => {
    const raw = String(value || '').replace(/\\r\\n?/g, '\\n').trim();
    const text = clean(raw);
    if (!text) return '';
    if (!instructionLead(text)) return text;
    const mark = raw.lastIndexOf('?');
    if (mark < 0) { addContext(text); return ''; }
    const start = Math.max(raw.lastIndexOf('\\n', mark), raw.lastIndexOf('. ', mark) + 1,
      raw.lastIndexOf('! ', mark) + 1, raw.lastIndexOf('? ', mark) + 1);
    const question = clean(raw.slice(start, mark + 1));
    if (!question || instructionLead(question)) { addContext(text); return ''; }
    addContext(raw.slice(0, start));
    addContext(raw.slice(mark + 1));
    return question;
  };
  const promptText = value => {
    return extractQuestion(usable(value));
  };
  const sectionGroup = e.closest('.jobs-easy-apply-form-section__grouping,[class*="form-section__grouping"]');
  if (sectionGroup) {
    for (const candidate of sectionGroup.querySelectorAll('.jobs-easy-apply-form-section__grouping-label,[class*="grouping-label"]')) {
      addContext(candidate.innerText || candidate.textContent);
    }
  }
  for (const selector of ['.fb-dash-form-element__description','.fb-dash-form-element__help-text','[data-test-form-element-description]']) {
    for (const candidate of group.querySelectorAll(selector)) addContext(candidate.innerText || candidate.textContent);
  }
  let question = '';
  let question_source = 'none';
  for (let node = e; node && node !== modal; node = node.parentElement) {
    const refs = (node.getAttribute('aria-labelledby') || '').split(/\\s+/);
    for (const id of refs) {
      const label = document.getElementById(id);
      const text = label ? promptText(label.innerText || label.textContent) : '';
      if (text) { question = text; question_source = 'aria-labelledby'; break; }
    }
    if (question) break;
    const aria = promptText(node.getAttribute('aria-label'));
    if (aria) { question = aria; question_source = 'aria-label'; break; }
    const selectors = [
      'legend', '[data-test-form-element-label]', '.fb-dash-form-element__label',
      '.jobs-easy-apply-form-element__label', '[class*="form-element__label"]', 'label'
    ];
    for (const selector of selectors) {
      if (node !== group) continue;
      for (const candidate of node.querySelectorAll(selector)) {
        if (isOptionLabel(candidate) || candidate.matches('[class*="grouping-label"]')) continue;
        const text = promptText(candidate.innerText || candidate.textContent);
        if (text) { question = text; question_source = candidate.tagName === 'LEGEND' ? 'fieldset-legend' : 'field-wrapper-label'; break; }
      }
      if (question) break;
    }
    if (question) break;
    if (node === boundary) break;
  }
  for (const id of (e.getAttribute('aria-describedby') || '').split(/\\s+/)) {
    const node = document.getElementById(id);
    if (node) addContext(node.innerText || node.textContent);
  }
  return {question, question_source, section_context: context.filter(text => text !== question).join(' ').slice(0, 1200)};
}"""


def field_record(question, field_type='text', options=(), required=False, constraints=None,
                 section_context='', question_source=''):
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
    section_context = clean_text(section_context, 1200)
    identity_data = {'type': kind, 'question': question, 'section_context': section_context,
                     'required': bool(required),
                     'options': normalized, 'constraints': constraints or {}}
    identity = hashlib.sha256(json.dumps(identity_data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    record = {
        'schema_version': 4,
        'field_id': identity,
        'type': kind,
        'question': question,
        'question_source': clean_text(question_source, 40) or 'unknown',
        'section_context': section_context,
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
        'schema_version': 4,
        'adapter_version': 2,
        'type': kind if kind in TYPES else 'unknown',
        'question': clean_text(adapted.get('question') or ''),
        'question_source': clean_text(adapted.get('question_source') or 'unknown', 40),
        'section_context': clean_text(adapted.get('section_context') or '', 1200),
        'required': adapted.get('required') is True or str(adapted.get('required', '')).lower() in ('true', '1'),
        'options': options,
        'constraints': constraints,
        'answer_format': constraints.get('expected_format') or
                         ('option_ids[]' if multiple else ('option_id' if options else 'scalar')),
    })
    identity_data = {key: adapted[key] for key in
                     ('type', 'question', 'section_context', 'required', 'options', 'constraints')}
    adapted['field_id'] = hashlib.sha256(
        json.dumps(identity_data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')
    ).hexdigest()[:16]
    return adapted


def control_prompt(control):
    """Extract a control question and nearby section guidance separately."""
    result = control.evaluate(_CONTROL_PROMPT_SCRIPT)
    if not isinstance(result, dict):
        return {'question': '', 'question_source': 'none', 'section_context': ''}
    return {
        'question': clean_text(result.get('question') or '', 2000),
        'question_source': clean_text(result.get('question_source') or 'none', 40),
        'section_context': clean_text(result.get('section_context') or '', 1200),
    }


def describe(control, question, section_context=None, question_source=None):
    metadata = control.evaluate("""e => ({
      type: e.getAttribute('role') === 'combobox' || ['list','both'].includes(e.getAttribute('aria-autocomplete')) ? 'combobox' :
        e.tagName === 'SELECT' ? 'select' : e.tagName === 'TEXTAREA' ? 'textarea' :
        (e.isContentEditable || e.getAttribute('role') === 'textbox') ? 'text' :
        e.type || e.getAttribute('role') || 'unknown',
      required: !!e.required || e.getAttribute('aria-required') === 'true' ||
        [...(e.labels || [])].some(label => label.innerText.includes('*')) ||
        !!e.closest('fieldset')?.querySelector('legend')?.innerText.includes('*') ||
        [...(e.closest('.fb-dash-form-element,.jobs-easy-apply-form-element,[data-test-form-element]')?.querySelectorAll('[data-test-form-element-label],.fb-dash-form-element__label,.jobs-easy-apply-form-element__label,[class*=\"form-element__label\"]') || [])].some(label => label.innerText.includes('*')),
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
    # "How many years of experience with X?" is a count, but LinkedIn renders it as
    # a plain text input. Treat it as numeric so only numeric presets apply and a
    # verbose free-text blurb can never be selected and overflow the field. Exclude
    # prompts that also ask for prose ("describe", "examples").
    years_experience = bool(
        re.search(r'\bhow many years\b|\byears of (?:[a-z-]+\s+){0,3}experience\b',
                  question, re.IGNORECASE)
        and not re.search(r'\b(?:describe|examples?|explain|comment|detail|elaborate|tell us)\b',
                          question, re.IGNORECASE)
    )
    if (metadata['type'] in {'number', 'range'} or salary_single_figure or
            re.search(r'\b(?:numeric(?:al)?\s+(?:figure|value)|number\s+only)\b', question, re.IGNORECASE) or
            (years_experience and metadata['type'] in {'text', 'search', 'tel'})):
        constraints['expected_format'] = 'number'
    elif str(constraints.get('inputmode', '')).casefold() in ('numeric', 'decimal') and metadata['type'] == 'text':
        constraints['expected_format'] = 'number'
    # LinkedIn often enforces a character cap through a visible "N of M characters"
    # counter rather than an HTML maxlength attribute. Capture it so validate_value
    # can reject answers that would overflow and silently block the form.
    if 'maxlength' not in constraints:
        soft_limit = control.evaluate(r"""e => {
          const box = e.closest('.fb-dash-form-element,.jobs-easy-apply-form-element,[data-test-form-element]') || e.parentElement;
          if (!box) return null;
          const ids = (e.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
          const texts = ids.map(id => (document.getElementById(id) || {}).innerText || '');
          texts.push(box.innerText || '');
          for (const t of texts) {
            const m = t.match(/(\d+)\s*(?:\/|of)\s*(\d+)\s*characters?/i);
            if (m) return parseInt(m[2], 10);
          }
          return null;
        }""")
        if isinstance(soft_limit, (int, float)) and 0 < soft_limit <= 10000:
            constraints['maxlength'] = int(soft_limit)
    if metadata['type'] == 'select' and control.evaluate('e => e.multiple'):
        constraints['multiple'] = True
    if section_context is None or question_source is None:
        prompt = control_prompt(control)
        if section_context is None:
            section_context = prompt.get('section_context', '')
        if question_source is None:
            question_source = prompt.get('question_source', 'unknown')
    return field_record(question, metadata['type'], options, required=metadata['required'],
                        constraints=constraints, section_context=section_context,
                        question_source=question_source)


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
    prompt = controls[0].evaluate(_RADIO_QUESTION_SCRIPT, {'options': options, 'ids': radio_ids})
    is_required = any(control.evaluate("""e => e.required || e.getAttribute('aria-required') === 'true' ||
      [...(e.labels || [])].some(label => label.innerText.includes('*'))""") for control in controls)
    is_required = is_required or controls[0].evaluate("""e => {
      const g=e.closest('fieldset,[role="radiogroup"],[role="group"],.fb-dash-form-element,.jobs-easy-apply-form-section__grouping');
      return !!g && (g.required === true || g.getAttribute('aria-required') === 'true' || !!g.querySelector('legend')?.innerText.includes('*'));
    }""")
    return field_record(prompt.get('question') or 'Unanswered radio question', 'radio', options,
                        required=is_required, section_context=prompt.get('section_context', ''),
                        question_source=prompt.get('question_source', 'unknown'))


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
    prompt = controls[0].evaluate(_RADIO_QUESTION_SCRIPT, {'options': options, 'ids': ids})
    is_required = any(control.evaluate("e => e.required || e.getAttribute('aria-required') === 'true'")
                      for control in controls)
    is_required = is_required or controls[0].evaluate("""e => {
      const g=e.closest('fieldset,[role="group"]');
      return !!g && (g.getAttribute('aria-required') === 'true' || !!g.querySelector('legend')?.innerText.includes('*'));
    }""")
    return field_record(prompt.get('question') or 'Unanswered checkbox group', 'checkbox', options,
                        required=is_required, constraints={'multiple': True},
                        section_context=prompt.get('section_context', ''),
                        question_source=prompt.get('question_source', 'unknown'))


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
    prompt = control.evaluate(_RADIO_QUESTION_SCRIPT, {'options': data['options'], 'ids': data['ids']})
    field = field_record(prompt.get('question') or 'Unanswered radio question', 'radio', data['options'],
                         required=data['required'], section_context=prompt.get('section_context', ''),
                         question_source=prompt.get('question_source', 'unknown'))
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
    prompt = control.evaluate(_RADIO_QUESTION_SCRIPT, {'options': data['options'], 'ids': data['ids']})
    field = field_record(prompt.get('question') or 'Unanswered checkbox group', 'checkbox', data['options'],
                         required=data['required'], constraints={'multiple': True},
                         section_context=prompt.get('section_context', ''),
                         question_source=prompt.get('question_source', 'unknown'))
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
