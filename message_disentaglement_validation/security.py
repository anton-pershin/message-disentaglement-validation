"""Credential redaction for retained metadata and logs."""

import json
import re

SENSITIVE_KEY = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|credential|authorization)", re.I
)
SENSITIVE_ASSIGNMENT_KEY = (
    r"[A-Za-z0-9_-]*"
    r"(?:password|passwd|secret|token|api[_-]?key|credential|authorization)"
    r"[A-Za-z0-9_-]*"
)
ASSIGNMENT = re.compile(
    rf"\b({SENSITIVE_ASSIGNMENT_KEY})"
    r"(?P<key_quote>[\"']?)(?P<separator>\s*[=:]\s*)"
    r"(?:(?:Bearer|Basic)\s+)?"
    r"(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;]+)",
    re.I,
)
URL_CREDENTIALS = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")
BEARER = re.compile(r"Bearer\s+[^\s,;]+", re.I)


def _redact_text(value):
    """Redact common credential forms without changing surrounding evidence."""
    text = str(value)
    text = URL_CREDENTIALS.sub(r"\1<redacted>@", text)
    text = ASSIGNMENT.sub(
        lambda match: (
            f"{match.group(1)}{match.group('key_quote')}"
            f"{match.group('separator')}<redacted>"
        ),
        text,
    )
    return BEARER.sub("Bearer <redacted>", text)


def _redact_string(value):
    decoder = json.JSONDecoder()
    for index, character in enumerate(value):
        if character not in "{[":
            continue
        try:
            parsed, end = decoder.raw_decode(value, index)
        except json.JSONDecodeError:
            continue
        redacted = redact_value(parsed)
        if redacted != parsed:
            return (
                _redact_text(value[:index])
                + json.dumps(redacted, ensure_ascii=False)
                + _redact_string(value[end:])
            )
    return _redact_text(value)


def redact_text(value):
    """Redact credentials in plain text and embedded JSON strings."""
    return _redact_string(str(value))


def redact_value(value):
    """Recursively redact sensitive mapping values and strings."""
    if isinstance(value, dict):
        return {
            key: "<redacted>" if SENSITIVE_KEY.search(str(key)) else redact_value(child)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [redact_value(child) for child in value]
    if isinstance(value, tuple):
        return tuple(redact_value(child) for child in value)
    if isinstance(value, str):
        return _redact_string(value)
    return value
