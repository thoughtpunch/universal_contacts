"""``setup_logging`` level resolution, extra handlers, and ``log_boundary``."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from universal_contacts.schemas.observability import LOGGER_NAME, log_boundary, setup_logging


@pytest.fixture
def _restore_package_logger():
    root = logging.getLogger(LOGGER_NAME)
    level, handlers = root.level, list(root.handlers)
    yield root
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, logging.WARNING),
        ("debug", logging.DEBUG),
        ("not-a-level", logging.WARNING),
        (SimpleNamespace(log_level="error"), logging.ERROR),
        (SimpleNamespace(log_level=""), logging.WARNING),
    ],
)
def test_setup_logging_resolves_level(
    config: object, expected: int, _restore_package_logger: logging.Logger
) -> None:
    setup_logging(config)
    assert _restore_package_logger.level == expected


@pytest.mark.unit
def test_setup_logging_writes_to_file_and_extra_handlers(
    tmp_path: Path, _restore_package_logger: logging.Logger
) -> None:
    extra = logging.Handler()
    records: list[logging.LogRecord] = []
    extra.emit = records.append  # type: ignore[method-assign]
    setup_logging("info", additional_handlers=[extra])
    setup_logging("info", additional_handlers=[extra])  # idempotent: old handlers replaced
    root = _restore_package_logger
    assert len(root.handlers) == 2
    assert root.propagate is False
    logging.getLogger(f"{LOGGER_NAME}.test").info("hello")
    assert [r.getMessage() for r in records] == ["hello"]
    log_file = tmp_path / "uc_home" / "logs" / "universal_contacts.jsonl"
    for handler in root.handlers:
        handler.flush()
    assert "hello" in log_file.read_text(encoding="utf-8")


@pytest.mark.unit
def test_log_boundary_logs_and_preserves_result(caplog: pytest.LogCaptureFixture) -> None:
    @log_boundary
    def add(a: int, b: int) -> int:
        return a + b

    with caplog.at_level(logging.DEBUG, logger=f"{LOGGER_NAME}.boundary"):
        assert add(2, 3) == 5
    assert add.__name__ == "add"
    assert any(r.getMessage().endswith("add") for r in caplog.records)
