"""Behavioural coverage for ``PeopleEngine`` paths the scenario suites do not reach.

Every test runs the real engine over an in-memory (or tmp_path) SQLite store with synthetic
records — invented rare names, ``*.example`` domains, ``+1555-01xx`` numbers — and asserts the
observable outcome: return values, persisted rows, typed errors.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from universal_contacts import engine as engine_module
from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import (
    CandidateNotFoundError,
    InvalidSplitError,
    MergeError,
    PeopleError,
    PersonNotFoundError,
)
from universal_contacts.schemas.directory import (
    DirectoryCard,
    DirectoryIdentifier,
    DirectoryRelation,
)
from universal_contacts.schemas.errors import (
    OwnerNotConfirmedError,
    ResolutionError,
    StorageError,
)
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    ForgetScope,
    IdentifierType,
    IdentityName,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.owner_profile import OwnerCandidate
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()
LATER = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)

E = IdentifierType.email
CE = IdentifierType.calendar_email
P = IdentifierType.phone_e164
CN = IdentifierType.apple_contact_id
URL = IdentifierType.url


def _engine(**kwargs: Any) -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW, **kwargs)
    engine.initialize()
    return engine


def _sig(
    idents: list[tuple[IdentifierType, str]],
    name: str | None = None,
    *,
    source: str = "test_source",
    is_self: bool = False,
    observed_at: datetime = NOW,
) -> IdentitySignal:
    return make_identity_signal(
        [
            make_identifier(v, identifier_type=t, source=source, observed_at=observed_at)
            for t, v in idents
        ],
        display_name=IdentityName(value=name, source=source, confidence=0.9) if name else None,
        source=source,
        is_self=is_self,
        co_occurrence_context="coverage",
        observed_at=observed_at,
    )


def _person(
    engine: PeopleEngine, *idents: tuple[IdentifierType, str], name: str | None = None
) -> str:
    [cid] = engine.assert_identities([_sig(list(idents), name)])
    return str(cid.value)


def _cid(pid: str) -> CanonicalID:
    return CanonicalID(value=UUID(pid))


def _raw_identifier_row(engine: PeopleEngine, pid: str, itype: str, value: str) -> None:
    """A row as an older build or importer may have written it (type outside today's enum)."""
    conn = engine._conn_or_raise()
    with conn:
        storage.insert_identifier(conn, pid, itype, value, value, "legacy_import", NOW_S)


# ── initialization / health ───────────────────────────────────────────────────


class _NoFtsConnection(sqlite3.Connection):
    """A SQLite build compiled without FTS5 (system boundary)."""

    message = "no such module: fts5"

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:  # type: ignore[override]
        if "USING fts5" in sql:
            raise sqlite3.OperationalError(self.message)
        return super().execute(sql, *args)


def _no_fts_engine(
    monkeypatch: pytest.MonkeyPatch, message: str = _NoFtsConnection.message
) -> PeopleEngine:
    class _Conn(_NoFtsConnection):
        pass

    _Conn.message = message

    def _connect(
        path: str, *, check_same_thread: bool = True, timeout: float = 15.0
    ) -> sqlite3.Connection:
        return sqlite3.connect(
            path, timeout=timeout, check_same_thread=check_same_thread, factory=_Conn
        )

    monkeypatch.setattr(engine_module, "connect_user_store", _connect)
    return _engine()


def test_engine_without_fts5_falls_back_to_like_search(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _no_fts_engine(monkeypatch)
    assert engine._fts_available is False
    pid = _person(engine, (E, "orla@quill.example"), name="Orla Brevik")
    assert [str(p.canonical_id) for p in engine.search("brevik")] == [pid]
    assert [str(p.canonical_id) for p in engine.search("orla@quill")] == [pid]
    with pytest.raises(PeopleError, match="FTS5"):
        engine.reindex()
    assert engine.health()["fts_available"] is False


def test_unexpected_fts_setup_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        _no_fts_engine(monkeypatch, message="disk I/O error")


def test_health_before_initialize_reports_unavailable() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    status = engine.health()
    assert status["status"] == "unavailable" and status["person_count"] == 0


def test_health_reports_degraded_on_storage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()

    def _broken(_conn: sqlite3.Connection) -> int:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(storage, "count_persons", _broken)
    status = engine.health()
    assert status["status"] == "degraded"
    assert "malformed" in status["detail"]


def test_bootstrap_family_stubs_are_indexed_for_search() -> None:
    from universal_contacts.bootstrap.contacts_me_proactive import MeCardData
    from universal_contacts.bootstrap.family_sharing import FamilySharingParticipant
    from universal_contacts.bootstrap.signals import NullOwnerSignalReader

    class _Family:
        def read(self) -> list[FamilySharingParticipant]:
            return [
                FamilySharingParticipant(
                    name="Ysolde Quorn",
                    role="child",
                    age=None,
                    inferred_relation="child",
                    confidence=0.9,
                )
            ]

    class _Me:
        def read(self) -> MeCardData:
            return MeCardData()

    engine = _engine(
        signal_reader=NullOwnerSignalReader(), family_reader=_Family(), me_reader=_Me()
    )
    stubs = engine.get_bootstrap_family_stubs()
    assert stubs, "family sharing member must become a stub person"
    assert any(str(p.canonical_id) == stubs[0].canonical_id for p in engine.search("Ysolde"))
    assert engine.get_held_owner_signals() == list(engine._bootstrap.get_held_signals())
    assert isinstance(engine.get_bootstrap_work_domains(), frozenset)


def test_bootstrap_accessors_are_empty_without_bootstrap() -> None:
    engine = _engine()
    assert engine.get_held_owner_signals() == []
    assert engine.get_bootstrap_family_stubs() == []
    assert engine.get_bootstrap_work_domains() == frozenset()


# ── assert_identities replay paths ────────────────────────────────────────────


def test_quarantined_projection_row_is_re_resolved_not_replayed() -> None:
    engine = _engine()
    signal = _sig([(E, "quorn@quill.example")], "Ada Quorn")
    [first] = engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    digest = storage.identity_signal_input_digest(signal, conn)
    [row] = storage.bulk_load_identity_projection_states(conn, [digest]).values()
    with conn:
        storage.quarantine_identity_projection(conn, str(row["finding_id"]), "manual", NOW_S)

    [again] = engine.assert_identities([signal])
    assert again == first
    assert engine.last_replay_counters is not None
    assert engine.last_replay_counters["hits"] == 0
    assert engine.last_replay_counters["resolver_invocations"] == 1
    assert engine.last_replay_counters["stale_version"] == 0


def test_demoted_person_revives_when_seen_again() -> None:
    engine = _engine()
    pid = _person(engine, (E, "revive@quill.example"), name="Ada Quorn")
    engine.demote_person(pid, NOW)
    conn = engine._conn_or_raise()
    assert not storage.is_live_person(conn, pid)

    [back] = engine.assert_identities(
        [_sig([(E, "revive@quill.example"), (URL, "https://q.example/a")])]
    )
    assert str(back.value) == pid
    assert storage.is_live_person(conn, pid)


def test_reset_projection_replays_the_bootstrapped_owner() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quorn")
    engine.set_owner(_cid(owner))
    # An identifier row whose type an older build wrote is skipped from the seed, not fatal.
    _raw_identifier_row(engine, owner, "fax", "5550100")
    summary = engine.project_identities(reset=True)
    assert summary["person_count"] >= 1
    rebuilt_owner = engine.get_owner_id()
    assert rebuilt_owner is not None
    assert engine.resolve_value("owner@quill.example", E) == rebuilt_owner


def test_reset_projection_with_owner_holding_only_unknown_types_appends_no_seed() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    pid = "00000000-0000-4000-8000-00000000f00d"
    with conn:
        storage.create_person(conn, pid, "Ada Quorn", NOW_S)
    _raw_identifier_row(engine, pid, "fax", "5550100")
    engine.set_owner(_cid(pid))
    before = storage.count_identity_candidates(conn)
    engine._append_owner_projection_seed(NOW_S)
    assert storage.count_identity_candidates(conn) == before


def test_low_trust_self_stamp_on_unknown_typed_record_folds_into_owner() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quorn")
    engine.set_owner(_cid(owner))
    # A soft-only candidate (plus a legacy unknown-typed row) has no independent hard identity.
    [cand] = engine.assert_identities(
        [_sig([(URL, "https://q.example/me")], source="apple_calendar")]
    )
    cand_id = str(cand.value)
    _raw_identifier_row(engine, cand_id, "fax", "5550199")
    conn = engine._conn_or_raise()
    assert engine._has_independent_hard_key(conn, cand_id) is False

    [folded] = engine.assert_identities(
        [_sig([(URL, "https://q.example/me")], source="apple_calendar", is_self=True)]
    )
    assert str(folded.value) == owner


# ── owner confirmation ────────────────────────────────────────────────────────


def test_confirm_owner_rejects_unknown_person() -> None:
    engine = _engine()
    with pytest.raises(OwnerNotConfirmedError, match="no person"):
        engine.confirm_owner(_cid("00000000-0000-4000-8000-000000000001"))


def test_confirm_owner_candidate_prefers_its_live_canonical() -> None:
    engine = _engine()
    pid = _person(engine, (E, "me@quill.example"), name="Ada Quorn")
    owner = engine.confirm_owner(
        OwnerCandidate(canonical_id=pid, source="test", confidence=0.9, email=None)
    )
    assert str(owner.value) == pid
    assert engine.has_confirmed_owner()


def test_confirm_owner_candidate_without_person_or_email_is_refused() -> None:
    engine = _engine()
    with pytest.raises(OwnerNotConfirmedError, match="neither"):
        engine.confirm_owner(OwnerCandidate(source="test", confidence=0.9))
    assert engine.get_confirmed_owner() is None


# ── lookups ───────────────────────────────────────────────────────────────────


def test_resolve_batch_maps_only_known_identifiers() -> None:
    engine = _engine()
    pid = _person(engine, (E, "batch@quill.example"))
    known = make_identifier("Batch@Quill.example", identifier_type=E, observed_at=NOW)
    unknown = make_identifier("nobody@quill.example", identifier_type=E, observed_at=NOW)
    result = engine.resolve_batch([known, unknown])
    assert {k: str(v.value) for k, v in result.items()} == {"batch@quill.example": pid}


def test_find_person_by_address_known_only_from_calendar() -> None:
    engine = _engine()
    pid = _person(engine, (CE, "cal@quill.example"), name="Ada Quorn")
    found = engine.find_person("cal@quill.example")
    assert found is not None and str(found.canonical_id) == pid


def test_fuzzy_duplicates_skip_identical_names_already_reported_exactly() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Zephyrine Quillfeather")
    b = _person(engine, (E, "b@quill.example"), name="Zephyrine Quillfeather")
    groups = engine.find_duplicate_groups(fuzzy=True)
    facets = [g["facet"] for g in groups]
    assert facets.count("exact_name") == 1
    assert "name_similarity" not in facets
    [exact] = [g for g in groups if g["facet"] == "exact_name"]
    assert {m["canonical_id"] for m in exact["members"]} == {a, b}


def test_explain_match_unknown_candidate() -> None:
    with pytest.raises(CandidateNotFoundError):
        _engine().explain_match("no-such-candidate")


@pytest.mark.parametrize(
    ("kind", "kwargs", "message"),
    [
        ("nickname", {}, "Choose alias"),
        ("alias", {"value": ""}, "alias requires"),
        ("relationship", {"value": " "}, "relationship requires"),
        ("not_same", {"value": "x"}, "two people"),
    ],
)
def test_assert_fact_validates_its_shape(kind: str, kwargs: dict[str, Any], message: str) -> None:
    engine = _engine()
    pid = _person(engine, (E, "fact@quill.example"))
    with pytest.raises(PeopleError, match=message):
        engine.assert_fact(kind, pid, **kwargs)
    assert engine.get_owner_facts(pid) == []


def test_assert_fact_requires_live_distinct_people() -> None:
    engine = _engine()
    pid = _person(engine, (E, "fact@quill.example"))
    with pytest.raises(PersonNotFoundError, match="active people"):
        engine.assert_fact("not_same", pid, other_person_id="00000000-0000-4000-8000-000000000002")
    with pytest.raises(PeopleError, match="two distinct"):
        engine.assert_fact("not_same", pid, other_person_id=pid)
    assert engine.get_owner_facts(pid) == []


def test_get_person_unknown_returns_none() -> None:
    assert _engine().get_person(_cid("00000000-0000-4000-8000-000000000003")) is None


def test_forget_epoch_advances_on_every_forget_and_unforget() -> None:
    engine = _engine()
    pid = _person(engine, (E, "gone@quill.example"), name="Ada Quorn")
    start = engine.forget_epoch()
    engine.forget_person(_cid(pid), reason=None, scope=ForgetScope.whole_person, now=NOW)
    forgotten = engine.forget_epoch()
    engine.unforget_person(_cid(pid), now=LATER)
    restored = engine.forget_epoch()
    assert start == "0:"
    assert forgotten.startswith("1:") and restored.startswith("2:")
    assert len({start, forgotten, restored}) == 3


def test_forgotten_phone_named_person_label_is_never_the_raw_number() -> None:
    """Bug regression: ForgetRecord.label is display-safe, "never a raw identifier".

    A person known only by a phone number is named by that number; the label used to echo the
    raw phone number back instead of the generic display-safe label.
    """
    engine = _engine()
    pid = _person(engine, (P, "+15550100555"))  # preferred name is the raw phone number
    record = engine.forget_person(_cid(pid), reason=None, scope=ForgetScope.whole_person, now=NOW)
    assert record.label == "Someone you asked me to forget"
    assert [r.label for r in engine.get_forgotten()] == ["Someone you asked me to forget"]


def test_forgotten_handle_named_person_without_email_gets_generic_label() -> None:
    engine = _engine()
    pid = _person(engine, (IdentifierType.slack_uid, "U0QUORN12"))
    record = engine.forget_person(_cid(pid), reason=None, scope=ForgetScope.whole_person, now=NOW)
    assert record.label == "Someone you asked me to forget"


# ── entity kinds ──────────────────────────────────────────────────────────────


def test_reclassify_reapplies_drifted_owner_assertion() -> None:
    engine = _engine()
    pid = _person(engine, (E, "desk@quill.example"), name="Ada Quorn")
    engine.assert_entity_kind(pid, "organization", "it is a team inbox", "owner")
    conn = engine._conn_or_raise()
    with conn:
        storage.set_person_entity_kind(conn, pid, "person", "classifier", NOW_S)
    counts = engine.reclassify_entity_kinds(NOW)
    assert counts["owner_asserted"] == 1
    assert storage.get_person(conn, pid)["entity_kind"] == "organization"


def test_reclassify_never_overrules_an_owner_stamp_without_ledger_row() -> None:
    engine = _engine()
    pid = _person(engine, (E, "desk@quill.example"), name="Ada Quorn")
    conn = engine._conn_or_raise()
    with conn:
        storage.set_person_entity_kind(conn, pid, "service", "owner", NOW_S)
    counts = engine.reclassify_entity_kinds(NOW)
    assert counts["owner_asserted"] == 1
    assert storage.get_person(conn, pid)["entity_kind"] == "service"


# ── identifier corrections ────────────────────────────────────────────────────


def test_add_identifier_refuses_inactive_person_and_bad_phone() -> None:
    engine = _engine()
    with pytest.raises(PersonNotFoundError):
        engine.add_identifier(
            "00000000-0000-4000-8000-000000000004", "email", "x@q.example", "r", "owner"
        )
    pid = _person(engine, (E, "phone@quill.example"))
    with pytest.raises(PeopleError, match="phone number"):
        engine.add_identifier(pid, "phone_e164", "not a phone", "r", "owner")
    assert {r["identifier_type"] for r in engine.list_identifier_rows(pid)} == {"email"}


def test_set_preferred_name_updates_search_and_refuses_unknown() -> None:
    engine = _engine()
    pid = _person(engine, (E, "rename@quill.example"), name="Ada Quorn")
    engine.set_preferred_name(pid, "Adelind Quorn")
    assert storage.get_person(engine._conn_or_raise(), pid)["preferred_name"] == "Adelind Quorn"
    assert [str(p.canonical_id) for p in engine.search("Adelind")] == [pid]
    with pytest.raises(PersonNotFoundError):
        engine.set_preferred_name("00000000-0000-4000-8000-000000000005", "X")


# ── directory index + activation ──────────────────────────────────────────────


def _card(
    card_id: str,
    name: str,
    *idents: tuple[IdentifierType, str],
    source: str = "apple_contacts",
    is_me: bool = False,
    relations: tuple[tuple[str, str], ...] = (),
) -> DirectoryCard:
    all_idents = [DirectoryIdentifier(identifier_type=CN, value=card_id)]
    all_idents += [DirectoryIdentifier(identifier_type=t, value=v) for t, v in idents]
    digest = hashlib.sha256(f"{source}|{card_id}|{name}|{idents}|{relations}".encode()).hexdigest()
    return DirectoryCard(
        card_id=card_id,
        source=source,
        display_name=name,
        identifiers=tuple(all_idents),
        relations=tuple(DirectoryRelation(label=label, name=n) for label, n in relations),
        is_me=is_me,
        content_digest=digest,
        observed_at=NOW,
    )


def test_owner_pick_with_card_id_in_two_sources_is_a_typed_ambiguity() -> None:
    engine = _engine()
    engine.upsert_directory_cards(
        [
            _card("card-dup", "Ada Quorn", (E, "a@quill.example")),
            _card("card-dup", "Ada Quorn", (E, "a2@quill.example"), source="google_contacts"),
        ],
        NOW,
    )
    with pytest.raises(PeopleError, match="2 sources"):
        engine.activate_card_by_owner_pick("card-dup", NOW)
    with pytest.raises(PeopleError, match="0 sources"):
        engine.activate_card_by_owner_pick("card-missing", NOW)
    assert engine.directory_status() == {"cards": 2, "activated": 0}


def test_activating_an_already_activated_card_returns_its_canonical() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "a@quill.example"))], NOW)
    first = engine.activate_card_by_owner_pick("card-a", NOW)
    assert first is not None
    assert engine.activate_card_by_owner_pick("card-a", NOW) == first
    assert engine._activate_card("apple_contacts", "card-missing", "owner_pick", NOW) is None


