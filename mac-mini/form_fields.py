"""Fill application controls from configured facts and report unresolved fields."""
from form_adapter import (describe, radio_record, checkbox_group_record, custom_radio_record,
                            custom_checkbox_group_record, check_radio, field_record, validate_value)

import re
import json
from pathlib import Path
from ollama_answers import select_answer, select_choice, select_option_ids, UNANSWERABLE, DECISIONS

FORM_DIAGNOSTICS = []
ANSWER_SOURCES = {}
FIELD_OPTIONS = {}


def _record_field(field, page_num, has_value, selected_option=None, valid=True, field_issue=False,
                  validation_message=''):
    question = str(field.get('question', ''))[:240]
    field_id = field.get('field_id') or field_record(question, field.get('type', 'unknown'),
                                                    [item.get('label', '') for item in field.get('options', [])])['field_id']
    decision = next((item for item in reversed(DECISIONS) if item.get('question') == question), None)
    options = [str(item.get('label', ''))[:100] for item in field.get('options', [])[:12]]
    if not options:
        options = FIELD_OPTIONS.get(question, [])[:12]
    if not options and decision:
        options = decision.get('options', [])[:12]
    if selected_option is None and decision and decision.get('selected_option') is not None:
        selected_option = decision['selected_option']
    source = ANSWER_SOURCES.get(question)
    if not source:
        source = 'ollama' if decision else ('existing' if has_value else 'none')
    required_field = bool(field.get('required'))
    outcome = 'invalid' if not valid else ('filled' if has_value else ('missing' if required_field else 'empty'))
    entry = {
        'field_id': field_id,
        'page': max(1, int(page_num)),
        'question': question,
        'field_type': str(field.get('type', 'unknown'))[:32],
        'answer_format': str(field.get('answer_format') or
                             (field.get('constraints') or {}).get('expected_format') or '')[:32],
        'required': required_field,
        'options': options,
        'selected_option': str(selected_option)[:120] if selected_option is not None else None,
        'has_value': bool(has_value),
        'source': source,
        'preset_key': decision.get('preset_key', '') if decision else '',
        'selector_reason': decision.get('reason', '') if decision else '',
        'elapsed_ms': decision.get('elapsed_ms', 0) if decision else 0,
        'outcome': outcome,
        'field_issue': bool(field_issue),
        'validation_message': str(validation_message)[:220],
    }
    for index, previous in enumerate(FORM_DIAGNOSTICS):
        if previous.get('field_id') == field_id and previous.get('page') == entry['page']:
            FORM_DIAGNOSTICS[index] = entry
            return
    if len(FORM_DIAGNOSTICS) < 40:
        FORM_DIAGNOSTICS.append(entry)


def _field_has_issue(question, issues):
    question = str(question).strip().casefold()
    return bool(question) and any(question in str(message).casefold() for message in issues)


