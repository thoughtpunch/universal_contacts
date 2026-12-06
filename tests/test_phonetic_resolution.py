"""Tests for phonetic blocking, the evidence-gated resolver, and the per-person deep-dive
(entity-resolution-phonetic). Phonetic key unit tests live in the shared schemas/tests/test_phonetic.py.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

import universal_contacts.merge as merge_ops
from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.resolution import (
    relationship_merge_allowed,
    run_deep_dive,
)
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.scoring import score_name_only_merge
from universal_contacts.testing.factories import make_identifier, make_identity_signal
from universal_contacts.testing.mocks import FakeLLM

pytestmark = pytest.mark.unit

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()


# ── stubs ───────────────────────────────────────────────────────────────────


class _StubReader:
    """Stub RelationshipContextReader driving sphere + co-occurrence for the gates."""

    def __init__(
        self, spheres: dict[str, str] | None = None, *, shared_thread: bool = False
    ) -> None:
        self._spheres = spheres or {}
        self._shared = shared_thread

    def get_sphere(self, canonical_id: CanonicalID) -> str | None:
        return self._spheres.get(str(canonical_id))

    def share_thread(self, a: CanonicalID, b: CanonicalID) -> bool:
        return self._shared


def _stub_llm(*, same_person: bool) -> FakeLLM:
    """A FakeLLM yielding a canned same-person verdict for ``disambiguate_with_fm``.

    ``disambiguate_with_fm`` only reads ``.same_person`` / ``.confidence`` / ``.reason`` off the
    structured value, so a duck-typed ``SimpleNamespace`` matches the real schema's read shape.
    Calls are recorded in ``FakeLLM.calls``.
    """
    return FakeLLM(
        structured=SimpleNamespace(same_person=same_person, confidence=0.9, reason="stub")
    )


def _engine() -> PeopleEngine:
    e = PeopleEngine(db_path=":memory:", now=NOW)
    e.initialize()
    return e


def _ident(itype: IdentifierType, value: str) -> RawIdentifier:
    return make_identifier(value, identifier_type=itype, observed_at=NOW)


def _signal(idents: list[RawIdentifier], name: str) -> IdentitySignal:
    return make_identity_signal(
        idents,
        co_occurrence_context=f"test: {name}",
        display_name=IdentityName(value=name, source="test", confidence=0.8),
        observed_at=NOW,
    )


def _two_persons(e: PeopleEngine) -> tuple[str, str]:
    """Create two distinct canonicals (different emails) named Cathy/Kathy Jones."""
    a = e.assert_identities([_signal([_ident(IdentifierType.email, "cathy@x.com")], "Cathy Jones")])
    b = e.assert_identities([_signal([_ident(IdentifierType.email, "kathy@y.com")], "Kathy Jones")])
    return str(a[0].value), str(b[0].value)


def _queue(e: PeopleEngine, a: str, b: str, score: float = 0.88) -> str:
    with e._conn:
        merge_ops.queue_merge_candidate(e._conn, a, b, score, {"kind": "test"}, NOW_S)
        row = e._conn.execute(
            "SELECT id FROM merge_candidates WHERE status = 'pending' LIMIT 1"
        ).fetchone()
    return str(row[0])


# ── 7.2 phonetic alone scores below auto-merge ────────────────────────────────


def test_phonetic_similarity_alone_below_auto_merge() -> None:
    """Cathy/Kathy share a phonetic key but the score stays below the 0.92 name-only gate."""
    score, breakdown = score_name_only_merge("Cathy", "Kathy")
    assert breakdown["phonetic_match"] == 1.0
    assert score < 0.92  # phonetic floor (0.90) is below the auto-merge gate


# ── 7.4 cross-sphere first-name guard / 7.3 corroboration ─────────────────────


def test_relationship_gate_rules() -> None:
    a, b = str(UUID(int=1)), str(UUID(int=2))
    # identifier link always allows
    allowed, reason = relationship_merge_allowed(
        None, a, b, has_identifier_link=True, first_name_only=True
    )
    assert allowed and reason == "identifier_link"
    # co-occurrence is negative evidence → suppress
    allowed, reason = relationship_merge_allowed(
        _StubReader(shared_thread=True),
        a,
        b,
        has_identifier_link=False,
        first_name_only=False,
    )
    assert not allowed and reason == "co_occurrence_negative"
    # common first name across different spheres → held distinct
    allowed, reason = relationship_merge_allowed(
        _StubReader(spheres={a: "work", b: "family"}),
        a,
        b,
        has_identifier_link=False,
        first_name_only=True,
    )
    assert not allowed and reason == "cross_sphere_first_name"
    # same sphere, not first-name-only → allowed
    allowed, reason = relationship_merge_allowed(
        _StubReader(spheres={a: "work", b: "work"}),
        a,
        b,
        has_identifier_link=False,
        first_name_only=False,
    )
    assert allowed


# ── 7.6 deep-dive: LLM evidence only; resolver decides ────────────────────────


def test_deep_dive_llm_merge_without_corroboration_does_not_merge() -> None:
    e = _engine()
    a, b = _two_persons(e)
    cand = _queue(e, a, b)
    llm = _stub_llm(same_person=True)  # LLM says merge…
    with e._conn:
        result = run_deep_dive(e._conn, cand, NOW_S, reader=_StubReader(), llm=llm)
    assert len(llm.calls) == 1  # exactly one LLM call
    assert result == "queued"  # …but no corroboration → NOT merged
    assert storage.get_merge_candidate(e._conn, cand)["status"] == "pending"


def test_deep_dive_shared_sphere_alone_never_merges() -> None:
    """Contract change (probabilistic-matching): a shared sphere used to count as
    corroboration and merge the pair. It is now recorded as evidence and the pair stays queued
    for the owner — only a hard identifier link merges."""
    e = _engine()
    a, b = _two_persons(e)
    cand = _queue(e, a, b)
    reader = _StubReader(spheres={a: "work", b: "work"})
    with e._conn:
        result = run_deep_dive(e._conn, cand, NOW_S, reader=reader, llm=None)
        log = json.loads(
            e._conn.execute(
                "SELECT evidence_log FROM merge_candidates WHERE id = ?", (cand,)
            ).fetchone()[0]
        )
    assert result == "queued"
    assert storage.get_merge_candidate(e._conn, cand)["status"] == "pending"
    assert log[-1]["same_sphere"] is True
    assert e._conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0


def _share_contact_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make both people report the same contact card — the one hard link the drain honors.

    The store allows a single open holder per identifier value, so this state cannot be
    written through normal ingest; the reader is patched to exercise the gate itself.
    """
    monkeypatch.setattr(storage, "get_apple_contact_ids", lambda _conn, _id: ["contact-shared"])


