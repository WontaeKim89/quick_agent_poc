"""PII masking: regex + checksum. Port: mask(text) -> (masked, mapping) / unmask / redact.

Applied at four exits: before the LLM, before logs, before trace export, before alerts.
"""

from __future__ import annotations

import re

# Order matters: the more specific pattern must claim the digits first.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("RRN", re.compile(r"\b\d{6}-?[1-8]\d{6}\b")),
    ("CARD", re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b")),
    ("PHONE", re.compile(r"\b01[016789]-?\d{3,4}-?\d{4}\b")),
    ("ACCOUNT", re.compile(r"\b\d{2,6}-\d{2,6}-\d{2,7}\b")),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
]


def _luhn(num: str) -> bool:
    digits = [int(c) for c in num if c.isdigit()][::-1]
    total = sum(
        d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits)
    )
    return total % 10 == 0


def _hits(text: str):
    taken: list[tuple[int, int]] = []
    for kind, pat in _PATTERNS:
        for m in pat.finditer(text):
            if kind == "CARD" and not _luhn(m.group()):
                continue
            if any(s < m.end() and m.start() < e for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            yield m.start(), m.end(), kind


def mask(text: str, mapping: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    """Reversible: '010-1234-5678' -> '<PHONE_1>'. Reuses existing tokens for repeated values."""
    mapping = dict(mapping or {})
    reverse = {v: k for k, v in mapping.items()}
    out, last = [], 0
    for s, e, kind in sorted(_hits(text)):
        value = text[s:e]
        token = reverse.get(value)
        if token is None:
            n = sum(1 for k in mapping if k.startswith(f"<{kind}_")) + 1
            token = f"<{kind}_{n}>"
            mapping[token], reverse[value] = value, token
        out += [text[last:s], token]
        last = e
    out.append(text[last:])
    return "".join(out), mapping


def unmask(text: str, mapping: dict[str, str]) -> str:
    for token, value in mapping.items():
        text = text.replace(token, value)
    return text


def redact(text: str) -> str:
    """Irreversible, for logs/traces/alerts: keeps the last 4 chars for support lookups."""
    out, last = [], 0
    for s, e, kind in sorted(_hits(text)):
        value = text[s:e]
        tail = "" if kind == "RRN" else value[-4:]
        out += [text[last:s], f"[{kind}:***{tail}]"]
        last = e
    out.append(text[last:])
    return "".join(out)
