"""Unit tests for PeopleEngine -- identity resolution and person knowledge."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.name_extraction import (
    NameCandidate,
    NameExtractionInput,
    NameExtractionResult,
    NameExtractor,
)
from universal_contacts.schemas.errors import ConfigError
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    IdentityNameKind,
    RawIdentifier,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.protocols import IdentitySink, PersonResolver
from universal_contacts.testing.factories import make_identifier as _make_identifier
from universal_contacts.testing.factories import make_identity_signal as _make_identity_signal

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def test_record_provider_sync_writes_last_sync_heartbeat() -> None:
    """A full-sync (Archetype-B) provider's heartbeat: a sync_state row with last_sync_at set and a
    null watermark, so freshness surfaces report a real last-sync instead of "never" (the bug that
    rendered apple_contacts — the richest source — as "Contacts never")."""
    engine = make_engine()
    engine.record_provider_sync("apple_contacts", NOW)

    conn = engine._conn_or_raise()
    assert engine._db_path == ":memory:"  # guard: heartbeat went to the engine's own connection
    last_sync = conn.execute(
        "SELECT watermark, last_sync_at FROM sync_state WHERE source = ?",
        ("apple_contacts",),
    ).fetchone()
    assert last_sync is not None, "full-sync provider must leave a sync_state heartbeat row"
    assert last_sync[0] is None  # watermark stays null for full-sync providers
    assert last_sync[1] is not None  # last_sync_at is set


def make_identifier(
    itype: IdentifierType,
    value: str,
    source: str = "test",
) -> RawIdentifier:
    # Thin local-signature wrapper over the shared canonical builder (RZI-014).
    return _make_identifier(value, identifier_type=itype, source=source, observed_at=NOW)


def make_signal(
    identifiers: list[RawIdentifier],
    source: str = "test",
    co_occurrence_context: str = "test signal",
    display_name: str | None = None,
) -> IdentitySignal:
    # Thin local-signature wrapper over the shared canonical builder (RZI-014).
    return _make_identity_signal(
        identifiers,
        display_name=(
            IdentityName(value=display_name, source=source, confidence=0.8)
            if display_name
            else None
        ),
        source=source,
        co_occurrence_context=co_occurrence_context,
        observed_at=NOW,
    )


def _partition_by_resolved_identifiers(
    engine: PeopleEngine,
    identifiers: list[RawIdentifier],
) -> frozenset[tuple[int, ...]]:
    groups: dict[str, list[int]] = {}
    for index, identifier in enumerate(identifiers):
        canonical = engine.resolve(identifier)
        assert canonical is not None
        groups.setdefault(str(canonical.value), []).append(index)
    return frozenset(tuple(sorted(group)) for group in groups.values())


# ---------------------------------------------------------------------------
# 2.6 Protocol satisfaction
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_people_engine_satisfies_person_resolver() -> None:
    engine = make_engine()
    assert isinstance(engine, PersonResolver)


@pytest.mark.unit
def test_people_engine_satisfies_identity_sink() -> None:
    engine = make_engine()
    assert isinstance(engine, IdentitySink)


@pytest.mark.unit
def test_name_poor_bind_triggers_name_extraction_on_shared_path() -> None:
    class SpyExtractor(NameExtractor):
        def __init__(self) -> None:
            super().__init__(sources=())
            self.calls: list[NameExtractionInput] = []

        def extract(self, grain: NameExtractionInput) -> NameExtractionResult:
            self.calls.append(grain)
            return NameExtractionResult(
                candidates=(
                    NameCandidate(
                        name=IdentityName(
                            value="Alex River",
                            source="test_extractor",
                            confidence=0.8,
                            kind=IdentityNameKind.candidate,
                        ),
                        evidence_span=grain.hard_keys[0],
                    ),
                )
            )

    extractor = SpyExtractor()
    engine = PeopleEngine(db_path=":memory:", now=NOW, name_extractor=extractor)
    engine.initialize()

    [canonical_id] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    make_identifier(
                        IdentifierType.email,
                        "alex.river@example.com",
                    )
                ],
                co_occurrence_context="mail header participant",
                source="test_provider",
                observed_at=NOW,
            )
        ]
    )

    assert len(extractor.calls) == 1
    call = extractor.calls[0]
    assert call.hard_keys == ("alex.river@example.com",)
    assert call.key_type == "email"
    person = engine.get_person(canonical_id)
    assert person is not None
    assert person.preferred_name == "Alex River"


@pytest.mark.unit
def test_calendar_email_alias_pair_gets_only_the_low_confidence_local_part_label() -> None:
    """Calendar-only identity is useful before Contacts, without inventing a full name."""
    engine = make_engine()
    [canonical_id] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    make_identifier(IdentifierType.calendar_email, "sally@studio.example"),
                    make_identifier(IdentifierType.email, "sally@studio.example"),
                ],
                co_occurrence_context="calendar attendee",
                source="apple_calendar",
                observed_at=NOW,
            )
        ]
    )

    person = engine.get_person(canonical_id)
    assert person is not None
    assert person.preferred_name == "Sally"
    rows = (
        engine._conn_or_raise()
        .execute(
            "SELECT variant, source FROM name_variants WHERE canonical_id = ?",
            (str(canonical_id.value),),
        )
        .fetchall()
    )
    assert [(str(row[0]), str(row[1])) for row in rows] == [("Sally", "email_local_part")]


@pytest.mark.unit
def test_contacts_display_name_supersedes_calendar_attendee_label() -> None:
    """A curated Contacts card outranks a repeated Calendar attendee label."""
    engine = make_engine()
    [canonical_id] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    make_identifier(IdentifierType.calendar_email, "sally@studio.example"),
                    make_identifier(IdentifierType.email, "sally@studio.example"),
                ],
                co_occurrence_context="calendar attendee",
                display_name=IdentityName(value="Sally", source="apple_calendar", confidence=0.7),
                source="apple_calendar",
                observed_at=NOW,
            )
        ]
    )
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    make_identifier(IdentifierType.email, "sally@studio.example"),
                    make_identifier(IdentifierType.apple_contact_id, "contact-sally"),
                ],
                co_occurrence_context="Apple Contacts identity",
                display_name=IdentityName(
                    value="Sally Jones", source="apple_contacts", confidence=0.95
                ),
                source="apple_contacts",
                observed_at=NOW,
            )
        ]
    )

    person = engine.get_person(canonical_id)
    assert person is not None
    assert person.preferred_name == "Sally Jones"


@pytest.mark.unit
def test_repeated_calendar_label_cannot_supersede_contacts_display_name() -> None:
    """Provider execution order cannot let Calendar's volume beat Contacts authority."""
    engine = make_engine()
    email = "sally@studio.example"
    [canonical_id] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    make_identifier(IdentifierType.email, email),
                    make_identifier(IdentifierType.apple_contact_id, "contact-sally"),
                ],
                co_occurrence_context="Apple Contacts identity",
                display_name=IdentityName(
                    value="Sally Jones", source="apple_contacts", confidence=0.95
                ),
                source="apple_contacts",
                observed_at=NOW,
            )
        ]
    )
    for event_number in range(3):
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[
                        make_identifier(IdentifierType.calendar_email, email),
                        make_identifier(IdentifierType.email, email),
                    ],
                    co_occurrence_context=f"calendar attendee {event_number}",
                    display_name=IdentityName(
                        value="Sally", source="apple_calendar", confidence=0.7
                    ),
                    source="apple_calendar",
                    observed_at=NOW,
                )
            ]
        )

    person = engine.get_person(canonical_id)
    assert person is not None
    assert person.preferred_name == "Sally Jones"