def test_card_with_no_index_identifiers_cannot_activate() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn")], NOW)
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM directory_identifiers WHERE card_id = 'card-a'")
    assert engine.activate_card_by_owner_pick("card-a", NOW) is None
    engine._reassert_activated_card("apple_contacts", "card-missing", NOW)  # no row: no-op
    assert engine.directory_status() == {"cards": 1, "activated": 0}


def test_changed_activated_card_reasserts_its_new_identifiers() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "a@quill.example"))], NOW)
    pid = engine.activate_card_by_owner_pick("card-a", NOW)
    edited = _card("card-a", "Ada Quorn", (E, "a@quill.example"), (P, "+15550100777"))
    summary = engine.upsert_directory_cards([edited], LATER)
    assert summary.changed == 1
    assert engine.resolve_value("+15550100777", P) is not None
    assert str(engine.resolve_value("+15550100777", P).value) == pid


def test_retract_absent_directory_cards_reports_removed() -> None:
    engine = _engine()
    engine.upsert_directory_cards(
        [_card("card-a", "Ada Quorn"), _card("card-b", "Orla Brevik")], NOW
    )
    assert engine.retract_absent_directory_cards("apple_contacts", {"card-a"}, NOW) == 1
    assert engine.retract_absent_directory_cards("apple_contacts", {"card-a"}, NOW) == 0
    assert engine.directory_status()["cards"] == 1