def _capture_fields(modal, page_num, issues=()):
    """Capture field metadata and fill outcomes without recording free-text values."""
    seen_radios = set()
    seen_checkbox_groups = set()
    try:
        controls = modal.query_selector_all('input, textarea, select, [contenteditable="true"], [role="textbox"]')
    except Exception:
        controls = []
    for control in controls:
        try:
            if control.is_disabled():
                continue
            kind = (control.get_attribute('type') or '').lower()
            if not control.is_visible() and kind != 'radio':
                continue
            if kind in ('hidden', 'submit', 'button', 'image'):
                continue
            if kind == 'radio':
                name = control.get_attribute('name') or control.get_attribute('id') or str(id(control))
                if name in seen_radios:
                    continue
                seen_radios.add(name)
                group = [item for item in controls if (item.get_attribute('name') or item.get_attribute('id') or str(id(item))) == name]
                field = radio_record(group)
                field['required'] = field.get('required') or any(required(item) for item in group)
                selected = next((item.get('label') for item, radio in zip(field['options'], group) if radio.is_checked()), None)
                issue = _field_has_issue(field['question'], issues)
                validation_message = next((radio.evaluate("e => e.willValidate && !e.validity.valid ? e.validationMessage : ''")
                                           for radio in group if radio.evaluate("e => e.willValidate && !e.validity.valid")), '')
                _record_field(field, page_num, selected is not None, selected,
                              not issue and not validation_message, issue, validation_message)
                continue
            if kind == 'checkbox':
                group_handle = control.evaluate_handle("e => e.closest('fieldset,[role=group]')")
                group = group_handle.as_element()
                group_controls = group.query_selector_all("input[type='checkbox']") if group else []
                if len(group_controls) > 1:
                    field = checkbox_group_record(group_controls)
                    if field['field_id'] in seen_checkbox_groups:
                        continue
                    seen_checkbox_groups.add(field['field_id'])
                    selected = [option['label'] for option, checkbox in zip(field['options'], group_controls)
                                if checkbox.is_checked()]
                    issue = _field_has_issue(field['question'], issues)
                    _record_field(field, page_num, bool(selected), ', '.join(selected) or None,
                                  not issue, issue)
                    continue

            question = label(control)
            field = describe(control, question)
            selected = None
            has_value = False
            if control.evaluate("e => e.tagName === 'SELECT'"):
                selected = [option.inner_text().strip() for option in control.query_selector_all('option')
                            if option.is_selected() and option.get_attribute('value') != '' and not option.is_disabled()]
                selected = ', '.join(selected) or None
                has_value = bool(selected)
            elif kind == 'checkbox':
                has_value = control.is_checked()
                selected = 'Checked' if has_value else None
            else:
                # Do not include input, password, phone, or textarea values in logs.
                has_value = bool((control.input_value() if control.evaluate("e => 'value' in e") else control.inner_text()).strip())
            validation_message = control.evaluate('e => e.willValidate && !e.validity.valid ? e.validationMessage : ""')
            valid = not validation_message
            issue = _field_has_issue(question, issues)
            _record_field(field, page_num, has_value, selected, valid and not issue, issue, validation_message)
        except Exception:
            continue

    try:
        custom_controls = modal.query_selector_all('[role="combobox"], [role="radio"], [role="checkbox"]')
    except Exception:
        custom_controls = []
    seen_custom = set()
    for control in custom_controls:
        try:
            if not control.is_visible() or control.get_attribute('aria-disabled') == 'true':
                continue
            tag = control.evaluate('e => e.tagName')
            if tag in ('INPUT', 'SELECT', 'TEXTAREA'):
                continue
            role = control.get_attribute('role') or 'unknown'
            if role == 'radio':
                field = custom_radio_record(control)
                question = field['question']
                selected_index = field.pop('selected_index', -1)
                field.pop('group_id', None)
                selected = field['options'][selected_index]['label'] if 0 <= selected_index < len(field['options']) else None
                marker = field['field_id']
                if marker not in seen_custom:
                    seen_custom.add(marker)
                    validation_message = control.evaluate("""e => {
                      const g=e.closest('[role="radiogroup"],[role="group"],fieldset') || e;
                      if (g.getAttribute('aria-invalid') !== 'true' && e.getAttribute('aria-invalid') !== 'true') return '';
                      const id=g.getAttribute('aria-errormessage') || e.getAttribute('aria-errormessage') || g.getAttribute('aria-describedby') || e.getAttribute('aria-describedby');
                      return id ? (document.getElementById(id)?.innerText || '').trim() : 'Invalid radio selection';
                    }""")
                    issue = _field_has_issue(question, issues)
                    _record_field(field, page_num, selected is not None, selected,
                                  not issue and not validation_message, issue, validation_message)
                continue
            if role == 'checkbox':
                field = custom_checkbox_group_record(control)
                if len(field['options']) > 1:
                    marker = field['field_id']
                    if marker in seen_custom:
                        continue
                    seen_custom.add(marker)
                    selected_indices = field.pop('selected_indices', [])
                    selected = [field['options'][index]['label'] for index in selected_indices]
                    issue = _field_has_issue(field['question'], issues)
                    _record_field(field, page_num, bool(selected), ', '.join(selected) or None,
                                  not issue, issue)
                    continue
                field.pop('selected_indices', None)
            question = label(control)
            field = field_record(question, role, required=required(control))
            selected = control.get_attribute('aria-valuetext') or control.get_attribute('data-value')
            has_value = bool(selected or control.get_attribute('aria-checked') == 'true' or control.get_attribute('data-pyjob-filled') == 'true')
            issue = _field_has_issue(question, issues)
            validation_message = control.evaluate("""e => {
              if (e.getAttribute('aria-invalid') !== 'true') return '';
              const id=e.getAttribute('aria-errormessage') || e.getAttribute('aria-describedby');
              return id ? (document.getElementById(id)?.innerText || '').trim() : 'Invalid control';
            }""")
            _record_field(field, page_num, has_value, selected,
                          control.get_attribute('aria-invalid') != 'true' and not issue,
                          issue, validation_message)
        except Exception:
            continue


