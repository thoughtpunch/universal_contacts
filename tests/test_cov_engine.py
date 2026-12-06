"""Behavioural coverage for ``PeopleEngine`` paths the scenario suites do not reach.

Every test runs the real engine over an in-memory (or tmp_path) SQLite store with synthetic
records — invented rare names, ``*.example`` domains, ``+1555-01xx`` numbers — and asserts the
observable outcome: return values, persisted rows, typed errors.
"""

from __future__ import annotations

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
    PeopleError,
    PersonNotFoundError,
)
from universal_contacts.schemas.errors import (
    OwnerNotConfirmedError,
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