# ---------------------------------------------------------------------------
# 2.8 initialize() idempotency
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_initialize_idempotent() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    engine.initialize()  # Must not raise
    h = engine.health()
    assert h["status"] == "ready"


@pytest.mark.unit
def test_soft_match_log_table_created_and_idempotent() -> None:
    """soft_match_log table must exist after initialize() and survive a second call."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    engine.initialize()  # second call must not raise
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='soft_match_log'",
    ).fetchone()
    assert row is not None, "soft_match_log table was not created"


# ---------------------------------------------------------------------------
# Deterministic clock — domain writes stamp the injected `now`, never wall-clock
# (deterministic-error-contract-hardening D1 / task 2.x)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_injected_clock_is_deterministic_and_not_wallclock() -> None:
    """`_get_now_dt`/`_get_now` honour the injected `now` and are repeatable."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    assert engine._get_now_dt() == NOW
    assert engine._get_now_dt() == engine._get_now_dt()  # repeatable
    assert engine._get_now() == NOW.isoformat()


@pytest.mark.unit
def test_add_identifier_stamps_injected_now() -> None:
    """A domain write (add_identifier) stamps observed_at from the injected clock.

    Regression for the stray `datetime.now()` calls that ignored the injected
    clock — repeated runs with the same `now` must produce identical timestamps.
    """
    timestamps: list[str] = []
    for _ in range(2):
        engine = PeopleEngine(db_path=":memory:", now=NOW)
        engine.initialize()
        signal = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
        engine.assert_identities([signal])
        cid = engine.get_canonical_id_for_identifier(
            IdentifierType.email,
            "alice@example.com",
        )
        assert cid is not None
        engine.add_identifier(
            str(cid.value),
            "phone_e164",
            "+15550001234",
            "manual add",
            source="manual",
        )
        conn = engine._conn_or_raise()
        row = conn.execute(
            "SELECT observed_at FROM identifiers WHERE value = ?",
            ("+15550001234",),
        ).fetchone()
        assert row is not None
        timestamps.append(str(row[0]))

    assert timestamps[0] == timestamps[1]  # deterministic across runs
    assert NOW.isoformat() in timestamps[0]  # stamped the injected clock