def words(value):
    return set(re.findall(r"[\w]+", str(value).casefold()))


def matching_option(answer, options):
    """Return a unique matching option, without treating Yes/No as substrings."""
    target = words(answer)
    exact = [i for i, label in enumerate(options) if words(label) == target]
    if len(exact) == 1:
        return exact[0]
    if target in ({"yes"}, {"no"}):
        prefix = next(iter(target))
        matches = [i for i, label in enumerate(options)
                   if re.match(r'^\s*' + prefix + r'\b', str(label), re.IGNORECASE)]
        return matches[0] if len(matches) == 1 else None
    if not target:
        return None
    matches = [i for i, label in enumerate(options) if target <= words(label)]
    return matches[0] if len(matches) == 1 else None


def label(control):
    return control.evaluate("""e => {
      const refs = (e.getAttribute('aria-labelledby') || '').split(/\\s+/)
        .map(id => document.getElementById(id)?.textContent || '').join(' ');
      return ([...(e.labels || [])].map(l => { const copy=l.cloneNode(true); copy.querySelectorAll('select,input,textarea').forEach(n=>n.remove()); return copy.textContent.trim(); }).join(' ') ||
        e.getAttribute('aria-label') || refs || e.getAttribute('placeholder') || e.getAttribute('title') || e.getAttribute('autocomplete') ||
        e.name || e.type || 'Unlabelled field').trim();
    }""")


def required(control):
    return control.evaluate("""e => e.required || e.getAttribute('aria-required') === 'true' ||
      [...(e.labels || [])].some(l => l.innerText.includes('*'))""")


def set_special_value(control, value, kind):
    """Set controls Playwright.fill does not support and emit normal form events."""
    if kind in {'range', 'color'}:
        control.evaluate("""(e, value) => {
          const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e), 'value')?.set;
          if (setter) setter.call(e, value); else e.value = value;
          e.dispatchEvent(new Event('input', {bubbles:true}));
          e.dispatchEvent(new Event('change', {bubbles:true}));
        }""", value)
    else:
        control.fill(value)


def control_value(control):
    """Read native inputs and ARIA/contenteditable text controls consistently."""
    return control.evaluate("e => ('value' in e ? e.value : (e.innerText || e.textContent || '')).trim()")


def configured_value(question, kind, profile, phone, lookup):
    if kind == 'tel' or words(question) & {'phone', 'telephone', 'mobile'} and 'country' not in words(question):
        return phone or None
    value = lookup(question, profile)
    if value is not None:
        return value
    keys = words(question)
    for aliases, key in (({'email', 'e-mail'}, 'email'), ({'location', 'city'}, 'location')):
        if keys & aliases:
            return profile.get(key)
    if keys <= {'full', 'name', 'your', 'legal', 'first', 'last'} and 'name' in keys:
        name = profile.get('name', '')
        if 'first' in keys:
            return name.split()[0] if name else None
        if 'last' in keys:
            return name.split()[-1] if name else None
        return name or None
    return None