def test_interaction_activation_is_bounded_per_call() -> None:
    engine = _engine()
    cards = [_card(f"card-{i}", f"Quorn Person{i}", (E, f"p{i}@quill.example")) for i in range(5)]
    engine.upsert_directory_cards(cards, NOW)
    for i in range(5):
        engine.assert_identities([_sig([(E, f"p{i}@quill.example")])])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE directory_cards SET activated_canonical_id = NULL, activation_provenance = NULL"
        )
    activated, remaining = engine.activate_interaction_matching_cards(NOW, limit=2, max_batches=1)
    assert (activated, remaining) == (2, 3)
    activated, remaining = engine.activate_interaction_matching_cards(NOW, limit=2, max_batches=4)
    assert (activated, remaining) == (3, 0)


def test_interaction_activation_stops_loudly_when_a_batch_activates_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "a@quill.example"))], NOW)
    engine.assert_identities([_sig([(E, "a@quill.example")])])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("UPDATE directory_cards SET activated_canonical_id = NULL")
    monkeypatch.setattr(engine, "_activate_card", lambda *a, **k: None)
    assert engine.activate_interaction_matching_cards(NOW) == (0, 1)


def test_missed_identifiers_pull_matching_directory_cards_once() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "pull@quill.example"))], NOW)
    signal = _sig([(E, "pull@quill.example"), (CN, "ignored-card-id")])
    assert engine._activate_directory_matches([signal, signal], NOW) == 1
    assert engine.directory_status()["activated"] == 1
    assert engine._activate_directory_matches([signal], NOW) == 0


