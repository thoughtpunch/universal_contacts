"""Directory-as-data + pull activation (first-run-critical-path D1/D2).

The address book never becomes People: cards land in the raw index; canonicals mint only via
activation (interaction match, relation-web seed, owner pick, find_or_activate). Deletion
truth rides the complete seen-set.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.directory import (
    DirectoryCard,
    DirectoryIdentifier,
    DirectoryRelation,
)
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 9, 5, 12, 0, 0, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _card(
    card_id: str,
    name: str,
    emails: tuple[str, ...] = (),
    phones: tuple[str, ...] = (),
    *,
    is_me: bool = False,
    relations: tuple[tuple[str, str], ...] = (),
) -> DirectoryCard:
    idents = [DirectoryIdentifier(identifier_type=IdentifierType.apple_contact_id, value=card_id)]
    idents += [DirectoryIdentifier(identifier_type=IdentifierType.email, value=e) for e in emails]
    idents += [
        DirectoryIdentifier(identifier_type=IdentifierType.phone_e164, value=p) for p in phones
    ]
    digest = hashlib.sha256(f"{card_id}|{name}|{emails}|{phones}".encode()).hexdigest()
    return DirectoryCard(
        card_id=card_id,
        source="apple_contacts",
        display_name=name,
        identifiers=tuple(idents),
        relations=tuple(DirectoryRelation(label=label, name=name) for label, name in relations),
        is_me=is_me,
        content_digest=digest,
        observed_at=NOW,
    )


def _person_count(engine: PeopleEngine) -> int:
    conn = engine._conn_or_raise()
    return int(conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0])


def test_dormant_cards_never_become_people() -> None:
    engine = _engine()
    cards = [_card(f"card-{i}", f"Dormant Person{i}", (f"d{i}@example.com",)) for i in range(50)]
    summary = engine.upsert_directory_cards(cards, NOW)
    assert summary.cards == 50 and summary.changed == 50
    assert summary.activated_by_interaction == 0
    assert _person_count(engine) == 0  # data, not People
    assert engine.directory_status() == {"cards": 50, "activated": 0}


def test_interaction_matching_card_activates_and_heals() -> None:
    engine = _engine()
    # A calendar attendee arrived FIRST (temp person from an interaction).
    sig = make_identity_signal(
        [make_identifier("alice@example.com", observed_at=NOW)],
        co_occurrence_context="calendar attendee",
        display_name=IdentityName(value="alice@example.com", source="calendar", confidence=0.3),
        observed_at=NOW,
    )
    [temp_id] = engine.assert_identities([sig])
    # Her card lands in the index → the activation join links it to the SAME canonical.
    summary = engine.upsert_directory_cards(
        [_card("c-alice", "Alice Example", ("alice@example.com",), ("+15550001234",))], NOW
    )
    assert summary.activated_by_interaction == 1
    result = engine.find_or_activate_person(IdentifierType.email, "alice@example.com", NOW)
    assert result["matched"] == "canonical"
    assert result["canonical_id"] == str(temp_id)
    # The phone from her card now resolves to the same person (identity linking happened).
    by_phone = engine.find_or_activate_person(IdentifierType.phone_e164, "+15550001234", NOW)
    assert by_phone["canonical_id"] == str(temp_id)


def test_find_or_activate_pulls_a_dormant_card_on_first_appearance() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("c-bob", "Bob Example", ("bob@example.org",))], NOW)
    assert _person_count(engine) == 0
    result = engine.find_or_activate_person(IdentifierType.email, "bob@example.org", NOW)
    assert result["matched"] == "directory"
    assert result["canonical_id"] is not None
    assert engine.directory_status()["activated"] == 1
    # Idempotent: the second call resolves via canonical, no re-activation.
    again = engine.find_or_activate_person(IdentifierType.email, "bob@example.org", NOW)
    assert again["matched"] == "canonical"
    assert again["canonical_id"] == result["canonical_id"]


def test_unknown_identifier_returns_none_match() -> None:
    engine = _engine()
    result = engine.find_or_activate_person(IdentifierType.email, "ghost@example.net", NOW)
    assert result == {"canonical_id": None, "matched": "none", "activated_card_ids": []}
    assert _person_count(engine) == 0


def test_relation_web_seed_activates_named_family_only() -> None:
    engine = _engine()
    me = _card(
        "c-me",
        "Alex Morgan",
        ("alex@north.example",),
        is_me=True,
        relations=(("spouse", "Sally Morgan"), ("child", "Rhys Morgan")),
    )
    cards = [
        me,
        _card("c-sally", "Sally Morgan", ("sally@home.example",)),
        _card("c-rhys", "Rhys Morgan"),  # no digital trail — card id only
        _card("c-dorm", "Dormant Uncle", ("uncle@example.com",)),
    ]
    engine.upsert_directory_cards(cards, NOW)
    seeded = engine.activate_relation_web(NOW)
    assert seeded == 2  # Sally + Rhys, never the dormant uncle
    status = engine.directory_status()
    assert status["activated"] == 2
    assert _person_count(engine) == 2


def test_owner_pick_activates_with_owner_provenance() -> None:
    engine = _engine()
    engine.upsert_directory_cards([_card("c-carl", "Carl Example", ("carl@example.com",))], NOW)
    hits = engine.search_directory("Carl")
    assert hits and hits[0]["card_id"] == "c-carl"
    canonical = engine.activate_card_by_owner_pick("c-carl", NOW)
    assert canonical is not None
    conn = engine._conn_or_raise()
    prov = conn.execute(
        "SELECT activation_provenance FROM directory_cards WHERE card_id = ?", ("c-carl",)
    ).fetchone()[0]
    assert prov == "owner_pick"
    # An activated card leaves the directory-search window (it is in your life now).
    assert engine.search_directory("Carl") == []


def test_deletion_truth_removes_index_rows() -> None:
    engine = _engine()
    engine.upsert_directory_cards(
        [_card("c-a", "A Example", ("a@example.com",)), _card("c-b", "B Example")], NOW
    )
    removed = engine.retract_absent_directory_cards("apple_contacts", {"c-a"}, NOW)
    assert removed == 1
    assert engine.directory_status()["cards"] == 1
    # The removed card's identifiers no longer resolve from the directory.
    result = engine.find_or_activate_person(IdentifierType.email, "b@example.com", NOW)
    assert result["matched"] == "none"


def test_unchanged_resync_is_digest_gated() -> None:
    engine = _engine()
    cards = [_card(f"c{i}", f"Person {i}", (f"p{i}@example.com",)) for i in range(20)]
    first = engine.upsert_directory_cards(cards, NOW)
    assert first.changed == 20
    second = engine.upsert_directory_cards(cards, NOW)
    assert second.changed == 0  # digest-gated: unchanged cards only bump last_seen


def test_any_source_assert_pulls_matching_card_immediately() -> None:
    """The D2 hook at the ONE identity intake: a new identifier from ANY source (calendar,
    mail, chat) pulls its directory card at assert time — full identity links immediately,
    no per-source wiring and no wait for the next contacts sync."""
    engine = _engine()
    engine.upsert_directory_cards(
        [_card("c-dana", "Dana Example", ("dana@example.com",), ("+15550002222",))], NOW
    )
    assert _person_count(engine) == 0

    # A calendar-shaped identity assert for dana@ (the first time she appears in any event).
    sig = make_identity_signal(
        [make_identifier("dana@example.com", observed_at=NOW)],
        co_occurrence_context="calendar attendee",
        display_name=IdentityName(value="dana@example.com", source="calendar", confidence=0.3),
        observed_at=NOW,
    )
    [canonical] = engine.assert_identities([sig])

    # Card activated in the same beat; the phone from her card resolves to the same person.
    assert engine.directory_status()["activated"] == 1
    by_phone = engine.find_or_activate_person(IdentifierType.phone_e164, "+15550002222", NOW)
    assert by_phone["canonical_id"] == str(canonical)


def test_demote_returns_person_to_directory_and_reactivation_revives() -> None:
    """D12: demote ≠ forget — surfaces lose the person, the card + raw truth remain, and a
    later interaction re-activates them cleanly."""
    engine = _engine()
    engine.upsert_directory_cards([_card("c-eve", "Eve Example", ("eve@example.com",))], NOW)
    result = engine.find_or_activate_person(IdentifierType.email, "eve@example.com", NOW)
    cid = result["canonical_id"]
    assert cid is not None

    summary = engine.demote_person(cid, NOW)
    assert summary["demoted"] is True and summary["cards_cleared"] == 1
    conn = engine._conn_or_raise()
    assert conn.execute("SELECT is_active FROM persons WHERE id = ?", (cid,)).fetchone()[0] == 0
    # Back in the searchable directory (not in your life).
    assert engine.search_directory("Eve")

    # A new appearance revives the SAME canonical — history coheres, no duplicate person.
    again = engine.find_or_activate_person(IdentifierType.email, "eve@example.com", NOW)
    assert again["canonical_id"] == cid
    assert conn.execute("SELECT is_active FROM persons WHERE id = ?", (cid,)).fetchone()[0] == 1
    assert engine.search_directory("Eve") == []


def test_family_candidates_suggest_never_assert(monkeypatch) -> None:
    """D10: relation-label + rare-surname cards become owner-confirmable suggestions —
    nothing activates or asserts until confirm; rejection sticks against the same evidence."""
    engine = _engine()
    me = _card("c-me", "Alex Morgan", ("alex@north.example",), is_me=True)
    cards = [
        me,
        # Her card names the OWNER as spouse (the wife's own card, not the Me card).
        _card(
            "c-wife",
            "Sally Quillfeather",
            ("sally@home.example",),
            relations=(("spouse", "Alex Morgan"),),
        ),
        _card("c-kin", "Rufus Morgan"),  # rare shared surname, no relation label
        _card("c-smith", "Pat Smith", ("pat@example.com",)),  # neither signal
    ]
    engine.upsert_directory_cards(cards, NOW)
    # Owner closure so the owner's display name exists.
    engine._activate_card("apple_contacts", "c-me", "interaction", NOW)

    created = engine.compute_family_candidates(NOW)
    assert created == 2
    pending = engine.list_family_candidates()
    by_card = {p["card_id"]: p for p in pending}
    assert by_card["c-wife"]["suggested_relation"] == "spouse"
    assert by_card["c-wife"]["score"] > by_card["c-kin"]["score"]
    assert "c-smith" not in by_card
    # Nothing activated by suggestion alone.
    assert engine.directory_status()["activated"] == 1  # just the Me card

    # Reject the surname-only one: sticky — recompute never resurfaces it.
    rejected = engine.resolve_family_candidate(by_card["c-kin"]["id"], accept=False, now=NOW)
    assert rejected is not None and rejected["status"] == "rejected"
    assert engine.compute_family_candidates(NOW) == 0
    assert all(p["card_id"] != "c-kin" for p in engine.list_family_candidates())

    # Confirm the spouse: activates with relation provenance.
    confirmed = engine.resolve_family_candidate(by_card["c-wife"]["id"], accept=True, now=NOW)
    assert confirmed is not None and confirmed["status"] == "confirmed"
    assert confirmed.get("canonical_id") is not None
    conn = engine._conn_or_raise()
    prov = conn.execute(
        "SELECT activation_provenance FROM directory_cards WHERE card_id = 'c-wife'"
    ).fetchone()[0]
    assert prov == "relation_seed"


def test_event_count_never_multiplies_identity_lookups() -> None:
    """D2 unique-identifier grain (task 2.2): N signals naming the SAME identifier in one
    assert batch do ONE directory lookup — event volume cannot multiply identity work."""
    from unittest.mock import patch

    from universal_contacts import storage as storage_mod

    engine = _engine()
    engine.upsert_directory_cards([_card("c-freq", "Freq Example", ("freq@example.com",))], NOW)
    signals = [
        make_identity_signal(
            [make_identifier("freq@example.com", observed_at=NOW)],
            co_occurrence_context=f"calendar attendee event-{i}",
            display_name=IdentityName(value="freq@example.com", source="calendar", confidence=0.3),
            observed_at=NOW,
        )
        for i in range(25)
    ]
    with patch.object(
        storage_mod,
        "find_directory_cards_by_identifier",
        wraps=storage_mod.find_directory_cards_by_identifier,
    ) as spy:
        engine.assert_identities(signals)
    lookups = [c for c in spy.call_args_list if c.args[2] == "freq@example.com"]
    assert len(lookups) == 1, f"25 events did {len(lookups)} directory lookups for one identifier"
    assert engine.directory_status()["activated"] == 1


def test_directory_provider_qualified_migration_is_idempotent(tmp_path) -> None:
    """Legacy single-column-PK directory tables rebuild onto (source, card_id) — twice safely."""
    import sqlite3 as _sq

    from universal_contacts import storage as _st

    db = tmp_path / "people.db"
    conn = _sq.connect(str(db))
    conn.executescript(
        """CREATE TABLE directory_cards (
               card_id TEXT PRIMARY KEY NOT NULL, source TEXT NOT NULL,
               display_name TEXT NOT NULL DEFAULT '', relation_labels TEXT NOT NULL DEFAULT '[]',
               relation_names TEXT NOT NULL DEFAULT '[]', is_me INTEGER NOT NULL DEFAULT 0,
               content_digest TEXT NOT NULL, ingested_at TEXT NOT NULL,
               activated_canonical_id TEXT, activation_provenance TEXT,
               first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
               created_at TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT '');
           CREATE TABLE directory_identifiers (
               card_id TEXT NOT NULL, identifier_type TEXT NOT NULL, value TEXT NOT NULL,
               normalized_value TEXT NOT NULL, ingested_at TEXT NOT NULL,
               created_at TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT '',
               PRIMARY KEY (card_id, identifier_type, normalized_value));
           INSERT INTO directory_cards VALUES
               ('c1','apple_contacts','A','[]','[]',0,'d','t',NULL,NULL,'t','t','t','');
           INSERT INTO directory_identifiers VALUES
               ('c1','email','a@example.com','a@example.com','t','t','');"""
    )
    conn.commit()
    for _ in range(2):  # idempotent
        _st.create_tables(conn)
        conn.commit()
    pk = [
        r[1]
        for r in sorted(
            (r for r in conn.execute("PRAGMA table_info(directory_cards)") if r[5]),
            key=lambda r: r[5],
        )
    ]
    assert pk == ["source", "card_id"], pk
    row = conn.execute(
        "SELECT source, card_id FROM directory_identifiers WHERE card_id='c1'"
    ).fetchone()
    assert row == ("apple_contacts", "c1"), row
    conn.close()


def test_interaction_activation_converges_past_the_batch_cap() -> None:
    """Finding 7: more eligible cards than one batch admits still ALL activate (bounded
    batches drain to zero — no card left dormant behind the cap)."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    n = 12
    for i in range(n):
        engine.assert_identities(
            [
                make_identity_signal(
                    [make_identifier(f"bulk{i}@example.com", observed_at=NOW)],
                    co_occurrence_context="calendar attendee",
                    observed_at=NOW,
                )
            ]
        )
    cards = [_card(f"c-bulk{i}", f"Bulk Person{i}", (f"bulk{i}@example.com",)) for i in range(n)]
    from universal_contacts import storage as _st

    conn = engine._conn_or_raise()
    with conn:
        for card in cards:
            idents = [(i.identifier_type.value, i.value, i.value.lower()) for i in card.identifiers]
            _st.upsert_directory_card(conn, card, idents, NOW.isoformat())
    # Corrections finding 3: one call is bounded (max_batches x limit) and reports the honest
    # remaining; successive calls converge — never one unbounded synchronous drain.
    activated, remaining = engine.activate_interaction_matching_cards(NOW, limit=5, max_batches=1)
    assert activated == 5, f"one bounded call must stop at the bound (activated {activated})"
    assert remaining == n - 5, f"remaining must be reported honestly (got {remaining})"
    total = activated
    for _ in range(10):
        if remaining == 0:
            break
        batch, remaining = engine.activate_interaction_matching_cards(NOW, limit=5, max_batches=1)
        total += batch
    assert total == n, f"only {total}/{n} activated — cards starved behind the cap"
    assert remaining == 0
    left = conn.execute(
        "SELECT COUNT(*) FROM directory_cards WHERE activated_canonical_id IS NULL"
    ).fetchone()[0]
    assert left == 0