def _preferred_autocomplete_value(question, profile, answer):
    """Prefer the canonical profile location over a shorter city alias."""
    keys = words(question)
    if keys & {'city', 'location'} and not keys & {'work', 'preferred', 'office', 'remote', 'relocation'}:
        canonical = profile.get('location')
        if isinstance(canonical, str) and canonical.strip():
            return canonical.strip()
    return answer


def _matching_autocomplete_option(question, answer, options, profile):
    """Prefer a unique literal match before fuzzy word matching suggestions."""
    keys = words(question)
    canonical = profile.get('location') if keys & {'city', 'location'} else None
    target = canonical if isinstance(canonical, str) and canonical.strip() else answer
    if isinstance(target, str) and target.strip():
        normalize = lambda value: re.sub(r'[^\w]+', ' ', str(value).casefold()).strip()
        literal = [i for i, option in enumerate(options) if normalize(option) == normalize(target)]
        if len(literal) == 1:
            return literal[0]
    return matching_option(answer, options) if answer is not None else None


def _numeric_salary_preset(question, profile):
    """Resolve numeric-only salary questions from explicit numeric salary facts."""
    keys = words(question)
    if 'salary' not in keys or not (keys & {'expectation', 'expectations', 'expected'}):
        return None
    if not keys & {'numeric', 'numerical', 'figure', 'number', 'only'}:
        return None
    answers = set()
    for section in ('prefill', 'screening_answers'):
        values = profile.get(section, {})
        if not isinstance(values, dict):
            continue
        for aliases, value in values.items():
            alias_keys = words(aliases)
            if 'salary' not in alias_keys or alias_keys & {'range', 'minimum', 'current', 'history', 'currency'}:
                continue
            if not alias_keys & {'expectation', 'expectations', 'annual', 'nzd'}:
                continue
            if isinstance(value, (str, int, float)) and re.fullmatch(r'\s*\d+(?:\.\d+)?\s*', str(value)):
                answers.add(str(value).strip())
    return answers.pop() if len(answers) == 1 else None


def _dedupe_option_controls(controls):
    """Drop duplicate autocomplete wrappers/labels while keeping their live element handles."""
    records, handles, seen_labels, seen_ids = [], [], set(), set()
    for control in controls:
        try:
            label_text = re.sub(r'\s+', ' ', control.inner_text()).strip()
            if not label_text:
                continue
            data_value = control.get_attribute('data-value') or ''
            key = (label_text.casefold(), data_value)
            if key in seen_labels:
                continue
            option_id = control.get_attribute('id') or f'o{len(records)}'
            if option_id in seen_ids:
                option_id = f'{option_id}-{len(records)}'
            seen_labels.add(key)
            seen_ids.add(option_id)
            records.append({'id': option_id, 'label': label_text, 'value': data_value})
            handles.append(control)
        except Exception:
            continue
    return records, handles