@pytest.mark.unit
def test_list_identifier_rows_returns_opaque_row_ids() -> None:
    """list_identifier_rows exposes each identifier's opaque row id (the remove/split handle).

    The returned id is the ``identifiers.seq`` PK as a string — the exact handle
    ``remove_identifier`` / ``merge_persons_split_person`` target — plus type/value only (no PII
    beyond what the owner already sees, RZI-008-safe).
    """
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
    engine.assert_identities([signal])
    cid = engine.get_canonical_id_for_identifier(IdentifierType.email, "alice@example.com")
    assert cid is not None
    engine.add_identifier(str(cid.value), "phone_e164", "+15550001234", "add", source="manual")

    rows = engine.list_identifier_rows(str(cid.value))
    assert {r["value"] for r in rows} == {"alice@example.com", "+15550001234"}
    for r in rows:
        assert set(r) == {"id", "identifier_type", "value"}
        assert r["id"].isdigit()  # the opaque integer seq handle, as a string

    # The id must actually target the row: removing by it deletes exactly that identifier.
    phone_row = next(r for r in rows if r["value"] == "+15550001234")
    engine.remove_identifier(str(cid.value), phone_row["id"], "remove", source="manual")
    remaining = {r["value"] for r in engine.list_identifier_rows(str(cid.value))}
    assert remaining == {"alice@example.com"}


# ---------------------------------------------------------------------------
# 2.5 health()
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_health_returns_person_count() -> None:
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
    engine.assert_identities([signal, signal])  # second call merges into same person

    # Insert a second distinct person
    signal2 = make_signal([make_identifier(IdentifierType.email, "bob@example.com")])
    engine.assert_identities([signal2])

    h = engine.health()
    assert h["status"] == "ready"
    assert h["person_count"] == 2
    assert h["engine"] == "people"


# ---------------------------------------------------------------------------
# 4.8 assert_identities: new signal creates new person
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_new_signal_creates_new_person() -> None:
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
    ids = engine.assert_identities([signal])
    assert len(ids) == 1
    assert isinstance(ids[0], CanonicalID)
    assert engine.health()["person_count"] == 1


# ---------------------------------------------------------------------------
# 4.9 assert_identities: same email merges into existing person
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_same_email_merges_into_existing_person() -> None:
    engine = make_engine()
    # First signal: create person with email
    signal1 = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
    [id1] = engine.assert_identities([signal1])

    # Second signal: same email + a new Slack UID
    signal2 = make_signal(
        [
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.slack_uid, "U12345"),
        ]
    )
    [id2] = engine.assert_identities([signal2])

    assert id1 == id2
    assert engine.health()["person_count"] == 1

    # Slack UID should now resolve to the same person
    resolved = engine.resolve(make_identifier(IdentifierType.slack_uid, "U12345"))
    assert resolved == id1


@pytest.mark.unit
def test_identity_assertion_appends_candidate_and_projection_state() -> None:
    """assert_identities records a replayable candidate before typed identity state exists."""
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])

    [canonical] = engine.assert_identities([signal])

    conn = engine._conn_or_raise()
    finding_count = conn.execute("SELECT COUNT(*) FROM identity_candidate_findings").fetchone()[0]
    state = conn.execute("SELECT canonical_id, status FROM identity_projection_state").fetchone()
    assert finding_count == 1
    assert state == (str(canonical.value), "projected")


@pytest.mark.unit
def test_identity_candidate_append_is_replay_idempotent() -> None:
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])

    [first] = engine.assert_identities([signal])
    [second] = engine.assert_identities([signal])

    conn = engine._conn_or_raise()
    finding_count = conn.execute("SELECT COUNT(*) FROM identity_candidate_findings").fetchone()[0]
    projection_count = conn.execute("SELECT COUNT(*) FROM identity_projection_state").fetchone()[0]
    assert second == first
    assert finding_count == 1
    assert projection_count == 1


@pytest.mark.unit
def test_identity_reproject_from_log_is_deterministic() -> None:
    """Replaying candidate findings rebuilds the same identifier grouping."""
    engine = make_engine()
    signals = [
        make_signal([make_identifier(IdentifierType.email, "alice@example.com")]),
        make_signal([make_identifier(IdentifierType.email, "bob@example.com")]),
        make_signal(
            [
                make_identifier(IdentifierType.email, "alice@example.com"),
                make_identifier(IdentifierType.slack_uid, "U12345"),
            ]
        ),
    ]
    engine.assert_identities(signals)

    before = _partition_by_resolved_identifiers(
        engine,
        [
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.slack_uid, "U12345"),
            make_identifier(IdentifierType.email, "bob@example.com"),
        ],
    )

    result = engine.project_identities(NOW, reset=True)
    after = _partition_by_resolved_identifiers(
        engine,
        [
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.slack_uid, "U12345"),
            make_identifier(IdentifierType.email, "bob@example.com"),
        ],
    )

    assert result["identity_candidates_processed"] == 3
    assert before == after


