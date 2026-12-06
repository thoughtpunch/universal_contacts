"""Unit tests for LLM-powered contact disambiguation."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from universal_contacts.resolution import (
    FM_CONFIDENCE_THRESHOLD,
    disambiguate_with_fm,
    process_signal,
)
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    PersonSummary,
    RawIdentifier,
)
from universal_contacts.testing.factories import make_person_summary
from universal_contacts.testing.mocks import FakeLLM

_NOW = datetime(2024, 1, 1, tzinfo=UTC)
_NOW_STR = _NOW.isoformat()


def _fm_llm(*, same_person: bool, confidence: float) -> FakeLLM:
    """A FakeLLM whose ``complete_structured`` yields the canned FM disambiguation verdict.

    ``disambiguate_with_fm`` only reads ``.same_person`` / ``.confidence`` / ``.reason`` off the
    structured value, so a duck-typed ``SimpleNamespace`` matches the real schema's read shape.
    """
    return FakeLLM(
        structured=SimpleNamespace(same_person=same_person, confidence=confidence, reason="test")
    )


def _make_summary(name: str) -> PersonSummary:
    return make_person_summary(preferred_name=name, identifiers=[])


# ── disambiguate_with_fm unit tests ──────────────────────────────────────────


@pytest.mark.unit
def test_disambiguate_same_person_high_confidence() -> None:
    llm = _fm_llm(same_person=True, confidence=0.90)
    result = disambiguate_with_fm(_make_summary("Gabe R."), _make_summary("Gabe Rivera"), 0.75, llm)
    assert result.result is True
    assert result.confidence >= FM_CONFIDENCE_THRESHOLD
    assert result.fallback_used is False


@pytest.mark.unit
def test_disambiguate_different_person() -> None:
    llm = _fm_llm(same_person=False, confidence=0.85)
    result = disambiguate_with_fm(
        _make_summary("Alice Smith"), _make_summary("Alice Johnson"), 0.72, llm
    )
    assert result.result is False
    assert result.fallback_used is False


# ── process_signal model-free contract (first-run-critical-path D3) ──────────
#
# The synchronous resolve path holds NO model handle: ambiguous soft matches are
# PARKED as pending merge candidates for the ledgered adjudication drain
# (run_deep_dive), which is the only place a model may be consulted — and even
# there it is evidence, never the decision (merge requires allowed AND corroborated).


def _make_db() -> sqlite3.Connection:
    from universal_contacts import storage

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    storage.create_tables(conn)
    return conn


def _soft_signal(name: str, handle: str, source: str = "test") -> IdentitySignal:
    return IdentitySignal(
        source=source,
        is_self=False,
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.imessage_handle,
                value=handle,
                source=source,
                observed_at=_NOW,
            ),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value=name, source=source, confidence=0.8),
        observed_at=_NOW,
    )


def _seed_person(conn: sqlite3.Connection, name: str, handle: str) -> str:
    from universal_contacts import storage

    existing_id = str(uuid4())
    storage.create_person(conn, existing_id, name, _NOW_STR)
    storage.insert_identifier(
        conn, existing_id, "imessage_handle", handle, handle, "test", _NOW_STR
    )
    conn.commit()
    return existing_id


@pytest.mark.unit
def test_resolve_path_has_no_model_parameter() -> None:
    """Structural D3 guarantee: the resolver's model parameter is DELETED, not bypassed."""
    import inspect

    from universal_contacts.resolution import resolve_soft_matches

    assert "llm" not in inspect.signature(process_signal).parameters
    assert "llm" not in inspect.signature(resolve_soft_matches).parameters


def _pending_between(conn: sqlite3.Connection, id_a: str, id_b: str) -> int:
    from universal_contacts import storage

    return int(
        conn.execute(
            "SELECT COUNT(*) FROM merge_candidates WHERE status = 'pending' "
            "AND canonical_pair_key = ?",
            (storage.canonical_pair_key(id_a, id_b),),
        ).fetchone()[0]
    )