def _fill_fields_once(modal, page, profile, phone, lookup, resume_path=None, deterministic_lookup=None):
    issues = []
    # Existing uploaded CV selections remain untouched.
    resume = modal.query_selector("[componentkey='easyApplyUploadedResumeRef']")
    if resume:
        radios = resume.query_selector_all("input[type='radio']")
        if radios and not any(r.is_checked() for r in radios):
            if len(radios) == 1:
                radios[0].check()
            else:
                issues.append('Resume: choose an uploaded CV')
    else:
        upload = modal.query_selector("input[type='file']")
        if upload and resume_path and Path(resume_path).is_file():
            upload.set_input_files(str(resume_path))
        elif upload and required(upload):
            issues.append('Resume: no uploaded CV or replacement file available')

    seen_checkbox_groups = set()
    for control in modal.query_selector_all('input, textarea, select, [contenteditable="true"], [role="textbox"]'):
        kind = (control.get_attribute('type') or '').lower()
        if kind in ('hidden', 'file', 'radio', 'submit', 'button', 'reset', 'image', 'password') or not control.is_visible() or control.is_disabled():
            if kind == 'password' and required(control):
                issues.append(f'{label(control)}: password fields require dedicated secure handling')
            continue
        question = label(control)
        if control.evaluate("e => e.tagName === 'SELECT'"):
            field = describe(control, question)
            options = field['options']
            multiple = control.evaluate('e => e.multiple')
            current_values = control.evaluate("e => [...e.selectedOptions].filter(o => o.value !== '').map(o => o.value)")
            if current_values:
                continue
            choices = [item['label'] for item in options]
            answer = configured_value(question, kind, profile, phone, deterministic_lookup or lookup)
            selected_ids = []
            if multiple and isinstance(answer, (list, tuple, set)):
                for value in answer:
                    index = matching_option(value, choices)
                    if index is not None:
                        selected_ids.append(options[index]['id'])
                if len(selected_ids) != len(answer):
                    selected_ids = []
            elif not multiple and answer is not None:
                index = matching_option(answer, choices)
                if index is not None:
                    selected_ids = [options[index]['id']]
            if not selected_ids:
                selected_ids = select_option_ids(question, options, profile, 'select', field, multiple=multiple) or []
                if selected_ids:
                    ANSWER_SOURCES[question] = 'ollama'
            elif ANSWER_SOURCES.get(question) is None:
                ANSWER_SOURCES[question] = 'preset'
            option_by_id = {item['id']: item for item in options}
            values = [option_by_id[option_id].get('value', '') for option_id in selected_ids if option_id in option_by_id]
            if values:
                if multiple:
                    control.select_option(values=values)
                else:
                    control.select_option(value=values[0])
            elif required(control):
                issues.append(f'{question}: choose from ' + ', '.join(choices))
            continue
        if kind == 'checkbox':
            group_handle = control.evaluate_handle("e => e.closest('fieldset,[role=group]')")
            group = group_handle.as_element()
            group_controls = group.query_selector_all("input[type='checkbox']") if group else []
            if len(group_controls) > 1:
                field = checkbox_group_record(group_controls)
                marker = field['field_id']
                if marker in seen_checkbox_groups:
                    continue
                seen_checkbox_groups.add(marker)
                if any(item.is_checked() for item in group_controls):
                    continue
                question = field['question']
                options = field['options']
                answer = (deterministic_lookup or lookup)(question, profile)
                selected_ids = []
                if isinstance(answer, (list, tuple, set)):
                    labels = [item['label'] for item in options]
                    for value in answer:
                        index = matching_option(value, labels)
                        if index is not None:
                            selected_ids.append(options[index]['id'])
                    if len(selected_ids) != len(answer):
                        selected_ids = []
                if not selected_ids:
                    selected_ids = select_option_ids(question, options, profile, 'checkbox', field, multiple=True) or []
                    if selected_ids:
                        ANSWER_SOURCES[question] = 'ollama'
                elif ANSWER_SOURCES.get(question) is None:
                    ANSWER_SOURCES[question] = 'preset'
                selected_ids = set(selected_ids)
                for index, item in enumerate(options):
                    if item['id'] in selected_ids:
                        group_controls[index].check()
                if not selected_ids and field['required']:
                    issues.append(f'{question}: choose one or more options')
                continue
            answer = lookup(question, profile)
            truth = words(answer) if answer is not None else set()
            should_check = truth in ({'yes'}, {'true'}, {'agree'}, {'checked'}, {'accept'})
            should_uncheck = truth in ({'no'}, {'false'}, {'disagree'}, {'unchecked'})
            if should_check and not control.is_checked():
                control.check()
            elif should_uncheck and control.is_checked():
                control.uncheck()
            elif not should_check and not should_uncheck and required(control):
                issues.append(f'{question}: required checkbox needs an explicit answer')
            continue
        if control_value(control) and control.get_attribute('aria-autocomplete') not in ('list', 'both') and control.get_attribute('role') != 'combobox':
            continue

        is_autocomplete = control.get_attribute('role') == 'combobox' or control.get_attribute('aria-autocomplete') in ('list', 'both')
        answer = configured_value(question, kind, profile, phone,
                                  (deterministic_lookup or lookup) if is_autocomplete else lookup)
        if is_autocomplete:
            answer = _preferred_autocomplete_value(question, profile, answer)
        if answer is not None and ANSWER_SOURCES.get(question) in (None, 'none'):
            ANSWER_SOURCES[question] = 'profile'
        if answer is None or not str(answer).strip():
            ANSWER_SOURCES.setdefault(question, 'none')
            if required(control):
                issues.append(f'{question}: missing configured value')
            continue
        answer = str(answer)
        field = describe(control, question)
        invalid = validate_value(field, answer)
        if invalid:
            ANSWER_SOURCES[question] = 'invalid-preset'
            if required(control):
                issues.append(f'{question}: {invalid}')
            continue
        set_special_value(control, answer, kind)

        if is_autocomplete:
            control.fill("")
            control.type(answer, delay=80)
            page.wait_for_timeout(2500)
            list_id = control.get_attribute('aria-controls') or control.get_attribute('aria-owns')
            suggestions = []
            if list_id:
                container = page.locator('[id=' + json.dumps(list_id) + ']')
                suggestions = container.locator('[role="option"]').element_handles()
                if not suggestions:
                    suggestions = container.locator('li').element_handles()
            else:
                suggestions = page.query_selector_all('[role="option"]')
            suggestions = [s for s in suggestions if s.is_visible() and s.get_attribute('aria-disabled') != 'true']
            option_records, suggestions = _dedupe_option_controls(suggestions)
            FIELD_OPTIONS[question] = [item['label'] for item in option_records]
            option_labels = [item['label'] for item in option_records]
            selected_ids = []
            index = _matching_autocomplete_option(question, answer, option_labels, profile)
            if index is not None:
                selected_ids = [option_records[index]['id']]
            elif option_records:
                selected_ids = select_option_ids(question, option_records, profile, 'combobox', field) or []
                if selected_ids:
                    ANSWER_SOURCES[question] = 'ollama'
            selected_id = selected_ids[0] if selected_ids else None
            selected_index = next((i for i, item in enumerate(option_records) if item['id'] == selected_id), None)
            if selected_index is not None:
                suggestions[selected_index].click()
            else:
                issues.append(f'{question}: no matching autocomplete suggestion')

        control.dispatch_event("change")
        control.evaluate("e => e.blur()")

    seen = set()
    for radio in modal.query_selector_all("input[type='radio']"):
        name = radio.get_attribute('name') or radio.get_attribute('id')
        if name in seen:
            continue
        seen.add(name)
        group = [r for r in modal.query_selector_all("input[type='radio']") if (r.get_attribute('name') or r.get_attribute('id')) == name]
        if any(r.is_checked() for r in group):
            continue
        field = radio_record(group)
        question = field['question']
        options = [option['label'] for option in field['options']]
        answer = (deterministic_lookup or lookup)(question, profile)
        index = matching_option(answer, options) if answer is not None else None
        selected_ids = [field['options'][index]['id']] if index is not None else []
        if index is None:
            selected_ids = select_option_ids(question, field['options'], profile, 'radio', field) or []
            index = next((i for i, option in enumerate(field['options']) if option['id'] in selected_ids), None)
        if index is not None:
            ANSWER_SOURCES[question] = 'ollama' if answer is None else 'preset'
            check_radio(group[index])
        else:
            ANSWER_SOURCES.setdefault(question, 'ollama' if any(item.get('question') == question for item in DECISIONS) else 'none')
            if field.get('required'):
                issues.append(f"{question}: choose from " + ", ".join(label(r) for r in group))

    # Native validation catches email/number formats, min/max, and required tel fields.
    for control in modal.query_selector_all('input,textarea,select,[contenteditable="true"],[role="textbox"]'):
        if not control.is_visible() or control.is_disabled():
            continue
        error = control.evaluate("e => e.willValidate && !e.validity.valid ? e.validationMessage : ''")
        if error:
            issues.append(f'{label(control)}: {error}')
    for error in modal.query_selector_all('[role="alert"], .artdeco-inline-feedback--error, [data-test-form-element-error]'):
        if error.is_visible() and error.inner_text().strip():
            issues.append(error.inner_text().strip())
    return list(dict.fromkeys(issues))