@pytest.mark.unit
def test_soft_key_match_never_merges_at_any_threshold_and_replays_identically() -> None:
    """A shared soft key plus similar names is a review candidate at every threshold setting.

    Contract change (probabilistic-matching): this used to merge at threshold 0.70 and split
    again on replay at 0.99. Soft evidence no longer changes membership, so the legacy
    threshold is inert and a replay reproduces the same two people.
    """
    engine = PeopleEngine(db_path=":memory:", now=NOW, soft_merge_threshold=0.70)
    engine.initialize()
    signal_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.url, "https://alice.example"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Alice Smith", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    signal_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "alicia@example.com"),
            make_identifier(IdentifierType.url, "https://alice.example"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Alicia Smith", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([signal_a, signal_b])
    assert engine.health()["person_count"] == 2
    [candidate] = engine.get_pending_candidates()
    assert candidate["reasons"]["producer"] == "soft_key"

    engine.soft_merge_threshold = 0.99
    result = engine.project_identities(NOW, reset=True)

    assert result["person_count"] == 2
    alice = engine.resolve(make_identifier(IdentifierType.email, "alice@example.com"))
    alicia = engine.resolve(make_identifier(IdentifierType.email, "alicia@example.com"))
    assert alice is not None
    assert alicia is not None
    assert alice != alicia


# ---------------------------------------------------------------------------
# 4.10 assert_identities: conflicting signals merge into oldest canonical
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_conflicting_signals_merge_into_oldest() -> None:
    engine = make_engine()

    # Create person A (email only)
    signal_a = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
    [id_a] = engine.assert_identities([signal_a])

    # Create person B (phone only)
    signal_b = make_signal([make_identifier(IdentifierType.phone_e164, "+15550100100")])
    [id_b] = engine.assert_identities([signal_b])

    assert id_a != id_b
    assert engine.health()["person_count"] == 2

    # Signal containing both -- should merge A and B
    signal_merge = make_signal(
        [
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.phone_e164, "+15550100100"),
        ]
    )
    [id_merged] = engine.assert_identities([signal_merge])

    assert engine.health()["person_count"] == 1
    # Winning canonical should be the oldest (id_a was created first)
    assert id_merged == id_a


# ---------------------------------------------------------------------------
# 4.11 assert_identities returns one ID per signal
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_assert_identities_returns_one_id_per_signal() -> None:
    engine = make_engine()
    signals = [
        make_signal([make_identifier(IdentifierType.email, "a@example.com")]),
        make_signal([make_identifier(IdentifierType.email, "b@example.com")]),
        make_signal([make_identifier(IdentifierType.email, "c@example.com")]),
    ]
    ids = engine.assert_identities(signals)
    assert len(ids) == 3
    assert len(set(id_.value for id_ in ids)) == 3  # all distinct


# ---------------------------------------------------------------------------
# 4.12 Transaction rollback on error
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_transaction_rollback_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3 as _sqlite3

    import universal_contacts.resolution as _resolution

    engine = make_engine()

    # After the module split, _create_person lives in resolution.py.
    # Patch it there so process_signal picks up the failing version.
    def failing_create(
        conn: Any,
        signal: IdentitySignal,
        normalized_pairs: list[tuple[RawIdentifier, str]],
        preferred_name: str,
        now: str,
        fts_available: bool = True,
    ) -> str:
        raise _sqlite3.OperationalError("simulated DB error")

    monkeypatch.setattr(_resolution, "_create_person", failing_create)

    signal = make_signal([make_identifier(IdentifierType.email, "new@example.com")])
    with pytest.raises(_sqlite3.OperationalError):
        engine.assert_identities([signal])

    # DB should be unchanged
    assert engine.health()["person_count"] == 0


# ---------------------------------------------------------------------------
# 5.9 resolve finds person by email
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_resolve_finds_person_by_email() -> None:
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.email, "Alice@Example.COM")])
    [expected_id] = engine.assert_identities([signal])

    # Case-insensitive lookup
    found = engine.resolve(make_identifier(IdentifierType.email, "alice@example.com"))
    assert found == expected_id


# ---------------------------------------------------------------------------
# 5.10 resolve returns None for unknown identifier
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_resolve_returns_none_for_unknown() -> None:
    engine = make_engine()
    result = engine.resolve(make_identifier(IdentifierType.email, "nobody@example.com"))
    assert result is None


# ---------------------------------------------------------------------------
# 5.11 search returns multiple matches for common name
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_search_returns_multiple_matches() -> None:
    engine = make_engine()
    # Insert 3 "Scott" people via email (name derived from local part)
    for letter in ("a", "b", "c"):
        signal = make_signal([make_identifier(IdentifierType.email, f"scott.{letter}@example.com")])
        engine.assert_identities([signal])

    results = engine.search("scott")
    assert len(results) == 3


# ---------------------------------------------------------------------------
# 5.12 search respects limit
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_search_respects_limit() -> None:
    engine = make_engine()
    for i in range(20):
        signal = make_signal([make_identifier(IdentifierType.email, f"alex{i}@example.com")])
        engine.assert_identities([signal])

    results = engine.search("alex", limit=5)
    assert len(results) == 5


