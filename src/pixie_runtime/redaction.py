# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Redactor, leak detector and logging filter (design: Redaction; requirements 15.2, 15.5, 15.6).

The Redactor replaces each configured credential value, and its URL-encoded and base64
encodings, with `[REDACTED:key]`. A leak detector then rescans the result. On a hit the
output is discarded: `LeakBlocked` carries only the sink label and the key names, never a
value. Nothing here logs or stores a credential value.
"""

from __future__ import annotations

import base64
import logging
import re
from collections.abc import Callable, Iterable
from urllib.parse import quote, quote_plus

PLACEHOLDER_FORMAT = "[REDACTED:{key}]"
LEAK_BLOCKED_NOTICE = "[log entry discarded: credential leak blocked]"

# Well-known token shapes, rescanned after redaction (design: Redaction).
_TOKEN_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
)


class LeakBlocked(Exception):
    """A credential value survived redaction. The message names the sink and keys, no values."""

    def __init__(self, sink: str, keys: Iterable[str]) -> None:
        self.sink = sink
        self.keys = tuple(sorted(set(keys)))
        super().__init__(f"credential leak blocked at {sink} (keys: {', '.join(self.keys) or 'pattern'})")


def _encodings(value: str) -> set[str]:
    """The literal value plus URL and base64 forms (standard and URL-safe, padded or not)."""
    raw = value.encode("utf-8")
    forms = {value, quote(value, safe=""), quote_plus(value)}
    for encoder in (base64.b64encode, base64.urlsafe_b64encode):
        b64 = encoder(raw).decode("ascii")
        forms.add(b64)
        forms.add(b64.rstrip("="))
    return {f for f in forms if f}


class Redactor:
    """Replace configured credential values with placeholders. Idempotent."""

    def __init__(self, credentials: Iterable[tuple[str, str]] = ()) -> None:
        # form -> key. A form claimed by several keys goes to the first key in sorted order.
        forms: dict[str, str] = {}
        for key, value in sorted(credentials):
            if not value:
                continue
            for form in sorted(_encodings(value)):
                forms.setdefault(form, key)
        self._forms = forms
        self._pattern: re.Pattern[str] | None = None
        if forms:
            # Longest first, so an encoding is never split by a shorter overlapping value.
            ordered = sorted(forms, key=lambda f: (-len(f), f))
            self._pattern = re.compile("|".join(re.escape(f) for f in ordered))

    @classmethod
    def from_secrets(cls, secrets) -> Redactor:  # noqa: ANN001 - config.Secrets
        return cls(secrets.values_for_redaction())

    def redact(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda m: PLACEHOLDER_FORMAT.format(key=self._forms[m.group(0)]), text)

    def find_leaks(self, text: str) -> list[str]:
        """Key names (or token-shape names) still present in `text`. Never returns values."""
        found: list[str] = []
        if self._pattern is not None:
            found.extend(sorted({self._forms[m.group(0)] for m in self._pattern.finditer(text)}))
        for name, shape in _TOKEN_SHAPES:
            if shape.search(text):
                found.append(name)
        return found

    def guard(self, text: str, sink: str, on_leak: Callable[[LeakBlocked], None] | None = None) -> str:
        """Redact, rescan, and return the safe text. On a hit discard it and raise LeakBlocked.

        `on_leak` runs before the raise so the caller can record `credential_leak_blocked`.
        """
        redacted = self.redact(text)
        hits = self.find_leaks(redacted)
        if hits:
            err = LeakBlocked(sink, hits)
            if on_leak is not None:
                on_leak(err)
            raise err
        return redacted


class RedactingFilter(logging.Filter):
    """Logging filter: redacts the message and arguments of every record (15.2).

    A record that still leaks after redaction is replaced by a fixed notice and `on_leak` is
    called with the error (sink `log`). The filter always lets the (safe) record through.
    """

    def __init__(self, redactor: Redactor, on_leak: Callable[[LeakBlocked], None] | None = None) -> None:
        super().__init__()
        self._redactor = redactor
        self._on_leak = on_leak

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not leak raw args
            message = str(record.msg)
        parts = [message]
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            parts.append(record.exc_text)
        safe: list[str] = []
        for part in parts:
            try:
                safe.append(self._redactor.guard(part, "log", self._on_leak))
            except LeakBlocked:
                safe.append(LEAK_BLOCKED_NOTICE)
        record.msg = safe[0]
        record.args = None
        if record.exc_text:
            record.exc_text = safe[1]
        record.exc_info = None
        return True