def test_deep_dive_merges_on_shared_contact_id_without_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e = _engine()
    a, b = _two_persons(e)
    _share_contact_card(monkeypatch)
    cand = _queue(e, a, b)
    with e._conn:
        result = run_deep_dive(e._conn, cand, NOW_S, reader=_StubReader(), llm=None)
    assert result == "merged"


# ── 7.7 idempotency via the 7-day backoff ─────────────────────────────────────


def test_deep_dive_idempotent_within_backoff() -> None:
    e = _engine()
    a, b = _two_persons(e)
    cand = _queue(e, a, b)
    reader = _StubReader()  # not corroborated → stays queued, writes a deep_dive entry
    with e._conn:
        first = run_deep_dive(e._conn, cand, NOW_S, reader=reader, llm=None)
        second = run_deep_dive(e._conn, cand, NOW_S, reader=reader, llm=None)
    assert first == "queued"
    assert second == "skipped_backoff"  # recent deep_dive entry → not re-investigated


def test_deep_dive_reopens_after_backoff_window() -> None:
    e = _engine()
    a, b = _two_persons(e)
    cand = _queue(e, a, b)
    reader = _StubReader()
    later = datetime(2024, 1, 30, 12, 0, 0, tzinfo=UTC).isoformat()  # >7 days later
    with e._conn:
        run_deep_dive(e._conn, cand, NOW_S, reader=reader, llm=None)
        reopened = run_deep_dive(e._conn, cand, later, reader=reader, llm=None)
    assert reopened == "queued"  # backoff expired → re-investigated, not skipped


# ── 7.8 event-sourcing (auditable + reversible) ───────────────────────────────


def test_deep_dive_merge_is_audited_in_merge_log(monkeypatch: pytest.MonkeyPatch) -> None:
    e = _engine()
    a, b = _two_persons(e)
    _share_contact_card(monkeypatch)
    cand = _queue(e, a, b)
    with e._conn:
        run_deep_dive(e._conn, cand, NOW_S, reader=_StubReader(), llm=None)
        log_count = e._conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0]
    # The merge is recorded in the append-only merge_log (reversible via split_person).
    assert log_count >= 1


# ── 7.9 determinism ───────────────────────────────────────────────────────────


def test_resolver_determinism_same_canonical() -> None:
    """Ingesting the same signal twice yields the same canonical id."""
    e = _engine()
    sig = _signal([_ident(IdentifierType.email, "sam@x.com")], "Sam Rivera")
    first = e.assert_identities([sig])[0]
    second = e.assert_identities([sig])[0]
    assert first == second


# ── 7.10 signal-context: IdentitySignal carries no thread/channel/sphere ──────


def test_identity_signal_has_no_thread_channel_sphere_field() -> None:
    fields = set(IdentitySignal.model_fields)
    assert "thread_id" not in fields
    assert "channel_id" not in fields
    assert "sphere" not in fields
    # The context the resolver uses is sourced via RelationshipContextReader, not the signal.
    assert fields >= {"identifiers", "co_occurrence_context", "source", "observed_at"}
