"""Logging setup and secret redaction shared by all agents."""

from __future__ import annotations

import logging
import re
import sys

_SECRET_PATTERNS = [
    re.compile(r"sk-or-v1-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.]{8,}"),
    re.compile(r"(?i)((?:api[_-]?key|authorization|secret|password)\s*[:=]\s*)\S+"),
]


def redact(text: str) -> str:
    """Strip anything that looks like a credential from a log line."""
    out = text
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub(r"\g<1>***" if pattern.groups else "***", out)
    return out


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def configure_logging(level: str = "INFO") -> None:
    """Send structured-ish logs to stderr so stdout stays machine-readable."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )
