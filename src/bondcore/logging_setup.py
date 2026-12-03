"""Structured (JSON) logging with secret redaction."""

from __future__ import annotations

import logging
import re
import sys

import structlog

_SECRET_PATTERNS = [
    re.compile(r"(postgresql(\+\w+)?://[^:]+:)([^@]+)(@)"),
    re.compile(r"(bc_[a-z]+_)[A-Za-z0-9_\-]{8,}"),
    re.compile(r"((?:api[_-]?key|password|token|secret)[\"']?\s*[:=]\s*[\"']?)([^\s\"',]+)", re.I),
]


def redact(text: str) -> str:
    for pat in _SECRET_PATTERNS:
        text = pat.sub(lambda m: m.group(1) + "***" + (m.group(4) if m.lastindex and m.lastindex >= 4 and m.group(4) else ""), text)
    return text


def _redact_processor(_, __, event_dict):
    for k, v in list(event_dict.items()):
        if isinstance(v, str):
            event_dict[k] = redact(v)
    return event_dict


def configure_logging(level: str = "INFO", json: bool = True) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=getattr(logging, level.upper(), logging.INFO))
    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _redact_processor,
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer(),
    ]
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level.upper(), logging.INFO)),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "bondcore"):
    return structlog.get_logger(name)
