"""Fill application controls from configured facts and report unresolved fields."""
from field_contract import describe, radio_record, check_radio, field_record

import re
import json
from pathlib import Path
from ollama_answers import select_answer, select_choice, UNANSWERABLE, DECISIONS

FORM_DIAGNOSTICS = []
ANSWER_SOURCES = {}


def _record_field(field, page_num, has_value, selected_option=None, valid=True, field_issue=False):
    question = str(field.get('question', ''))[:240]
    field_id = field.get('field_id') or field_record(question, field.get('type', 'unknown'),
                                                    [item.get('label', '') for item in field.get('options', [])])['field_id']
    decision = next((item for item in reversed(DECISIONS) if item.get('question') == question), None)
    options = [str(item.get('label', ''))[:100] for item in field.get('options', [])[:12]]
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
    try:
        controls = modal.query_selector_all('input, textarea, select')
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
                field['required'] = any(required(item) for item in group)
                selected = next((item.get('label') for item, radio in zip(field['options'], group) if radio.is_checked()), None)
                issue = _field_has_issue(field['question'], issues)
                _record_field(field, page_num, selected is not None, selected, not issue, issue)
                continue

            question = label(control)
            field = describe(control, question)
            selected = None
            has_value = False
            if control.evaluate("e => e.tagName === 'SELECT'"):
                options = []
                for option in control.query_selector_all('option'):
                    if option.get_attribute('value') == '' or option.is_disabled():
                        continue
                    item = {'id': f'o{len(options)}', 'label': option.inner_text().strip()[:100]}
                    options.append(item)
                    if option.is_selected():
                        selected = item['label']
                field['options'] = options[:12]
                has_value = selected is not None
            elif kind == 'checkbox':
                has_value = control.is_checked()
                selected = 'Checked' if has_value else None
            else:
                # Do not include input, password, phone, or textarea values in logs.
                has_value = bool(control.input_value().strip())
            valid = control.evaluate('e => !e.willValidate || e.validity.valid')
            issue = _field_has_issue(question, issues)
            _record_field(field, page_num, has_value, selected, valid and not issue, issue)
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
                group = control.evaluate_handle('e => e.closest("[role=radiogroup], [role=group], fieldset")')
                group_el = group.as_element()
                question = label(group_el) if group_el else label(control)
                rows = control.evaluate('e => { const g=e.closest("[role=radiogroup], [role=group], fieldset"); const a=g ? [...g.querySelectorAll("[role=radio]")] : [e]; return {question:(g?.getAttribute("aria-label") || g?.innerText || "").trim(), options:a.map(x=>(x.getAttribute("aria-label") || x.innerText || "").trim()), selected:a.findIndex(x=>x.getAttribute("aria-checked")==="true" || x.getAttribute("aria-selected")==="true")}; }')
                question = (rows.get('question') or question)[:240]
                field = field_record(question, 'radio', rows.get('options', [])[:12], required=required(group_el) if group_el else required(control))
                selected_index = rows.get('selected', -1)
                selected = rows['options'][selected_index] if 0 <= selected_index < len(rows.get('options', [])) else None
                marker = field['field_id']
                if marker not in seen_custom:
                    seen_custom.add(marker)
                    issue = _field_has_issue(question, issues)
                    _record_field(field, page_num, selected is not None, selected, not issue, issue)
                continue
            question = label(control)
            field = field_record(question, role, required=required(control))
            selected = control.get_attribute('aria-valuetext') or control.get_attribute('data-value')
            has_value = bool(selected or control.get_attribute('aria-checked') == 'true' or control.get_attribute('data-pyjob-filled') == 'true')
            issue = _field_has_issue(question, issues)
            _record_field(field, page_num, has_value, selected, control.get_attribute('aria-invalid') != 'true' and not issue, issue)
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
    if target in ({"yes"}, {"no"}) or not target:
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