def test_relation_web_unique_match_activates_and_duplicates_park() -> None:
    engine = _engine()
    engine.upsert_directory_cards(
        [
            _card(
                "card-me",
                "Ada Quorn",
                (E, "me@quill.example"),
                is_me=True,
                relations=(("spouse", "Orla Brevik"), ("sister", "Isolde Quorn"), ("", "  ")),
            ),
            _card("card-o", "Orla Brevik", (E, "orla@quill.example")),
            _card("card-i1", "Isolde Quorn", (E, "i1@quill.example")),
            _card("card-i2", "Isolde Quorn", (E, "i2@quill.example")),
            _card("card-x", "Unrelated Person", (E, "x@quill.example")),
        ],
        NOW,
    )
    assert engine.activate_relation_web(NOW) == 1
    parked = engine.list_family_candidates()
    assert {c["card_id"] for c in parked} == {"card-i1", "card-i2"}
    # Re-running is sticky: the parked digests are not re-inserted.
    assert engine.activate_relation_web(NOW) == 0
    assert len(engine.list_family_candidates()) == 2


def test_relation_web_without_relations_or_with_corrupt_columns_is_a_no_op() -> None:
    engine = _engine()
    assert engine.activate_relation_web(NOW) == 0
    engine.upsert_directory_cards(
        [_card("card-me", "Ada Quorn", is_me=True, relations=(("spouse", "Orla Brevik"),))], NOW
    )
    conn = engine._conn_or_raise()
    with conn:
        conn.execute('UPDATE directory_cards SET relation_labels = \'["a", "b"]\'')
    assert engine.activate_relation_web(NOW) == 0  # misaligned pair lists are skipped loudly