# ---------------------------------------------------------------------------
# 5.13 search returns empty list for no match
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_search_email_like_query_uses_fts_not_the_like_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Raw "@"/"." are FTS5 syntax: `alice@example.com*` raised a syntax error and every owner-email
    # lookup silently degraded to LIKE (seen at every packaged boot, 2026-10-02). A quoted prefix
    # phrase keeps the FTS path AND still finds the person.
    engine = make_engine()
    engine.assert_identities(
        [make_signal([make_identifier(IdentifierType.email, "alice.ex@example.com")])]
    )
    with caplog.at_level(logging.WARNING):
        results = engine.search("alice.ex@example")
    assert len(results) == 1
    assert "FTS5 search failed" not in caplog.text


def test_search_finds_a_person_by_an_older_identifier_after_accretion(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Accreting a second address re-indexed ONLY the new signal's values, so the first address
    # vanished from the FTS index (masked for months by the LIKE fallback).
    engine = make_engine()
    [cid] = engine.assert_identities(
        [make_signal([make_identifier(IdentifierType.email, "bob.one@example.com")])]
    )
    engine.assert_identities(
        [make_signal([make_identifier(IdentifierType.email, "bob.one@example.org")])]
    )
    with caplog.at_level(logging.WARNING):
        results = engine.search("bob.one@example.com")
    assert [r.canonical_id for r in results] == [cid]
    assert "FTS5 search failed" not in caplog.text


def test_search_returns_empty_for_no_match() -> None:
    engine = make_engine()
    results = engine.search("Zzzyx")
    assert results == []


# ---------------------------------------------------------------------------
# 4.5 soft_merge_threshold validation
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_invalid_threshold_raises_config_error() -> None:
    with pytest.raises(ConfigError):
        PeopleEngine(db_path=":memory:", now=NOW, soft_merge_threshold=1.5)


@pytest.mark.unit
def test_zero_threshold_raises_config_error() -> None:
    with pytest.raises(ConfigError):
        PeopleEngine(db_path=":memory:", now=NOW, soft_merge_threshold=0.0)


@pytest.mark.unit
def test_negative_threshold_raises_config_error() -> None:
    with pytest.raises(ConfigError):
        PeopleEngine(db_path=":memory:", now=NOW, soft_merge_threshold=-0.1)


# ---------------------------------------------------------------------------
# 4.6 default threshold is 0.85
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_default_soft_merge_threshold() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    assert engine.soft_merge_threshold == 0.85


# ---------------------------------------------------------------------------
# Soft-key routing: hard key takes priority
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_hard_key_match_ignores_soft_keys() -> None:
    """When a hard-key identifier matches, soft-key identifiers are irrelevant."""
    engine = make_engine()
    signal_a = make_signal([make_identifier(IdentifierType.email, "alice@example.com")])
    [id_a] = engine.assert_identities([signal_a])

    # Signal with the same email (hard) plus a URL (soft) -- still maps to id_a
    signal_b = make_signal(
        [
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.url, "https://alice.io"),
        ]
    )
    [id_b] = engine.assert_identities([signal_b])
    assert id_a == id_b
    assert engine.health()["person_count"] == 1


