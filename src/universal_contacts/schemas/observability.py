"""Logging helpers and the ``log_boundary`` decorator.

Universal Contacts wired these to logfire/OpenTelemetry. Standalone, they use only the
standard library: ``log_boundary`` emits a DEBUG record around a public boundary
call, and ``setup_logging`` attaches one rotating log-file handler (under the data
dir) to the package logger — never the console, so ``--json`` CLI output stays clean.
Tracing can be re-added behind this same seam without touching call sites.
"""

from __future__ import annotations

import functools
import logging
import logging.handlers
from collections.abc import Callable
from typing import Any

#: Root logger name for the whole package.
LOGGER_NAME = "universal_contacts"

_boundary_logger = logging.getLogger(f"{LOGGER_NAME}.boundary")


def _resolve_level(config: Any) -> int:
    raw = config if isinstance(config, str) else getattr(config, "log_level", None)
    if not raw:
        return logging.WARNING
    level = logging.getLevelName(str(raw).upper())
    return level if isinstance(level, int) else logging.WARNING


def setup_logging(
    config: Any = None,
    additional_handlers: list[logging.Handler] | None = None,
) -> None:
    """Attach a rotating file handler to the package logger (idempotent).

    Records go to ``{data_dir}/logs/universal_contacts.jsonl`` — not the console.

    Args:
        config: ``None``, a log-level ``str``, or any object exposing ``.log_level``.
        additional_handlers: extra handlers attached alongside the file handler.
    """
    from universal_contacts.schemas.data_dir import DataDir

    data_dir = DataDir.default()
    data_dir.ensure()
    root = logging.getLogger(LOGGER_NAME)
    root.setLevel(_resolve_level(config))
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    file_handler = logging.handlers.RotatingFileHandler(
        data_dir.log_file(), maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root.addHandler(file_handler)
    for handler in additional_handlers or []:
        root.addHandler(handler)
    root.propagate = False


def log_boundary[F: Callable[..., Any]](func: F) -> F:
    """Wrap a public Protocol method with a DEBUG boundary log.

    Exceptions propagate unmodified.
    """
    span_name = f"{func.__module__}.{func.__qualname__}"

    @functools.wraps(func)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        _boundary_logger.debug(span_name)
        return func(*args, **kwargs)

    return sync_wrapper  # type: ignore[return-value]