def test_find_or_activate_person_revives_a_demoted_canonical() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "a@quill.example"))], NOW)
    pid = engine.activate_card_by_owner_pick("card-a", NOW)
    assert pid is not None
    engine.demote_person(pid, NOW)
    hit = engine.find_or_activate_person(E, "a@quill.example", LATER)
    assert hit["matched"] == "canonical" and hit["canonical_id"] == pid
    assert storage.is_live_person(engine._conn_or_raise(), pid)
    assert engine.find_or_activate_person(E, "nobody@quill.example", LATER)["matched"] == "none"


def test_find_or_activate_person_activates_directory_cards() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "dir@quill.example"))], NOW)
    hit = engine.find_or_activate_person(E, "dir@quill.example", NOW)
    assert hit["matched"] == "directory" and hit["activated_card_ids"] == ["card-a"]


# ── identifier tenure ─────────────────────────────────────────────────────────


def test_release_of_an_unheld_value_reports_not_held() -> None:
    engine = _engine()
    out = engine.record_identifier_release(P, "+15550100888", NOW, NOW)
    assert out == {"status": "not_held", "closed": 0}
    out = engine.record_identifier_release(E, "nobody@quill.example", NOW, NOW)
    assert out == {"status": "not_held", "closed": 0}


def test_release_closes_a_non_email_tenure() -> None:
    engine = _engine()
    _person(engine, (P, "+15550100888"))
    out = engine.record_identifier_release(P, "+15550100888", NOW, LATER)
    assert out == {"status": "released", "closed": 1}
    assert engine.resolve_value("+15550100888", P) is None


def test_release_refuses_when_the_row_update_misses(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine()
    _person(engine, (P, "+15550100889"))
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "CREATE TRIGGER block_release BEFORE UPDATE OF valid_until ON identifiers "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
    with pytest.raises(StorageError, match="unexpected number of rows"):
        engine.record_identifier_release(P, "+15550100889", NOW, LATER)


def test_transfer_to_an_unknown_person_is_refused() -> None:
    engine = _engine()
    _person(engine, (E, "held@quill.example"))
    with pytest.raises(ResolutionError, match="unknown person"):
        engine.record_identifier_transfer(
            E, "held@quill.example", "00000000-0000-4000-8000-000000000009", NOW, LATER
        )


# ── demote ────────────────────────────────────────────────────────────────────


def test_owner_cannot_be_demoted_and_unknown_person_is_reported() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quorn")
    engine.set_owner(_cid(owner))
    with pytest.raises(PersonNotFoundError, match="owner cannot be demoted"):
        engine.demote_person(owner, NOW)
    with pytest.raises(PersonNotFoundError, match="already inactive"):
        engine.demote_person("00000000-0000-4000-8000-00000000000a", NOW)


# ── family candidates ─────────────────────────────────────────────────────────


def test_family_candidates_need_an_owner_with_a_name() -> None:
    engine = _engine()
    assert engine.compute_family_candidates(NOW) == 0
    conn = engine._conn_or_raise()
    pid = "00000000-0000-4000-8000-00000000000b"
    with conn:
        storage.create_person(conn, pid, "  ", NOW_S)
    engine.set_owner(_cid(pid))
    assert engine.compute_family_candidates(NOW) == 0


def test_family_candidates_from_relation_label_and_rare_surname() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quillfeather")
    engine.set_owner(_cid(owner))
    engine.upsert_directory_cards(
        [
            _card("card-s", "Orla Brevik", relations=(("spouse", "Ada Quillfeather"),)),
            _card("card-b", "Tamsin Quillfeather"),
            _card("card-n", ""),  # nameless card: never a suggestion
            _card("card-u", "Unrelated Person"),
            _card("card-m", "Mono"),
        ],
        NOW,
    )
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE directory_cards SET relation_labels = 'not json' WHERE card_id = 'card-m'"
        )
    assert engine.compute_family_candidates(NOW) == 2
    by_card = {c["card_id"]: c for c in engine.list_family_candidates()}
    assert by_card["card-s"]["suggested_relation"] == "spouse"
    assert by_card["card-b"]["suggested_relation"] == "family"
    assert engine.compute_family_candidates(NOW) == 0  # sticky per evidence digest


def test_family_candidate_relation_label_missing_falls_back_to_family() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quillfeather")
    engine.set_owner(_cid(owner))
    engine.upsert_directory_cards(
        [_card("card-s", "Orla Brevik", relations=(("spouse", "Ada Quillfeather"),))], NOW
    )
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("UPDATE directory_cards SET relation_labels = '[]'")
    assert engine.compute_family_candidates(NOW) == 1
    [cand] = engine.list_family_candidates()
    assert cand["suggested_relation"] == "family"