@pytest.mark.unit
def test_soft_key_only_matching_names_queues_review_candidate() -> None:
    """A second signal with a URL that already exists + an identical name is NOT attached.

    Contract change (probabilistic-matching): a soft key plus a matching name used to attach
    the signal to the existing person. It now creates a second person and queues the pair for
    the owner, with the shared handle and the name both named in the explanation.
    """
    engine = make_engine()

    # Person A: created via email + URL
    signal_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "gabe1@example.com"),
            make_identifier(IdentifierType.url, "https://gabrielrivera.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Gabe Rivera", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    [id_a] = engine.assert_identities([signal_a])
    assert engine.health()["person_count"] == 1

    # Person B: new email + same URL + identical name → review candidate, never an attach
    signal_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "gabe2@example.com"),
            make_identifier(IdentifierType.url, "https://gabrielrivera.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Gabe Rivera", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    [id_b] = engine.assert_identities([signal_b])

    assert id_a != id_b, "A soft key and a matching name must not attach automatically"
    assert engine.health()["person_count"] == 2
    [candidate] = engine.get_pending_candidates()
    assert {candidate["a_canonical_id"], candidate["b_canonical_id"]} == {
        str(id_a.value),
        str(id_b.value),
    }
    levels = {line["family"]: line["level"] for line in candidate["reasons"]["evidence"]}
    assert levels["name"] == "exact_full_name"
    assert levels["account"] == "same_handle"
    assert engine.merges_since(0) == []


@pytest.mark.unit
def test_soft_key_only_dissimilar_names_does_not_merge() -> None:
    """A signal with a URL that exists + dissimilar name should create a new person."""
    engine = make_engine()

    # Alice: created with email + company URL
    signal_alice = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "alice@acmecorp.com"),
            make_identifier(IdentifierType.url, "https://acmecorp.com"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Alice Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([signal_alice])
    assert engine.health()["person_count"] == 1

    # Bob: new email + same company URL + different name → should NOT attach to Alice
    signal_bob = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "bob@acmecorp.com"),
            make_identifier(IdentifierType.url, "https://acmecorp.com"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Bob Martinez", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([signal_bob])

    assert engine.health()["person_count"] == 2, (
        "Different names sharing a company URL should remain separate persons"
    )


@pytest.mark.unit
def test_soft_merge_threshold_no_longer_causes_merge() -> None:
    """Contract change (probabilistic-matching): lowering the legacy threshold merges nothing."""
    engine = PeopleEngine(db_path=":memory:", now=NOW, soft_merge_threshold=0.70)
    engine.initialize()

    # Two "Alice Smith" contacts sharing a URL -- token_sort_ratio("Alice Smith","Alice Smith")=100
    # score = 0.40 + 0.45 = 0.85. Even at 0.70 threshold they merge.
    # Use slightly different names so score ~0.75 (between 0.70 and 0.85)
    # "Alice Smith" vs "Alicia Smith" → token_sort_ratio ≈ 83 → name_weight ≈ 0.37 → total ≈ 0.77
    signal_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "alice@example.com"),
            make_identifier(IdentifierType.url, "https://alice.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Alice Smith", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([signal_a])

    signal_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.email, "alicia@example.com"),
            make_identifier(IdentifierType.url, "https://alice.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Alicia Smith", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([signal_b])
    assert engine.health()["person_count"] == 2, (
        "no soft score may merge 'Alice Smith'/'Alicia Smith' + shared URL at any threshold"
    )
    assert len(engine.get_pending_candidates()) == 1


@pytest.mark.unit
def test_soft_key_match_explains_itself_in_candidate_reasons() -> None:
    """Contract change (probabilistic-matching): the soft-key near miss is no longer written to
    ``soft_match_log``; the queued candidate carries the full explanation instead."""
    engine = make_engine()
    for email in ("alice@example.com", "alice2@example.com"):
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[
                        make_identifier(IdentifierType.email, email),
                        make_identifier(IdentifierType.url, "https://alice.io"),
                    ],
                    co_occurrence_context="test identity",
                    display_name=IdentityName(value="Alice Smith", source="test", confidence=0.8),
                    source="test",
                    observed_at=NOW,
                )
            ]
        )

    conn = engine._conn_or_raise()
    assert conn.execute("SELECT COUNT(*) FROM soft_match_log").fetchone()[0] == 0
    [candidate] = engine.get_pending_candidates()
    reasons = candidate["reasons"]
    assert reasons["model_version"]
    assert reasons["prior"] == 0.0001
    assert candidate["score"] == reasons["posterior"]
    assert {line["family"] for line in reasons["evidence"]} >= {"name", "email", "account"}


# ---------------------------------------------------------------------------
# Gmail email normalization -- dot/plus canonicalization
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_gmail_dotted_and_plain_resolve_to_same_person() -> None:
    engine = make_engine()
    signal_a = make_signal([make_identifier(IdentifierType.email, "sam.rivera@gmail.com")])
    signal_b = make_signal([make_identifier(IdentifierType.email, "samrivera@gmail.com")])
    [id_a] = engine.assert_identities([signal_a])
    [id_b] = engine.assert_identities([signal_b])
    assert id_a == id_b, "Gmail dot variant must resolve to same person"
    assert engine.health()["person_count"] == 1


@pytest.mark.unit
def test_gmail_plus_tag_resolves_to_same_person() -> None:
    engine = make_engine()
    signal_a = make_signal([make_identifier(IdentifierType.email, "sam@gmail.com")])
    signal_b = make_signal([make_identifier(IdentifierType.email, "sam+work@gmail.com")])
    [id_a] = engine.assert_identities([signal_a])
    [id_b] = engine.assert_identities([signal_b])
    assert id_a == id_b, "Gmail +tag variant must resolve to same person"
    assert engine.health()["person_count"] == 1


@pytest.mark.unit
def test_non_gmail_plus_is_distinct() -> None:
    engine = make_engine()
    signal_a = make_signal([make_identifier(IdentifierType.email, "sam@company.com")])
    signal_b = make_signal([make_identifier(IdentifierType.email, "sam+work@company.com")])
    engine.assert_identities([signal_a])
    engine.assert_identities([signal_b])
    assert engine.health()["person_count"] == 2, (
        "Non-Gmail plus-tags must not be stripped -- treated as distinct addresses"
    )


# ---------------------------------------------------------------------------
# Name-only merge tests (tasks 8.1-8.8)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_is_excluded_initials_only() -> None:
    assert PeopleEngine._is_excluded_from_name_merge("G. Rivera") is True


@pytest.mark.unit
def test_is_excluded_single_word() -> None:
    assert PeopleEngine._is_excluded_from_name_merge("Madonna") is True


