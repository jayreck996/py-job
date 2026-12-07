"""Map unfamiliar questions to existing presets using local Ollama JSON output.

Prompt maintenance: Do not extend or expand the introductory prompt sent to
Ollama. Keep it to the single instruction below; implement deterministic
format, type, and validation requirements in Python or the JSON schema.
"""
from input_contract import adapt_field, clean_text, field_record, sanitize_json, validate_value

import json
import re
import time
import urllib.request
from functools import lru_cache
from decimal import Decimal, InvalidOperation

UNANSWERABLE = {}
DECISIONS = []

MODEL = "qwen2.5:7b"
BASE_SCHEMA = {
    "type": "object",
    "properties": {
        "field_id": {"type": "string"},
        "preset_key": {"type": ["string", "null"]},
        "needs_review": {"type": "boolean", "enum": [False]},
    },
    "required": ["field_id", "preset_key", "needs_review"],
    "additionalProperties": False,
}
MAX_OLLAMA_REQUEST_BYTES = 2_000_000
MAX_OLLAMA_RESPONSE_BYTES = 64_000

_FILTER_STOP = {
    "a", "an", "the", "is", "are", "do", "does", "did", "have", "has",
    "you", "your", "how", "many", "what", "which", "this", "that",
    "of", "to", "in", "for", "with", "and", "or", "not", "as",
    "be", "it", "us", "we", "please", "if", "any",
}
_FILTER_TOP_N = 25
# Questions that phrase an expected unit in the label ("in months", "in NZD")
# should use numeric presets even when the HTML input type is text, to prevent
# Ollama from picking a text preset (e.g. "Immediately") over the numeric one.
_NUMERIC_Q_RE = re.compile(
    r'\bin\s+months\b|\bin\s+years\b|\bin\s+days\b|\bin\s+lpa\b|\bin\s+lakhs?\b'
    r'|\bin\s+nzd\b|\bper\s+month\b|\bper\s+year\b'
    r'|\(\s*\d+\s*[-–]\s*\d+\s*\)',   # rating scales like (1–10), (1-5)
    re.IGNORECASE,
)


def _json_object_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError("invalid JSON constant")


def _output_schema(field, preset_ids, choice_ids):
    """Build an output contract specific to a scalar or choice field."""
    schema = json.loads(json.dumps(BASE_SCHEMA))
    schema["properties"]["field_id"]["enum"] = [field["field_id"]]
    schema["properties"]["preset_key"]["enum"] = [None, *preset_ids]
    if choice_ids:
        multiple = str(field.get("constraints", {}).get("multiple", "")).lower() in ("true", "1")
        schema["properties"]["selected_option_ids"] = {
            "type": "array",
            "items": {"type": "string", "enum": list(choice_ids)},
            "uniqueItems": True,
            # Empty is allowed in the wire schema for needs_review=true;
            # successful single-choice answers are checked for one ID below.
            "minItems": 0,
        }
        if not multiple:
            schema["properties"]["selected_option_ids"]["maxItems"] = 1
        schema["required"].append("selected_option_ids")
    return schema


def preset_bank(profile):
    result = {}
    def flatten(value, prefix=""):
        if isinstance(value, dict):
            for key, item in value.items():
                flatten(item, f"{prefix}.{key}" if prefix else str(key))
        elif value is not None:
            result[prefix] = value
    flatten(profile)
    return result