def test_resolving_family_candidates() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quillfeather")
    engine.set_owner(_cid(owner))
    engine.upsert_directory_cards(
        [
            _card("card-b", "Tamsin Quillfeather", (E, "t@quill.example")),
            _card("card-c", "Corin Quillfeather", (E, "c@quill.example")),
        ],
        NOW,
    )
    engine.compute_family_candidates(NOW)
    by_card = {c["card_id"]: c["id"] for c in engine.list_family_candidates()}
    assert engine.resolve_family_candidate("missing", accept=True, now=NOW) is None
    accepted = engine.resolve_family_candidate(by_card["card-b"], accept=True, now=NOW)
    assert accepted is not None and accepted["canonical_id"] is not None
    rejected = engine.resolve_family_candidate(by_card["card-c"], accept=False, now=NOW)
    assert rejected is not None and "canonical_id" not in rejected
    again = engine.resolve_family_candidate(by_card["card-c"], accept=True, now=NOW)
    assert again is not None and not again.get("changed")
    assert engine.list_family_candidates() == []


# ── merge review queue ────────────────────────────────────────────────────────


def _pair_candidate(
    engine: PeopleEngine, a: str, b: str, cand_id: str, reasons: Any = None
) -> None:
    conn = engine._conn_or_raise()
    with conn:
        storage.insert_merge_candidate(conn, cand_id, a, b, 0.7, reasons or {"name": 0.7}, NOW_S)


def test_pending_queue_can_exclude_owner_paired_candidates() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quorn")
    other = _person(engine, (E, "other@quill.example"), name="Tamsin Velloway")
    third = _person(engine, (E, "third@quill.example"), name="Orla Brevik")
    _pair_candidate(engine, owner, other, "cand-owner")
    _pair_candidate(engine, other, third, "cand-plain")
    assert {c["id"] for c in engine.list_pending_merge_candidates()} == {"cand-owner", "cand-plain"}
    # No owner yet: nothing to exclude.
    assert len(engine.list_pending_merge_candidates(exclude_owner_paired=True)) == 2
    engine.set_owner(_cid(owner))
    drained = engine.list_pending_merge_candidates(exclude_owner_paired=True)
    assert [c["id"] for c in drained] == ["cand-plain"]


def test_run_merge_adjudication_stamps_the_attempt() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Orla Brevik")
    _pair_candidate(engine, a, b, "cand-1")
    outcome = engine.run_merge_adjudication("cand-1", NOW)
    assert isinstance(outcome, str)
    row = (
        engine._conn_or_raise()
        .execute("SELECT attempted_at FROM merge_candidates WHERE id = 'cand-1'")
        .fetchone()
    )
    assert row[0] == NOW.isoformat()


def test_decision_items_render_reason_parts() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Tamsin Velloway")
    c = _person(engine, (E, "c@quill.example"), name="Orla Brevik")
    d = _person(engine, (E, "d@quill.example"), name="Corin Maddox")
    _pair_candidate(
        engine, a, b, "cand-dict", {"name": 0.912, "shared": True, "n": 2, "src": "x", "big": [1]}
    )
    _pair_candidate(engine, c, d, "cand-str")
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE merge_candidates SET reasons = ? WHERE id = 'cand-str'",
            (json.dumps(json.dumps({"rule": "phone"})),),
        )
        conn.execute("UPDATE persons SET preferred_name = '' WHERE id = ?", (d,))
    items = {i.source_id: i for i in engine.get_pending_decision_items()}
    assert items["cand-dict"].evidence_summary == "name=0.91, shared=True, n=2, src=x"
    assert items["cand-str"].evidence_summary == "rule=phone"
    assert items["cand-str"].subject_description.endswith(f" / {d[:8]}")


def test_decision_items_with_unparseable_or_non_dict_reasons() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Tamsin Velloway")
    c = _person(engine, (E, "c@quill.example"), name="Orla Brevik")
    _pair_candidate(engine, a, b, "cand-bad")
    _pair_candidate(engine, b, c, "cand-list")
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE merge_candidates SET reasons = ? WHERE id = 'cand-bad'",
            (json.dumps("not json"),),
        )
        conn.execute("UPDATE merge_candidates SET reasons = '[1, 2]' WHERE id = 'cand-list'")
    items = {i.source_id: i for i in engine.get_pending_decision_items()}
    assert items["cand-bad"].evidence_summary == "Scored match"
    assert items["cand-list"].evidence_summary == "Scored match"


# ── name candidates ───────────────────────────────────────────────────────────


def test_name_candidate_listing_counts_and_unknown_accept() -> None:
    engine = _engine()
    pid = _person(engine, (E, "nc@quill.example"), name="Ada Quorn")
    conn = engine._conn_or_raise()
    with conn:
        cand = storage.enqueue_name_candidate(conn, pid, ["ev-1"], "fp-1", NOW_S, source="test")
    assert cand is not None
    assert [r["id"] for r in engine.list_name_candidates(person_id=pid)] == [cand]
    assert engine.name_candidate_counts() == {"queued": 1}
    with pytest.raises(PersonNotFoundError, match="Name candidate not found"):
        engine.accept_name_candidate("missing", "Ada Quorn")


# ── corrections ───────────────────────────────────────────────────────────────


def test_remove_identifier_refusals() -> None:
    engine = _engine()
    with pytest.raises(PersonNotFoundError, match="not found or inactive"):
        engine.remove_identifier("00000000-0000-4000-8000-00000000000c", "1", "r", "owner")
    pid = _person(engine, (E, "rm@quill.example"))
    with pytest.raises(PersonNotFoundError, match="Identifier 999999"):
        engine.remove_identifier(pid, "999999", "r", "owner")
    assert len(engine.list_identifier_rows(pid)) == 1