@pytest.mark.unit
def test_is_excluded_short_name() -> None:
    assert PeopleEngine._is_excluded_from_name_merge("Jo") is True


@pytest.mark.unit
def test_is_not_excluded_full_name() -> None:
    assert PeopleEngine._is_excluded_from_name_merge("Zorvan Quillabrook") is False


@pytest.mark.unit
def test_rare_name_with_distinct_hard_ids_surfaces_merge_candidate() -> None:
    """Two rare same-name records with distinct hard IDs stay separate pending review."""
    engine = make_engine()
    signal_a = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-A")],
        co_occurrence_context="test identity",
        display_name="Zorvan Quillabrook",
    )
    signal_b = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-B")],
        co_occurrence_context="test identity",
        display_name="Zorvan Quillabrook",
    )
    [id_a] = engine.assert_identities([signal_a])
    [id_b] = engine.assert_identities([signal_b])
    assert id_a != id_b, "Rare identical names with distinct hard IDs must not auto-merge"
    assert engine.health()["person_count"] == 2
    candidates = engine.get_pending_candidates()
    assert len(candidates) == 1
    assert candidates[0]["reasons"]["match_type"] == "exact_full_name"


@pytest.mark.unit
def test_common_name_does_not_auto_merge() -> None:
    """Two John Smiths with no shared IDs must remain separate."""
    engine = make_engine()
    signal_a = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-A")],
        co_occurrence_context="test identity",
        display_name="John Smith",
    )
    signal_b = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-B")],
        co_occurrence_context="test identity",
        display_name="John Smith",
    )
    engine.assert_identities([signal_a])
    engine.assert_identities([signal_b])
    assert engine.health()["person_count"] == 2, "Common names must NOT auto-merge"


@pytest.mark.unit
def test_split_person_produces_two_distinct_canonicals() -> None:
    engine = make_engine()
    signal = make_signal(
        [
            make_identifier(IdentifierType.apple_contact_id, "contact-A"),
            make_identifier(IdentifierType.apple_contact_id, "contact-B"),
            make_identifier(IdentifierType.email, "shared@example.com"),
        ],
        co_occurrence_context="test identity",
        display_name="Merged Person",
    )
    [cid] = engine.assert_identities([signal])
    original_id = str(cid.value)

    new_id = engine.split_person(original_id, ["contact-B"])

    assert new_id != original_id
    assert engine.health()["person_count"] == 2


@pytest.mark.unit
def test_split_person_contact_ids_follow_to_new_canonical() -> None:
    engine = make_engine()
    signal = make_signal(
        [
            make_identifier(IdentifierType.apple_contact_id, "contact-A"),
            make_identifier(IdentifierType.apple_contact_id, "contact-B"),
        ],
        co_occurrence_context="test identity",
        display_name="Merged Person",
    )
    [cid] = engine.assert_identities([signal])
    original_id = str(cid.value)

    new_id = engine.split_person(original_id, ["contact-B"])

    # contact-B's apple_contact_id should be on the new canonical
    ident = RawIdentifier(
        identifier_type=IdentifierType.apple_contact_id,
        value="contact-B",
        source="test",
        observed_at=NOW,
    )
    resolved = engine.resolve(ident)
    assert resolved is not None
    assert str(resolved.value) == new_id


@pytest.mark.unit
def test_split_person_raises_on_empty_list() -> None:
    from universal_contacts.errors import InvalidSplitError

    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.apple_contact_id, "contact-A")])
    [cid] = engine.assert_identities([signal])
    with pytest.raises(InvalidSplitError):
        engine.split_person(str(cid.value), [])


@pytest.mark.unit
def test_split_person_raises_when_all_contacts_split_off() -> None:
    from universal_contacts.errors import InvalidSplitError

    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.apple_contact_id, "contact-A")])
    [cid] = engine.assert_identities([signal])
    with pytest.raises(InvalidSplitError):
        engine.split_person(str(cid.value), ["contact-A"])


@pytest.mark.unit
def test_veto_blocks_re_merge_after_split() -> None:
    """After split_person, re-asserting both signals must keep them separate."""
    engine = make_engine()
    signal_a = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-A")],
        co_occurrence_context="test identity",
        display_name="Zorvan Quillabrook",
    )
    signal_b = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-B")],
        co_occurrence_context="test identity",
        display_name="Zorvan Quillabrook",
    )
    [id_a] = engine.assert_identities([signal_a])
    [id_b] = engine.assert_identities([signal_b])
    assert id_a != id_b
    candidate = engine.get_pending_candidates()[0]
    winner = engine.accept_merge(candidate["id"])

    # Split them apart
    merged_id = str(winner.value)
    new_id = engine.split_person(merged_id, ["contact-B"])
    assert new_id != merged_id
    assert engine.health()["person_count"] == 2

    # Re-assert signal_b -- veto must prevent a new candidate or re-merge
    [_id_b2] = engine.assert_identities([signal_b])
    assert engine.health()["person_count"] == 2, "Veto must prevent re-merge after split"
    assert engine.get_pending_candidates() == []


