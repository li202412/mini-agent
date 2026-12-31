"""Mask common credential shapes before writing logs or error messages."""

from __future__ import annotations

import re

_ASSIGNMENT_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*([=:])\s*([^\s'\"]+)")
_BEARER_SECRET = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+")
_SK_SECRET = re.compile(r"sk-[A-Za-z0-9_-]{8,}")


def redact_secrets(text: str) -> str:
    """Replace assignment, bearer-token and ``sk-`` style secrets with ``***``."""
    text = _ASSIGNMENT_SECRET.sub(r"\1\2***", text)
    text = _BEARER_SECRET.sub("Bearer ***", text)
    return _SK_SECRET.sub("sk-***", text)