def test_note_person_records_and_refuses_unknown() -> None:
    engine = _engine()
    pid = _person(engine, (E, "note@quill.example"))
    cid = engine.note_person(pid, "met at the reading group", "owner")
    assert engine.count_corrections(entity_canonical_id=pid, correction_type="note") == 1
    assert engine.read_corrections(correction_type="note")[0]["correction_id"] == cid
    with pytest.raises(PersonNotFoundError):
        engine.note_person("00000000-0000-4000-8000-00000000000d", "x", "owner")


def test_correction_idempotency_round_trip() -> None:
    engine = _engine()
    assert engine.get_correction_idempotency("key-1") is None
    engine.put_correction_idempotency("key-1", "/v1/correct/merge", '{"ok": true}')
    engine.put_correction_idempotency("key-1", "/v1/correct/merge", '{"ok": false}')
    assert engine.get_correction_idempotency("key-1") == '{"ok": true}'


def test_merge_persons_refusals() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Orla Brevik")
    ghost = "00000000-0000-4000-8000-00000000000e"
    with pytest.raises(MergeError, match="themselves"):
        engine.merge_persons(a, a, "r", "owner")
    with pytest.raises(PersonNotFoundError, match="Person A"):
        engine.merge_persons(ghost, b, "r", "owner")
    with pytest.raises(PersonNotFoundError, match="Person B"):
        engine.merge_persons(a, ghost, "r", "owner")
    engine.forget_person(_cid(b), reason=None, scope=ForgetScope.whole_person, now=NOW)
    with pytest.raises(PersonNotFoundError, match="Both people must be active"):
        engine.merge_persons(a, b, "r", "owner")


def test_merge_persons_owner_must_survive_and_veto_blocks() -> None:
    engine = _engine()
    owner = _person(engine, (E, "owner@quill.example"), name="Ada Quorn")
    other = _person(engine, (E, "other@quill.example"), name="Orla Brevik")
    third = _person(engine, (E, "third@quill.example"), name="Isolde Quorn")
    engine.set_owner(_cid(owner))
    with pytest.raises(MergeError, match="owner must be the surviving"):
        engine.merge_persons(other, owner, "r", "owner")
    engine.assert_fact("not_same", other, other_person_id=third)
    with pytest.raises(MergeError, match="veto"):
        engine.merge_persons(other, third, "r", "owner")
    assert {owner, other, third} <= {
        str(p["id"]) for p in storage.get_all_persons(engine._conn_or_raise())
    }


def test_split_refusals() -> None:
    engine = _engine()
    with pytest.raises(PersonNotFoundError):
        engine.merge_persons_split_person("00000000-0000-4000-8000-00000000000f", ["1"], "r", "o")
    owner = _person(engine, (E, "owner@quill.example"), (P, "+15550100111"), name="Ada Quorn")
    engine.set_owner(_cid(owner))
    rows = [r["id"] for r in engine.list_identifier_rows(owner)]
    with pytest.raises(InvalidSplitError, match="owner cannot be split"):
        engine.merge_persons_split_person(owner, rows[:1], "r", "owner")
    pid = _person(engine, (E, "two@quill.example"), (P, "+15550100112"), name="Orla Brevik")
    rows = [r["id"] for r in engine.list_identifier_rows(pid)]
    with pytest.raises(InvalidSplitError, match="keep at least one"):
        engine.merge_persons_split_person(pid, rows, "r", "owner", strict=True)
    with pytest.raises(InvalidSplitError, match="keep at least one"):
        engine.merge_persons_split_person(pid, [], "r", "owner", strict=True)
    _new, moved = engine.merge_persons_split_person(pid, ["999999"], "r", "owner")
    assert moved == 0
    engine.forget_person(_cid(pid), reason=None, scope=ForgetScope.whole_person, now=NOW)
    with pytest.raises(PersonNotFoundError, match="Only an active person"):
        engine.merge_persons_split_person(pid, rows[:1], "r", "owner")


def test_split_seed_name_without_rows() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    assert engine_module._split_seed_name(conn, "any", []) is None
    assert engine_module._split_seed_name(conn, "any", ["999999"]) is None


# ── owner context ─────────────────────────────────────────────────────────────


def test_owner_work_domains_skip_consumer_and_non_email_values() -> None:
    engine = _engine()
    owner = _person(
        engine,
        (E, "ada@quorbex.example"),
        (CE, "ada@gmail.com"),
        (P, "+15550100113"),
        name="Ada Quorn",
    )
    _raw_identifier_row(engine, owner, "email", "no-at-sign")
    assert engine.get_owner_work_domains(_cid(owner)) == frozenset({"quorbex.example"})


def test_owner_surnames() -> None:
    engine = _engine()
    pid = _person(engine, (E, "s@quill.example"), name="Ada Quill-Feather")
    assert engine.get_owner_surnames(_cid(pid)) == frozenset({"quill-feather", "quill", "feather"})
    assert engine.get_owner_surnames(_cid("00000000-0000-4000-8000-000000000010")) == frozenset()
    with engine._conn_or_raise() as conn:
        conn.execute("UPDATE persons SET preferred_name = '  ' WHERE id = ?", (pid,))
    assert engine.get_owner_surnames(_cid(pid)) == frozenset()


def test_list_phone_numbers_returns_active_phones() -> None:
    engine = _engine()
    _person(engine, (P, "+15550100114"))
    assert engine.list_phone_numbers(limit=10) == ["+15550100114"]


# ── search helpers ────────────────────────────────────────────────────────────


def test_fts_query_failure_falls_back_to_like() -> None:
    engine = _engine()
    pid = _person(engine, (E, "fall@quill.example"), name="Ada Quorn")
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DROP TABLE persons_fts")  # a corrupt/missing index fails the MATCH
    assert [str(p.canonical_id) for p in engine.search("quorn")] == [pid]