def numeric_preset_bank(profile):
    """Expose numeric facts as pure numeric candidates; Ollama selects by question context."""
    excluded = {'phone', 'mobile', 'telephone', 'tel', 'email', 'postcode', 'zipcode', 'zip'}
    candidates = {}
    for key, value in preset_bank(profile).items():
        alias = set(re.findall(r'\w+', str(key).casefold()))
        if alias & excluded:
            continue
        if isinstance(value, bool) or value is None:
            continue
        # Capture ordinary numbers and compact magnitudes (50k, 1.2m). For
        # ranges such as 50-70k, apply the suffix to both endpoints.
        text = str(value)
        found = list(re.finditer(r'(?<![\w.])([+-]?\d[\d,]*(?:\.\d+)?)(\s*[kKmMbB])?(?!\w)', text))
        expanded = []
        for index, match in enumerate(found):
            suffix = (match.group(2) or '').strip().casefold()
            if suffix in ('k', 'm', 'b'):
                multiplier = {'k': Decimal(1000), 'm': Decimal(1000000), 'b': Decimal(1000000000)}[suffix]
                raw = match.group(1).replace(',', '').strip()
                try:
                    expanded.append(Decimal(raw) * multiplier)
                except (InvalidOperation, ValueError):
                    continue
            else:
                raw = match.group(1).replace(',', '').strip()
                try:
                    number = Decimal(raw)
                except (InvalidOperation, ValueError):
                    continue
                # A range like 50-70k means 50,000 to 70,000.
                next_suffix = (found[index + 1].group(2) or '').strip().casefold() if index + 1 < len(found) else ''
                gap = text[match.end():found[index + 1].start()] if index + 1 < len(found) else ''
                if next_suffix in ('k', 'm', 'b') and re.fullmatch(r'\s*[-–—]\s*', gap):
                    number *= {'k': Decimal(1000), 'm': Decimal(1000000), 'b': Decimal(1000000000)}[next_suffix]
                expanded.append(number)
        for index, number in enumerate(expanded):
            if not number.is_finite():
                continue
            suffix = f" [number {index + 1} of {len(expanded)}]" if len(expanded) > 1 else ""
            candidates[key + suffix] = format(number, 'f')
    return candidates


def select_answer(question, profile, field=None):
    started = time.monotonic()
    result, cached = _select_result(question, json.dumps(profile, sort_keys=True), (),
                                    json.dumps(field or field_record(question), sort_keys=True))
    if "answer" not in result:
        UNANSWERABLE[question] = result.get("reason", "No validated preset answer")
    if not cached or not any(item.get('question') == question for item in DECISIONS):
        _record_decision(question, (field or {}).get("type", "text"), (), result, started,
                         field=field, profile=profile)
    return result.get("answer")


def select_choice(question, options, profile, field_type="select", field=None):
    """Compatibility helper returning one selected label for single-choice controls."""
    ids = select_option_ids(question, options, profile, field_type, field, multiple=False)
    if not ids:
        return None
    normalized = field_record(question, field_type, options,
                              required=(field or {}).get("required", False),
                              constraints=(field or {}).get("constraints", {}),
                              section_context=(field or {}).get("section_context", ""),
                              question_source=(field or {}).get("question_source", "unknown"))
    return next((item['label'] for item in normalized['options'] if item['id'] == ids[0]), None)


def select_option_ids(question, options, profile, field_type="select", field=None, multiple=False):
    """Return validated option IDs; labels may repeat without making IDs ambiguous."""
    started = time.monotonic()
    metadata = field or {}
    constraints = dict(metadata.get("constraints", {}))
    if multiple:
        constraints['multiple'] = True
    contract = field_record(question, field_type, options,
                            required=metadata.get("required", False),
                            constraints=constraints,
                            section_context=metadata.get("section_context", ""),
                            question_source=metadata.get("question_source", "unknown"))
    option_ids = tuple(item['id'] for item in contract['options'])
    if not option_ids:
        result = {"reason": "No selectable options were extracted from this field"}
        UNANSWERABLE[question] = result['reason']
        _record_decision(question, field_type, contract['options'], result, started)
        return None
    result, cached = _select_result(question, json.dumps(profile, sort_keys=True), option_ids,
                                    json.dumps(contract, sort_keys=True))
    if "selected_option_ids" not in result:
        UNANSWERABLE[question] = result.get("reason", "No validated matching option")
    if not cached or not any(item.get('question') == question for item in DECISIONS):
        _record_decision(question, field_type, contract['options'], result, started)
    return result.get("selected_option_ids")


def _select_result(*args):
    hits = _select.cache_info().hits
    result = _select(*args)
    return result, _select.cache_info().hits > hits