@pytest.mark.unit
def test_soft_match_parks_candidate_and_never_merges_inline() -> None:
    """A nickname-level name on a shared soft key parks a pending candidate — no model call."""
    conn = _make_db()
    existing_id = _seed_person(conn, "Gabe Rivera", "grivera")

    result_id = process_signal(
        conn, _soft_signal("Gabriel Rivera", "grivera"), auto_merge_threshold=0.85, now=_NOW_STR
    )

    assert result_id != existing_id  # not merged inline
    assert _pending_between(conn, existing_id, result_id) == 1  # parked for the owner


@pytest.mark.unit
def test_identical_name_on_soft_key_no_longer_auto_merges() -> None:
    """Contract change (probabilistic-matching): a high soft score used to attach the signal
    to the existing person. A record that brings a NEW identifier is now a separate person
    with a review candidate, however well the names agree."""
    conn = _make_db()
    existing_id = _seed_person(conn, "Gabe Rivera", "grivera9")
    signal = _soft_signal("Gabe Rivera", "grivera9")
    signal = signal.model_copy(
        update={
            "identifiers": [
                *signal.identifiers,
                RawIdentifier(
                    identifier_type=IdentifierType.url,
                    value="https://gabe.example",
                    source="test",
                    observed_at=_NOW,
                ),
            ]
        }
    )

    result_id = process_signal(conn, signal, auto_merge_threshold=0.85, now=_NOW_STR)

    assert result_id != existing_id
    assert _pending_between(conn, existing_id, result_id) == 1


@pytest.mark.unit
def test_same_soft_key_and_name_is_a_new_person_unless_it_is_a_known_replay() -> None:
    """A soft key plus a matching name is not record identity: it is a review question.

    Only an observation the caller knows it already projected (``replay_of``) answers with
    its earlier holder.
    """
    conn = _make_db()
    existing_id = _seed_person(conn, "Gabe Rivera", "grivera9")
    signal = _soft_signal("Gabe Rivera", "grivera9")

    replayed = process_signal(
        conn, signal, auto_merge_threshold=0.85, now=_NOW_STR, replay_of=existing_id
    )
    assert replayed == existing_id
    assert conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 1

    result_id = process_signal(conn, signal, auto_merge_threshold=0.85, now=_NOW_STR)
    assert result_id != existing_id
    assert _pending_between(conn, existing_id, result_id) == 1


@pytest.mark.unit
def test_incompatible_name_creates_new_person_without_candidate() -> None:
    conn = _make_db()
    existing_id = _seed_person(conn, "Alice Smith", "asmith")

    result_id = process_signal(
        conn, _soft_signal("Zed Quorn", "asmith"), auto_merge_threshold=0.85, now=_NOW_STR
    )
    assert result_id != existing_id
    pending = conn.execute(
        "SELECT COUNT(*) FROM merge_candidates WHERE status = 'pending'"
    ).fetchone()[0]
    assert pending == 0


@pytest.mark.unit
def test_drain_adjudicates_parked_candidate_with_model() -> None:
    """run_deep_dive (drain-side) may consult the model — merge still needs a hard link."""
    from universal_contacts.resolution import run_deep_dive

    conn = _make_db()
    existing_id = _seed_person(conn, "Gabe Rivera", "grivera5")
    result_id = process_signal(
        conn, _soft_signal("Gabriel Rivera", "grivera5"), auto_merge_threshold=0.85, now=_NOW_STR
    )
    cand_row = conn.execute("SELECT id FROM merge_candidates WHERE status = 'pending'").fetchone()
    assert cand_row is not None

    # No corroboration (no shared contact id / sphere): a model "merge" vote must NOT merge.
    outcome = run_deep_dive(
        conn,
        cand_row[0],
        _NOW_STR,
        reader=None,
        llm=_fm_llm(same_person=True, confidence=0.95),
    )
    assert outcome == "queued"
    still_pending = conn.execute(
        "SELECT status FROM merge_candidates WHERE id = ?", (cand_row[0],)
    ).fetchone()[0]
    assert still_pending == "pending"
    # Both people still distinct (neither retired by a merge).
    from universal_contacts import storage as _storage

    assert _storage.get_person(conn, existing_id) is not None
    assert _storage.get_person(conn, result_id) is not None
    assert existing_id != result_id