def test_name_variant_extension_edge_cases() -> None:
    engine = _engine()
    pid = _person(engine, (E, "v@quill.example"), name="Ada Quorn")
    conn = engine._conn_or_raise()
    [summary] = engine._summaries_for_ids(conn, [pid])
    assert engine._extend_with_name_variant_matches(conn, "  ", 5, [summary]) == [summary]
    assert engine._extend_with_name_variant_matches(conn, "ada", 1, [summary]) == [summary]
    assert engine._extend_with_name_variant_matches(conn, "ada", 5, [summary]) == [summary]


def test_summaries_drop_merged_away_people() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Ada Quorne")
    engine.merge_persons(a, b, "same person", "owner")
    conn = engine._conn_or_raise()
    assert [str(s.canonical_id) for s in engine._summaries_for_ids(conn, [a, b])] == [a]


def test_malformed_identifier_rows_are_skipped_on_load() -> None:
    engine = _engine()
    pid = _person(engine, (E, "load@quill.example"))
    _raw_identifier_row(engine, pid, "fax", "5550100")
    loaded = engine._load_identifiers(engine._conn_or_raise(), pid)
    assert [i.identifier_type for i in loaded] == [E]


# ── projection beat + candidate generation ────────────────────────────────────


def test_forward_project_beat_with_nothing_unprojected_is_a_no_op() -> None:
    engine = _engine()
    _person(engine, (E, "fwd@quill.example"), name="Ada Quorn")
    summary = engine.project_identities()
    assert summary["identity_candidates_processed"] == 0
    assert summary["person_count"] == 1


def test_candidate_generation_retires_questions_about_inactive_people() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Tamsin Velloway")
    conn = engine._conn_or_raise()
    with conn:
        storage.insert_merge_candidate(conn, "cand-dead", a, b, 0.7, {"name": 0.7}, NOW_S)
        conn.execute("UPDATE persons SET is_active = 0 WHERE id = ?", (b,))
    engine.generate_merge_candidates()
    status = conn.execute("SELECT status FROM merge_candidates WHERE id = 'cand-dead'").fetchone()
    assert status[0] == "superseded"


def test_candidate_generation_failure_is_raised_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _engine()

    def _broken(_conn: sqlite3.Connection, _now: str, **_kwargs: object) -> dict[str, int]:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(
        engine_module.resolution, "generate_name_collision_merge_candidates", _broken
    )
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        engine.generate_merge_candidates()


def test_find_person_unknown_address_returns_none() -> None:
    engine = _engine()
    _person(engine, (E, "known@quill.example"))
    assert engine.find_person("unknown@quill.example") is None


def test_merge_history_filters_by_contact_id() -> None:
    engine = _engine()
    a = _person(engine, (E, "a@quill.example"), (CN, "card-hist"), name="Ada Quorn")
    b = _person(engine, (E, "b@quill.example"), name="Tamsin Velloway")
    c = _person(engine, (E, "c@quill.example"), name="Orla Brevik")
    d = _person(engine, (E, "d@quill.example"), (CN, "card-other"), name="Corin Maddox")
    engine.merge_persons(a, b, "same person", "owner")
    engine.merge_persons(d, c, "same person", "owner")
    history = engine.get_merge_history("card-hist")
    assert [row["merged_from_canonical_id"] for row in history] == [b]


# ── directory activation leftovers ────────────────────────────────────────────


def test_stale_activation_stamp_is_repaired_and_card_reactivates() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "a@quill.example"))], NOW)
    pid = engine.activate_card_by_owner_pick("card-a", NOW)
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE directory_cards SET activated_canonical_id = ? WHERE card_id = 'card-a'",
            ("00000000-0000-4000-8000-000000000011",),
        )
    activated, remaining = engine.activate_interaction_matching_cards(NOW)
    assert (activated, remaining) == (1, 0)
    assert (
        storage.directory_card_row(conn, "apple_contacts", "card-a")["activated_canonical_id"]
        == pid
    )


def test_relation_web_concurrent_duplicate_park_is_tolerated() -> None:
    engine = _engine()
    engine.upsert_directory_cards(
        [
            _card("card-me", "Ada Quorn", is_me=True, relations=(("sister", "Isolde Quorn"),)),
            _card("card-i1", "Isolde Quorn"),
            _card("card-i2", "Isolde Quorn"),
        ],
        NOW,
    )
    conn = engine._conn_or_raise()
    with conn:
        # Another writer parks the same digest between our existence check and our insert.
        conn.execute(
            "CREATE TRIGGER racing_park BEFORE INSERT ON family_candidate_suggestions "
            "BEGIN SELECT RAISE(ABORT, 'UNIQUE constraint failed: evidence_digest'); END"
        )
    assert engine.activate_relation_web(NOW) == 0
    assert engine.directory_status()["activated"] == 0


def test_reasserting_an_activated_card_without_identifiers_is_a_no_op() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-a", "Ada Quorn", (E, "a@quill.example"))], NOW)
    pid = engine.activate_card_by_owner_pick("card-a", NOW)
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM directory_identifiers WHERE card_id = 'card-a'")
    engine._reassert_activated_card("apple_contacts", "card-a", NOW)
    assert storage.is_live_person(conn, pid)


def test_nameless_card_activates_without_name_review() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("card-n", "", (E, "nameless@quill.example"))], NOW)
    pid = engine.activate_card_by_owner_pick("card-n", NOW)
    assert pid is not None
    assert engine.directory_status() == {"cards": 1, "activated": 1}