def _record_decision(question, field_type, options, result, started, field=None, profile=None):
    """Keep a bounded, answer-safe trace for a later needs-review log entry."""
    reason = result.get("reason", "")
    if result.get("needs_review") is True and not reason:
        reason = "Ollama could not validate an answer from the presets"
    answer_format = (field or {}).get('answer_format') or ((field or {}).get('constraints') or {}).get('expected_format') or ''
    DECISIONS.append({
        "question": str(question)[:240],
        "field_type": str(field_type)[:32],
        "options": [str(option.get('label', '') if isinstance(option, dict) else option)[:100] for option in options[:12]],
        "source": "ollama",
        "answer_format": str(answer_format)[:32],
        "numeric_candidate_count": len(numeric_preset_bank(profile)) if profile is not None and answer_format == 'number' else 0,
        # Log the stable profile key rather than an opaque p### index. The
        # index changes whenever the preset bank changes, which hid wrong picks.
        "preset_key": str(result.get("preset_source") or result.get("preset_key") or "")[:160],
        "selected_option": str(result["selected_option"])[:120] if result.get("selected_option") is not None else None,
        "selected_options": [str(value)[:120] for value in result.get("selected_options", [])[:12]],
        "selected_option_ids": result.get("selected_option_ids", [])[:12],
        "answer_available": "answer" in result or bool(result.get("selected_option_ids")),
        "reason": str(reason)[:180],
        "elapsed_ms": max(0, int((time.monotonic() - started) * 1000)),
    })