def _fill_fields_once(modal, page, profile, phone, lookup, resume_path=None):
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

    for control in modal.query_selector_all("input, textarea, select"):
        kind = (control.get_attribute('type') or '').lower()
        if kind in ('hidden', 'file', 'radio', 'submit', 'button') or not control.is_visible() or control.is_disabled():
            continue
        question = label(control)
        if kind == 'checkbox':
            if not control.is_checked() and required(control):
                answer = lookup(question, profile)
                if answer is not None and words(answer) in ({'yes'}, {'true'}, {'agree'}):
                    control.check()
                else:
                    issues.append(f'{question}: required checkbox needs an explicit answer')
            continue
        if control.input_value().strip() and control.get_attribute('aria-autocomplete') not in ('list', 'both') and control.get_attribute('role') != 'combobox':
            continue
        answer = configured_value(question, kind, profile, phone, lookup)
        if answer is not None and ANSWER_SOURCES.get(question) in (None, 'none'):
            ANSWER_SOURCES[question] = 'profile'
        if control.evaluate("e => e.tagName === 'SELECT'"):
            choices = [o.inner_text() for o in control.query_selector_all('option')
                       if o.get_attribute('value') != '' and not o.is_disabled()]
            selected = select_choice(question, choices, profile) if matching_option(answer, choices) is None else None
            if selected is not None or any(item.get('question') == question for item in DECISIONS):
                ANSWER_SOURCES[question] = 'ollama'
            if selected is not None:
                answer = selected
        if answer is None or not str(answer).strip():
            ANSWER_SOURCES.setdefault(question, 'none')
            if required(control):
                issues.append(f'{question}: missing configured value')
            continue
        answer = str(answer)
        if control.evaluate("e => e.tagName === 'SELECT'"):
            options = control.query_selector_all('option')
            candidates = [o for o in options if o.get_attribute('value') != '' and not o.is_disabled()]
            index = matching_option(answer, [o.inner_text() for o in candidates])
            if index is None:
                ANSWER_SOURCES.setdefault(question, 'ollama' if any(item.get('question') == question for item in DECISIONS) else 'none')
                if required(control):
                    issues.append(f"{question}: choose from " + ", ".join(o.inner_text() for o in candidates))
                continue
            control.select_option(value=candidates[index].get_attribute('value') or candidates[index].inner_text())
        else:
            control.fill(answer)

            if control.get_attribute('role') == 'combobox' or control.get_attribute('aria-autocomplete') in ('list', 'both'):
                control.fill("")
                control.type(answer, delay=80)
                page.wait_for_timeout(2500)
                list_id = control.get_attribute('aria-controls') or control.get_attribute('aria-owns')
                suggestions = page.query_selector_all('[role="option"]')
                if list_id:
                    suggestions = page.locator('[id=' + json.dumps(list_id) + '] [role="option"], [id=' + json.dumps(list_id) + '] li').element_handles()
                suggestions = [s for s in suggestions if s.is_visible()]
                if not suggestions and words(question) & {'city', 'location'}:
                    suggestions = page.get_by_text(profile.get('location', answer), exact=True).element_handles()
                    suggestions = [s for s in suggestions if s.is_visible()]
                index = matching_option(answer, [s.inner_text() for s in suggestions])
                if index is None and words(question) & {'city', 'location'}:
                    index = matching_option(profile.get('location', ''), [s.inner_text() for s in suggestions])
                if index is None and suggestions and words(question) & {'city', 'location'}:
                    exact = [i for i, suggestion in enumerate(suggestions)
                             if words(suggestion.inner_text()) == words(profile.get('location', ''))]
                    if exact:
                        index = exact[-1]
                if index is not None:
                    suggestions[index].click()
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
        answer = lookup(question, profile)
        index = matching_option(answer, options) if answer is not None else None
        if index is None:
            choice = select_choice(question, options, profile, "radio")
            index = options.index(choice) if choice in options else None
            if choice is not None or any(item.get('question') == question for item in DECISIONS):
                ANSWER_SOURCES[question] = 'ollama'
        if index is not None:
            ANSWER_SOURCES.setdefault(question, 'profile')
            check_radio(group[index])
        else:
            ANSWER_SOURCES.setdefault(question, 'ollama' if any(item.get('question') == question for item in DECISIONS) else 'none')
            issues.append(f"{question}: choose from " + ", ".join(label(r) for r in group))

    # Native validation catches email/number formats, min/max, and required tel fields.
    for control in modal.query_selector_all('input,textarea,select'):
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
        UNANSWERABLE.clear()
        DECISIONS.clear()
    field_context = {}
    deterministic_lookup = lookup
    def lookup(question, answers):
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
        for control in modal.query_selector_all('input,textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'):
            if control.is_visible():
                question = label(control)
                field_context[question] = describe(control, question)
        issues = _fill_fields_once(modal, page, profile, phone, lookup, resume_path)
        for control in modal.query_selector_all('[role="combobox"]:not(input):not(select),[role="radio"]:not(input),[role="checkbox"]:not(input)'):
            if not control.is_visible() or control.get_attribute('aria-disabled') == 'true':
                continue
            role = control.get_attribute('role')
            if role == 'combobox':
                if control.get_attribute('data-pyjob-filled') == 'true':
                    continue
                question = label(control)
                answer = lookup(question, profile)
                control.click()
                page.wait_for_timeout(300)
                list_id = control.get_attribute('aria-controls') or control.get_attribute('aria-owns')
                options = page.locator('[id=' + json.dumps(list_id) + '] [role="option"], [id=' + json.dumps(list_id) + '] li').element_handles() if list_id else modal.query_selector_all('[role="option"]')
                options = [option for option in options if option.is_visible() and option.get_attribute('aria-disabled') != 'true']
                option_labels = [option.inner_text() for option in options]
                index = matching_option(answer, option_labels) if answer is not None else None
                if index is None:
                    selected = select_choice(question, option_labels, profile, "combobox")
                    index = option_labels.index(selected) if selected in option_labels else None
                    ANSWER_SOURCES[question] = 'ollama' if index is not None or any(item.get('question') == question for item in DECISIONS) else 'none'
                if index is None:
                    issues.append(f'{question}: no unique matching option')
                    page.keyboard.press('Escape')
                else:
                    options[index].click()
                    control.evaluate("e => e.setAttribute('data-pyjob-filled','true')")
            elif control.get_attribute('aria-checked') != 'true':
                group = control.evaluate_handle("e => e.closest('[role=radiogroup],[role=group],fieldset')")
                element = group.as_element()
                question = label(element) if element else label(control)
                answer = lookup(question, profile)
                option = label(control)
                if answer is not None and (words(answer) == words(option) or role == 'checkbox' and words(answer) in ({'yes'}, {'true'})):
                    control.click()
                    ANSWER_SOURCES[question] = ANSWER_SOURCES.get(question, 'preset')
                elif required(control) or element and required(element):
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
