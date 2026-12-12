"""Redaction shared by investigation plans, evidence, and inspection."""

import re

from backend.core.evidence import SENSITIVE_KEYS


_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:" + "|".join(sorted(SENSITIVE_KEYS)) + r""")["']?\s*[:=]\s*)"""
    r"""(?:"[^"]*"|'[^']*'|Bearer\s+[^\s,;]+|[^\s,;]+)"""
)


def redact_investigation(value):
    if isinstance(value, str):
        return _SENSITIVE_ASSIGNMENT.sub(r"\1[REDACTED]", value)
    if isinstance(value, list):
        return [redact_investigation(item) for item in value]
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if key.lower() in SENSITIVE_KEYS else redact_investigation(item)
            for key, item in value.items()
        }
    return value