@lru_cache(maxsize=128)
def _select(question, serialized, choices, serialized_field=None):
    field = adapt_field(json.loads(serialized_field) if serialized_field else field_record(question, "select" if choices else "text", choices))
    profile = json.loads(serialized)
    _force_numeric = field.get('answer_format') == 'number' or bool(_NUMERIC_Q_RE.search(question))
    available_presets = numeric_preset_bank(profile) if _force_numeric else preset_bank(profile)
    if _force_numeric and not available_presets:
        return {"reason": "No relevant single-number preset candidates were available"}
    if len(available_presets) > _FILTER_TOP_N:
        _ctx_words = (
            set(re.findall(r"\w+", question.casefold()))
            | set(re.findall(r"\w+", field.get("section_context", "").casefold()))
        ) - _FILTER_STOP
        scored = sorted(
            available_presets.items(),
            key=lambda kv: len(set(re.findall(r"\w+", str(kv[0]).casefold())) & _ctx_words),
            reverse=True,
        ) if _ctx_words else list(available_presets.items())
        available_presets = dict(scored[:_FILTER_TOP_N])
    presets = {f"p{i}": {"source": clean_text(key, 1000), "value": sanitize_json(value)}
               for i, (key, value) in enumerate(available_presets.items())}
    if not question.strip() or question.startswith("Unanswered "):
        return {"reason": "Question text could not be extracted"}
    option_by_id = {item['id']: item for item in field.get('options', [])}
    choice_ids = tuple(choices) if serialized_field else tuple(item['id'] for item in field.get('options', []))
    if choices and (any(not isinstance(item.get('label'), str) or not item['label'].strip() for item in option_by_id.values())
                    or len(set(choice_ids)) != len(choice_ids)
                    or any(option_id not in option_by_id for option_id in choice_ids)):
        return {"reason": "Choices are empty or duplicated; inspect form extraction"}
    if choices and not serialized_field and (any(not isinstance(c, str) or not c.strip() for c in choices)
                                                or len(set(choices)) != len(choices)):
        return {"reason": "Choices are empty or duplicated; inspect form extraction"}
    # Choice labels may repeat; IDs are stable and their cardinality is part of
    # the schema. Scalar fields do not have choice-shaped output properties.
    schema = _output_schema(field, list(presets), choice_ids)
    payload = {
        "model": MODEL,
        "stream": False,
        "format": schema,
        "options": {"temperature": 0, "num_ctx": 16384},
        "messages": [
            {"role": "system", "content": (
                "Answer the application question using only the supplied presets. Choose the most relevant preset and use its answer for this question."
            )},
            {"role": "user", "content": json.dumps(
                {"field": field, "presets": presets}, ensure_ascii=False, allow_nan=False)},
        ],
    }
    try:
        request_body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(request_body) > MAX_OLLAMA_REQUEST_BYTES:
            return {"reason": "Sanitized Ollama request exceeds the safe size limit"}
        request = urllib.request.Request(
            "http://127.0.0.1:11434/api/chat",
            data=request_body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            envelope = json.load(response)
        content = envelope.get("message", {}).get("content") if isinstance(envelope, dict) else None
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_OLLAMA_RESPONSE_BYTES:
            return {"reason": "Ollama response is missing or exceeds the safe size limit"}
        result = json.loads(content, object_pairs_hook=_json_object_no_duplicates,
                            parse_constant=_reject_json_constant)
        if not isinstance(result, dict):
            return {"reason": "Ollama returned an invalid response"}
        expected_keys = set(schema["required"])
        if set(result) != expected_keys or type(result.get("needs_review")) is not bool:
            return {"reason": "Ollama response does not match the required JSON contract"}
        if result.get("field_id") != field["field_id"]:
            return {"reason": "Response belongs to a different field"}
        if result.get("needs_review") is not False:
            return {"reason": "Ollama could not validate an answer from the presets"}
        key = result.get("preset_key")
        if not isinstance(key, str) or key not in presets:
            return {"reason": "Ollama selected an unknown preset ID"}
        option = result.get("selected_option")
        if choices:
            selected_ids = result.get("selected_option_ids")
            if not isinstance(selected_ids, list) or any(not isinstance(item, str) for item in selected_ids):
                return {"reason": "Ollama returned malformed option IDs"}
            if len(selected_ids) != len(set(selected_ids)) or any(item not in choice_ids for item in selected_ids):
                return {"reason": "Ollama selected an unavailable option ID"}
            is_multiple = str(field.get("constraints", {}).get("multiple", "")).lower() in ("true", "1")
            if not is_multiple and len(selected_ids) != 1:
                return {"reason": "Ollama must select exactly one option"}
            if not selected_ids and (field.get("required") or not is_multiple):
                return {"reason": "Ollama selected no options for a required/single-choice field"}
            selected_labels = [option_by_id[item]['label'] for item in selected_ids]
            preset_value = str(presets[key]["value"]).casefold()
            if len(selected_labels) == 1 and preset_value in ("yes", "no") and selected_labels[0].casefold() in ("yes", "no"):
                if preset_value != selected_labels[0].casefold():
                    # Preset is semantically authoritative; override Ollama's option pick
                    correct = next(
                        (item for item in option_by_id.values() if item['label'].casefold() == preset_value),
                        None,
                    )
                    if correct:
                        return {"selected_option": correct['label'],
                                "selected_options": [correct['label']],
                                "selected_option_ids": [correct['id']],
                                "preset_key": key, "preset_source": presets[key]["source"]}
                    return {"reason": "Option contradicts the selected preset answer"}
            return {"selected_option": selected_labels[0] if selected_labels else None,
                    "selected_options": selected_labels, "selected_option_ids": selected_ids,
                    "preset_key": key, "preset_source": presets[key]["source"]}
        answer = presets[key]["value"]
        if not isinstance(answer, (str, int, float, bool)):
            return {"reason": "Selected preset value is not a scalar answer"}
        value = str(answer)
        if field["type"] in ("number", "range"):
            try:
                import math
                number = float(value)
                if not math.isfinite(number):
                    raise ValueError("nonfinite")
                constraints = field.get("constraints", {})
                if constraints.get("min") and number < float(constraints["min"]):
                    raise ValueError("below minimum")
                if constraints.get("max") and number > float(constraints["max"]):
                    raise ValueError("above maximum")
            except (TypeError, ValueError):
                return {"reason": "Preset value violates numeric field constraints"}
        if field["type"] == "date":
            try:
                from datetime import date
                date.fromisoformat(value)
            except ValueError:
                return {"reason": "Date requires a configured ISO date"}
        reason = validate_value(field, value)
        if reason:
            return {"reason": reason}
        return {"answer": value, "preset_key": key, "preset_source": presets[key]["source"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"reason": "Ollama unavailable or invalid JSON (" + type(error).__name__ + ")"}