def test_legacy_migration_keeps_the_lookup_index_in_the_same_boot(tmp_path) -> None:
    """Corrections finding 4: renaming the legacy tables kept the index NAME registered, so
    IF NOT EXISTS skipped creation and the legacy drop took the index with it — the first
    post-upgrade refresh ran identifier matching unindexed until a second boot recreated it."""
    import sqlite3
    from pathlib import Path

    from universal_contacts import storage as _st

    db = Path(tmp_path) / "people.db"
    conn = sqlite3.connect(str(db))
    # The legacy (pre provider-qualified) shape, index name included.
    conn.executescript(
        """
        CREATE TABLE directory_cards (
            card_id TEXT PRIMARY KEY NOT NULL,
            source TEXT NOT NULL DEFAULT 'apple_contacts',
            display_name TEXT NOT NULL DEFAULT '',
            relation_labels TEXT NOT NULL DEFAULT '[]',
            relation_names TEXT NOT NULL DEFAULT '[]',
            is_me INTEGER NOT NULL DEFAULT 0,
            content_digest TEXT NOT NULL DEFAULT '',
            ingested_at TEXT NOT NULL DEFAULT '',
            activated_canonical_id TEXT,
            activation_provenance TEXT,
            first_seen_at TEXT NOT NULL DEFAULT '',
            last_seen_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE directory_identifiers (
            card_id TEXT NOT NULL,
            identifier_type TEXT NOT NULL,
            value TEXT NOT NULL,
            normalized_value TEXT NOT NULL,
            ingested_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (card_id, identifier_type, normalized_value)
        );
        CREATE INDEX idx_directory_identifiers_lookup
            ON directory_identifiers(identifier_type, normalized_value);
        """
    )
    conn.execute(
        "INSERT INTO directory_cards (card_id, source, content_digest, ingested_at, "
        "first_seen_at, last_seen_at, created_at, updated_at) VALUES "
        "('c-legacy', 'apple_contacts', 'digest-1', 't', 't', 't', 't', 't')"
    )
    conn.execute(
        "INSERT INTO directory_identifiers (card_id, identifier_type, value, normalized_value)"
        " VALUES ('c-legacy', 'email', 'l@example.com', 'l@example.com')"
    )
    conn.commit()

    _st.create_tables(conn)
    conn.commit()

    owner_tables = {
        str(r[0]): str(r[1])
        for r in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_directory_identifiers_lookup'"
        )
    }
    assert owner_tables == {"idx_directory_identifiers_lookup": "directory_identifiers"}, (
        f"lookup index missing or on the wrong table after migration: {owner_tables}"
    )
    # The migrated row survived onto the composite-key tables.
    assert conn.execute("SELECT COUNT(*) FROM directory_identifiers").fetchone()[0] == 1
    conn.close()
