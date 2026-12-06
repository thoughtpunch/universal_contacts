"""The retired heuristic scorer and its inert controls stay retired.

``matching.score_pair`` is the one scorer. These guards fail if the legacy scorer module, the
inert soft-merge threshold, or a writer for the legacy ``soft_match_log`` table comes back.
"""

from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path

import pytest

import universal_contacts
from universal_contacts import name_frequency, resolution
from universal_contacts.engine import PeopleEngine

pytestmark = pytest.mark.unit

PACKAGE_ROOT = Path(universal_contacts.__file__).parent


def test_legacy_scorer_module_is_gone() -> None:
    assert importlib.util.find_spec("universal_contacts.scoring") is None
    assert not hasattr(name_frequency, "rarity_weight")
    assert not hasattr(name_frequency, "full_name_expected_count")


def test_inert_soft_merge_threshold_is_not_accepted() -> None:
    assert "soft_merge_threshold" not in inspect.signature(PeopleEngine).parameters
    assert "auto_merge_threshold" not in inspect.signature(resolution.process_signal).parameters
    with pytest.raises(TypeError):
        PeopleEngine(db_path=":memory:", soft_merge_threshold=0.85)  # type: ignore[call-arg]


def test_nothing_writes_the_legacy_soft_match_log() -> None:
    writers = [
        path.name
        for path in sorted(PACKAGE_ROOT.rglob("*.py"))
        if "INSERT INTO soft_match_log" in path.read_text()
    ]
    assert writers == []


def test_legacy_soft_match_log_table_is_kept_for_existing_stores() -> None:
    engine = PeopleEngine(db_path=":memory:")
    engine.initialize()
    engine.initialize()
    conn = engine._conn_or_raise()
    columns = [row[1] for row in conn.execute("PRAGMA table_info(soft_match_log)")]
    assert {"a_canonical_id", "b_canonical_id", "score", "reasons"} <= set(columns)
