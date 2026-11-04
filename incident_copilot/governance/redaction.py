"""Secret and PII redaction for everything that reaches the audit trail.

Patterns run in a fixed order so a broad pattern (phone numbers) never sees
text that a narrower one (card numbers) should have replaced first. Keyed
secrets such as ``password=...`` keep their key and separator so an auditor
can still tell what was redacted without seeing the value.
"""
from __future__ import annotations

import dataclasses
import re
from typing import Any, Mapping

PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL
)
AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
PASSWORD_RE = re.compile(r"(\b(?:password|passwd|pwd)\s*[:=]\s*)(\S+)", re.IGNORECASE)
API_KEY_RE = re.compile(r"(\b(?:api[_-]?key|secret|token)\s*[:=]\s*)(\S+)", re.IGNORECASE)
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
CARD_RE = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?<![\w.])(?:\+\d{1,3}|0)[\d -]{7,}\d(?![\w.])")

PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", PRIVATE_KEY_RE),
    ("aws_key", AWS_KEY_RE),
    ("bearer", BEARER_RE),
    ("password", PASSWORD_RE),
    ("api_key", API_KEY_RE),
    ("iban", IBAN_RE),
    ("card", CARD_RE),
    ("email", EMAIL_RE),
    ("phone", PHONE_RE),
)
SECRET_KEY_RE = re.compile(r"(password|passwd|pwd|api[_-]?key|secret|token)", re.IGNORECASE)
KEYED_KINDS = frozenset({"password", "api_key"})
CARD_KIND = "card"
TOKEN_FORMAT = "[REDACTED:{kind}]"


def _luhn_valid(digits: str) -> bool:
    """Luhn checksum over a string of decimal digits."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2 == 1:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _replacement(kind: str, match: re.Match[str]) -> str | None:
    """Text to put in place of ``match``, or ``None`` to leave it untouched."""
    token = TOKEN_FORMAT.format(kind=kind)
    if kind in KEYED_KINDS:
        return f"{match.group(1)}{token}"
    if kind == CARD_KIND:
        digits = "".join(char for char in match.group(0) if char.isdigit())
        return token if _luhn_valid(digits) else None
    return token


def _apply(kind: str, pattern: re.Pattern[str], text: str) -> tuple[str, int | None]:
    """Redact one kind; return the new text and the offset of its first real hit."""
    pieces: list[str] = []
    cursor = 0
    first: int | None = None
    for match in pattern.finditer(text):
        replacement = _replacement(kind, match)
        if replacement is None:
            continue
        pieces.append(text[cursor : match.start()])
        pieces.append(replacement)
        cursor = match.end()
        if first is None:
            first = match.start()
    pieces.append(text[cursor:])
    return "".join(pieces), first


class Redactor:
    """Replaces secrets and personal data with ``[REDACTED:<kind>]`` markers."""

    def redact_text(self, text: str) -> str:
        """Apply every pattern, in order, to ``text``."""
        for kind, pattern in PATTERNS:
            text, _ = _apply(kind, pattern, text)
        return text

    def redact(self, value: Any) -> Any:
        """Redacted deep copy of ``value``; containers are rebuilt, never mutated."""
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return self.redact(dataclasses.asdict(value))
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            return {
                self._redact_key(key): self._redact_item(key, item) for key, item in value.items()
            }
        if isinstance(value, tuple):
            return tuple(self.redact(item) for item in value)
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        return value

    def _redact_key(self, key: Any) -> Any:
        return self.redact_text(key) if isinstance(key, str) else key

    def _redact_item(self, key: Any, item: Any) -> Any:
        """A value stored under a secret-like key is a secret whatever it looks like."""
        if isinstance(key, str) and SECRET_KEY_RE.fullmatch(key) and item is not None:
            return TOKEN_FORMAT.format(kind=SECRET_KEY_RE.fullmatch(key).group(1).lower())
        return self.redact_text(item) if isinstance(item, str) else item

    def findings(self, text: str) -> list[str]:
        """Kinds present in ``text``, ordered by first appearance, each listed once."""
        hits: list[tuple[int, str]] = []
        for kind, pattern in PATTERNS:
            text, first = _apply(kind, pattern, text)
            if first is not None:
                hits.append((first, kind))
        return [kind for _, kind in sorted(hits)]