def fill_fields(modal, page, profile, phone, lookup, resume_path=None, page_num=1):
    """Rescan conditional fields until the form structure stops changing."""
    if page_num == 1:
        FORM_DIAGNOSTICS.clear()
        ANSWER_SOURCES.clear()
        FIELD_OPTIONS.clear()
        UNANSWERABLE.clear()
        DECISIONS.clear()
    field_context = {}
    deterministic_lookup = lookup
    def lookup(question, answers):
        numeric_salary = _numeric_salary_preset(question, answers)
        if numeric_salary is not None:
            ANSWER_SOURCES[question] = 'preset'
            return numeric_salary
        answer = deterministic_lookup(question, answers)
        if answer is not None:
            ANSWER_SOURCES[question] = 'preset'
            return answer
        answer = select_answer(question, answers, field_context.get(question))
        ANSWER_SOURCES[question] = 'ollama' if answer is not None or any(item.get('question') == question for item in DECISIONS) else 'none'
        return answer

    issues = []
    for _ in range(4):
        before = modal.evaluate("e => e.innerHTML")
        for control in modal.query_selector_all('input,textarea,select,[contenteditable="true"],[role="textbox"],[role="combobox"],[role="radio"],[role="checkbox"]'):
            if control.is_visible():
                if control.get_attribute('role') == 'radio':
                    field = custom_radio_record(control)
                    field_context[field['question']] = field
                else:
                    question = label(control)
                    field_context[question] = describe(control, question)
        issues = _fill_fields_once(modal, page, profile, phone, lookup, resume_path, deterministic_lookup)
        seen_custom_radios = set()
        for control in modal.query_selector_all('[role="combobox"]:not(input):not(select),[role="radio"]:not(input),[role="checkbox"]:not(input)'):
            if not control.is_visible() or control.get_attribute('aria-disabled') == 'true':
                continue
            role = control.get_attribute('role')
            if role == 'combobox':
                if control.get_attribute('data-pyjob-filled') == 'true':
                    continue
                question = label(control)
                answer = deterministic_lookup(question, profile)
                answer = _preferred_autocomplete_value(question, profile, answer)
                control.click()
                page.wait_for_timeout(300)
                list_id = control.get_attribute('aria-controls') or control.get_attribute('aria-owns')
                options = []
                if list_id:
                    container = page.locator('[id=' + json.dumps(list_id) + ']')
                    options = container.locator('[role="option"]').element_handles()
                    if not options:
                        options = container.locator('li').element_handles()
                else:
                    options = modal.query_selector_all('[role="option"]')
                options = [option for option in options if option.is_visible() and option.get_attribute('aria-disabled') != 'true']
                option_records, options = _dedupe_option_controls(options)
                FIELD_OPTIONS[question] = [item['label'] for item in option_records]
                option_labels = [option['label'] for option in option_records]
                index = _matching_autocomplete_option(question, answer, option_labels, profile)
                selected_ids = [option_records[index]['id']] if index is not None else []
                if index is None:
                    selected_ids = select_option_ids(question, option_records, profile, 'combobox',
                                                     describe(control, question)) or []
                    index = next((i for i, option in enumerate(option_records) if option['id'] in selected_ids), None)
                if index is not None:
                    ANSWER_SOURCES[question] = 'ollama' if answer is None else 'preset'
                    options[index].click()
                    control.evaluate("e => e.setAttribute('data-pyjob-filled','true')")
                else:
                    if required(control):
                        issues.append(f'{question}: no unique matching option')
                    page.keyboard.press('Escape')
            elif role == 'radio':
                field = custom_radio_record(control)
                question = field['question']
                marker = field['field_id']
                if marker in seen_custom_radios:
                    continue
                seen_custom_radios.add(marker)
                group = control.evaluate_handle("e => e.closest('[role=radiogroup],[role=group],fieldset') || e.parentElement")
                element = group.as_element()
                radio_controls = element.query_selector_all('[role="radio"]') if element else [control]
                if any(item.get_attribute('aria-checked') == 'true' or item.get_attribute('aria-selected') == 'true' for item in radio_controls):
                    continue
                option_records = field['options']
                option_labels = [item['label'] for item in option_records]
                answer = deterministic_lookup(question, profile)
                index = matching_option(answer, option_labels) if answer is not None else None
                selected_ids = [option_records[index]['id']] if index is not None else []
                if index is None:
                    selected_ids = select_option_ids(question, option_records, profile, 'radio', field) or []
                    index = next((i for i, option in enumerate(option_records) if option['id'] in selected_ids), None)
                if index is not None:
                    radio_controls[index].click()
                    ANSWER_SOURCES[question] = 'ollama' if answer is None else 'preset'
                elif field['required']:
                    issues.append(f'{question}: choose from ' + ', '.join(option_labels))
            elif role == 'checkbox':
                field = custom_checkbox_group_record(control)
                question = field['question']
                if len(field['options']) > 1:
                    marker = field['field_id']
                    if marker in seen_custom_radios:
                        continue
                    seen_custom_radios.add(marker)
                    group_handle = control.evaluate_handle("e => e.closest('[role=group],fieldset') || e.parentElement")
                    element = group_handle.as_element()
                    boxes = element.query_selector_all('[role="checkbox"]') if element else [control]
                    if field.get('selected_indices'):
                        continue
                    answer = deterministic_lookup(question, profile)
                    option_labels = [item['label'] for item in field['options']]
                    selected_ids = []
                    if isinstance(answer, (list, tuple, set)):
                        for value in answer:
                            index = matching_option(value, option_labels)
                            if index is not None:
                                selected_ids.append(field['options'][index]['id'])
                        if len(selected_ids) != len(answer):
                            selected_ids = []
                    if not selected_ids:
                        selected_ids = select_option_ids(question, field['options'], profile, 'checkbox', field, multiple=True) or []
                    for index, option in enumerate(field['options']):
                        if option['id'] in selected_ids:
                            boxes[index].click()
                    if selected_ids:
                        ANSWER_SOURCES[question] = 'ollama' if answer is None else 'preset'
                    elif field['required']:
                        issues.append(f'{question}: choose one or more options')
                else:
                    question = label(control)
                    answer = lookup(question, profile)
                    truth = words(answer) if answer is not None else set()
                    checked = control.get_attribute('aria-checked') == 'true'
                    if truth in ({'yes'}, {'true'}, {'agree'}, {'checked'}, {'accept'}) and not checked:
                        control.click()
                        ANSWER_SOURCES[question] = ANSWER_SOURCES.get(question, 'preset')
                    elif truth in ({'no'}, {'false'}, {'disagree'}, {'unchecked'}) and checked:
                        control.click()
                        ANSWER_SOURCES[question] = ANSWER_SOURCES.get(question, 'preset')
                    elif truth not in ({'yes'}, {'true'}, {'agree'}, {'checked'}, {'accept'},
                                       {'no'}, {'false'}, {'disagree'}, {'unchecked'}) and required(control):
                        issues.append(f'{question}: requires a configured answer')
        page.wait_for_timeout(150)
        if modal.evaluate("e => e.innerHTML") == before:
            _capture_fields(modal, page_num, issues)
            if issues:
                reasons = [f"Unanswerable question: {question} — {reason}"
                           for question, reason in UNANSWERABLE.items()
                           if any(question in issue for issue in issues)]
                issues = reasons + issues
            return list(dict.fromkeys(issues))
    _capture_fields(modal, page_num, issues)
    return list(dict.fromkeys(issues + ['Form kept changing; review newly revealed fields']))
