"""OwnerGroundTruthBootstrap edge paths and NullOwnerSignalReader (synthetic data only)."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.bootstrap.bootstrap import OwnerGroundTruthBootstrap
from universal_contacts.bootstrap.contacts_me_proactive import ContactRelation, MeCardData
from universal_contacts.bootstrap.family_sharing import FamilySharingParticipant
from universal_contacts.bootstrap.signals import (
    HeldOwnerSignal,
    NullOwnerSignalReader,
    OwnerSignal,
    OwnerSignalReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 5, 11, 9, 0, tzinfo=UTC)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    storage.create_tables(conn)
    return conn


class _Family:
    def __init__(self, participants=None, exc: Exception | None = None) -> None:
        self._participants = participants or []
        self._exc = exc

    def read(self) -> list[FamilySharingParticipant]:
        if self._exc:
            raise self._exc
        return list(self._participants)


class _Me:
    def __init__(self, data: MeCardData | None = None) -> None:
        self._data = data or MeCardData()

    def read(self) -> MeCardData:
        return self._data


class _Signals(NullOwnerSignalReader):
    def __init__(self, *, name_only: bool = False, explode: bool = False, held=None) -> None:
        self._name_only = name_only
        self._explode = explode
        self._held = list(held or [])

    def read_id_fullname(self) -> OwnerSignal | None:
        if self._explode:
            raise OSError("reader broke its never-raise contract")
        if self._name_only:
            return OwnerSignal(name="Quillon Drae", emails=[], confidence=0.75, source="id")
        return None

    def drain_held(self) -> list[HeldOwnerSignal]:
        held, self._held = self._held, []
        return held


def _bootstrap(signals, family=None, me=None) -> OwnerGroundTruthBootstrap:
    return OwnerGroundTruthBootstrap(
        signal_reader=signals,
        family_reader=family or _Family(),
        me_reader=me or _Me(),
        now=NOW,
    )


def test_null_owner_signal_reader_is_an_explicit_absence() -> None:
    reader = NullOwnerSignalReader()
    assert isinstance(reader, OwnerSignalReader)
    assert reader.read_accounts_db() is None
    assert reader.read_dscl_realname() is None
    assert reader.read_contacts_me(["alice@example.com"]) is None
    assert reader.drain_held() == []
    result = _bootstrap(reader).run(_conn())
    assert result.sources_used == [] and result.owner_candidate_count == 0


def test_name_only_signals_produce_no_candidates(caplog) -> None:
    result = _bootstrap(_Signals(name_only=True)).run(_conn())
    assert result.sources_used == ["id"]
    assert result.owner_candidate_count == 0
    assert any(r.message == "owner_bootstrap_no_email" for r in caplog.records)


def test_signal_reader_failure_is_contained_and_family_still_runs(caplog) -> None:
    family = _Family([FamilySharingParticipant("Orla Vexmoor", "organizer", None, "parent", 0.8)])
    boot = _bootstrap(_Signals(explode=True), family=family)
    result = boot.run(_conn())
    assert result.owner_candidate_count == 0
    assert result.family_stub_count == 1
    assert any(r.message == "owner_bootstrap_candidate_detection_failed" for r in caplog.records)


def test_family_reader_failure_is_contained(caplog) -> None:
    caplog.set_level(logging.WARNING)
    result = _bootstrap(NullOwnerSignalReader(), family=_Family(exc=OSError("boom"))).run(_conn())
    assert result.family_stub_count == 0
    assert any(r.message == "owner_bootstrap_family_stub_failed" for r in caplog.records)


def test_held_signals_are_drained_once_per_run() -> None:
    held = HeldOwnerSignal(source="accounts_db", reason="full_disk_access_denied", remediation="x")
    boot = _bootstrap(_Signals(held=[held]))
    boot.run(_conn())
    assert boot.get_held_signals() == [held]
    boot.run(_conn())
    assert boot.get_held_signals() == []


def test_me_card_relations_override_family_sharing_and_skip_unknown() -> None:
    family = _Family(
        [
            FamilySharingParticipant("Orla Vexmoor", "organizer", None, "spouse_or_partner", 0.8),
            FamilySharingParticipant("Ilsa Vexmoor", "member", 7, "child", 0.9),
        ]
    )
    me = _Me(
        MeCardData(
            contact_relations=[
                ContactRelation("Wife", "orla vexmoor", "spouse_or_partner"),
                ContactRelation("Godparent", "Brannoc Teague", "unknown"),
                ContactRelation("Brother", "Corwen Vexmoor", "sibling"),
            ]
        )
    )
    boot = _bootstrap(NullOwnerSignalReader(), family=family, me=me)
    result = boot.run(_conn())
    stubs = {(s.name, s.source, s.inferred_relation, s.confidence) for s in boot.get_family_stubs()}
    assert stubs == {
        ("Ilsa Vexmoor", "family_sharing", "child", 0.9),
        ("orla vexmoor", "contacts_me_card", "spouse_or_partner", 0.95),
        ("Corwen Vexmoor", "contacts_me_card", "sibling", 0.95),
    }
    assert result.family_stub_count == 3
