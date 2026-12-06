"""Logging helpers and the ``log_boundary`` decorator.

Universal Contacts wired these to logfire/OpenTelemetry. Standalone, they use only the
standard library: ``log_boundary`` emits a DEBUG record around a public boundary
call, and ``setup_logging`` attaches one rotating log-file handler (under the data
dir) to the package logger — never the console, so ``--json`` CLI output stays clean.
Tracing can be re-added behind this same seam without touching call sites.
"""

from __future__ import annotations

import functools
import inspect
import logging
import logging.handlers
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from uuid import UUID

#: Root logger name for the whole package.
LOGGER_NAME = "universal_contacts"

_boundary_logger = logging.getLogger(f"{LOGGER_NAME}.boundary")

# Context variable for correlation ID propagation
_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)


def set_correlation_id(correlation_id: UUID | str | None) -> None:
    """Set the current correlation ID in context."""
    _correlation_id.set(str(correlation_id) if correlation_id is not None else None)


def current_correlation_id() -> str | None:
    """Return the current correlation ID or None."""
    return _correlation_id.get()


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
    """Wrap a public Protocol method with a DEBUG boundary log (sync or async).

    Exceptions propagate unmodified.
    """
    span_name = f"{func.__module__}.{func.__qualname__}"

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            _boundary_logger.debug(span_name)
            return await func(*args, **kwargs)

        return async_wrapper  # type: ignore[return-value]

    @functools.wraps(func)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        _boundary_logger.debug(span_name)
        return func(*args, **kwargs)

    return sync_wrapper  # type: ignore[return-value]
