"""Structured application logging.

Secrets are never logged — redaction happens in `_redact` before any record
leaves the logger. Production uses JSON via structlog; development uses a
human-readable console format.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any

import structlog

_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|secret|token|password|secret[_-]?key)\s*[:=]\s*\S+"),
]

_REDACTED = "[REDACTED]"


def _redact(obj: Any) -> Any:
    if isinstance(obj, str):
        for pat in _SECRET_PATTERNS:
            obj = pat.sub(
                lambda m: f"{m.group(1)}={_REDACTED}", obj
            )
        return obj
    if isinstance(obj, dict):
        sensitive_names = ("key", "secret", "token", "password")
        return {
            key: (
                _REDACTED
                if any(name in key.lower() for name in sensitive_names)
                else _redact(value)
            )
            for key, value in obj.items()
        }
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    return obj


def configure_logging(
    level: str = "INFO",
    env: str = "development",
    *,
    log_path: Path | None = None,
) -> None:
    """Configure structlog without assuming a console is available.

    PyInstaller windowed executables set ``sys.stdout`` and ``sys.stderr`` to
    ``None``. Desktop mode therefore writes to LocalAppData, while server mode
    continues to use the available console stream.
    """
    numeric_level = getattr(logging, level.upper())
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        _redact_event,
    ]
    if env == "production":
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=False)

    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.FileHandler(log_path, encoding="utf-8")
    elif sys.stderr is not None or sys.stdout is not None:
        handler = logging.StreamHandler(sys.stderr or sys.stdout)
    else:
        handler = logging.NullHandler()

    if not isinstance(handler, logging.NullHandler):
        handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                processor=renderer,
                foreign_pre_chain=shared_processors,
            )
        )

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        cache_logger_on_first_use=True,
    )


def _redact_event(_logger: Any, _method: str, event_dict: dict) -> dict:
    return _redact(event_dict)  # type: ignore[return-value]


def get_logger(name: str) -> Any:
    return structlog.get_logger(name)