@pytest.mark.unit
def test_get_merge_history_returns_rows_for_merged_contact() -> None:
    engine = make_engine()
    signal_a = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-A")],
        co_occurrence_context="test identity",
        display_name="Zorvan Quillabrook",
    )
    signal_b = make_signal(
        [make_identifier(IdentifierType.apple_contact_id, "contact-B")],
        co_occurrence_context="test identity",
        display_name="Zorvan Quillabrook",
    )
    engine.assert_identities([signal_a, signal_b])
    candidate = engine.get_pending_candidates()[0]
    engine.accept_merge(candidate["id"])

    history = engine.get_merge_history("contact-A")
    assert len(history) >= 1
    assert any(h["merge_type"] == "soft" for h in history)


@pytest.mark.unit
def test_get_merge_history_empty_for_unmerged_contact() -> None:
    engine = make_engine()
    signal = make_signal([make_identifier(IdentifierType.apple_contact_id, "contact-X")])
    engine.assert_identities([signal])
    assert engine.get_merge_history("contact-X") == []


@pytest.mark.unit
def test_name_only_merge_determinism() -> None:
    """Same two rare-name signals produce identical merge grouping across two engine instances."""
    signals = [
        make_signal(
            [make_identifier(IdentifierType.apple_contact_id, "contact-A")],
            co_occurrence_context="test identity",
            display_name="Zorvan Quillabrook",
        ),
        make_signal(
            [make_identifier(IdentifierType.apple_contact_id, "contact-B")],
            co_occurrence_context="test identity",
            display_name="Zorvan Quillabrook",
        ),
    ]

    def partition(ids: list[CanonicalID]) -> frozenset[tuple[int, ...]]:
        groups: dict[str, list[int]] = {}
        for i, cid in enumerate(ids):
            key = str(cid.value)
            groups.setdefault(key, []).append(i)
        return frozenset(tuple(sorted(g)) for g in groups.values())

    engine1 = make_engine()
    ids1 = engine1.assert_identities(signals)

    engine2 = make_engine()
    ids2 = engine2.assert_identities(signals)

    assert partition(ids1) == partition(ids2), "Name-only merge must be deterministic"


# ---------------------------------------------------------------------------
# Owner context helpers (tasks 1.4-1.7)
# ---------------------------------------------------------------------------


def _assert_identity(
    engine: PeopleEngine, identifiers: list[RawIdentifier], is_self: bool = False
) -> CanonicalID:
    signal = IdentitySignal(
        identifiers=identifiers,
        co_occurrence_context="owner identity",
        display_name=IdentityName(value="Test User", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
        is_self=is_self,
    )
    results = engine.assert_identities([signal])
    return results[0]


@pytest.mark.unit
def test_get_owner_work_domains_filters_consumer() -> None:
    """Owner with work + consumer email → only work domain returned."""
    engine = make_engine()
    owner_id = _assert_identity(
        engine,
        [
            make_identifier(IdentifierType.email, "alice@acme.com"),
            make_identifier(IdentifierType.email, "alice@gmail.com"),
        ],
        is_self=True,
    )
    domains = engine.get_owner_work_domains(owner_id)
    assert domains == frozenset({"acme.com"})


@pytest.mark.unit
def test_get_owner_work_domains_only_consumer_returns_empty() -> None:
    """Owner with only consumer emails → empty frozenset."""
    engine = make_engine()
    owner_id = _assert_identity(
        engine,
        [
            make_identifier(IdentifierType.email, "alice@gmail.com"),
            make_identifier(IdentifierType.email, "alice@icloud.com"),
        ],
        is_self=True,
    )
    domains = engine.get_owner_work_domains(owner_id)
    assert domains == frozenset()


@pytest.mark.unit
def test_get_owner_surnames_hyphenated() -> None:
    """Hyphenated surname produces full form plus both parts."""
    engine = make_engine()
    # Create owner with hyphenated surname encoded in co_occurrence_context
    signal = IdentitySignal(
        identifiers=[make_identifier(IdentifierType.email, "alice@example.com")],
        co_occurrence_context="contacts identity",
        display_name=IdentityName(value="Alice Smith-Jones", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
        is_self=True,
    )
    results = engine.assert_identities([signal])
    owner_id = results[0]
    surnames = engine.get_owner_surnames(owner_id)
    assert "smith-jones" in surnames
    assert "smith" in surnames
    assert "jones" in surnames


@pytest.mark.unit
def test_get_owner_surnames_no_preferred_name_returns_empty() -> None:
    """Owner with no preferred_name → empty frozenset, no exception."""
    engine = make_engine()
    owner_id = _assert_identity(
        engine,
        [make_identifier(IdentifierType.email, "noname@example.com")],
        is_self=True,
    )
    # Verify no crash even when preferred_name may be None or empty
    surnames = engine.get_owner_surnames(owner_id)
    assert isinstance(surnames, frozenset)
