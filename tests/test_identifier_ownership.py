"""Time-sliced identifier ownership (OWN-004's machinery) — schema, resolution, transfers.

Covers the four delta requirements: interval schema with DB-layer non-overlap; as-of
resolution (observation's own moment, explicit present, no-holder outside every interval);
succession-vs-dispute is structural; recording/correcting a boundary never rewrites settled
attribution. Plus the migration proofs (idempotent; NO attribution changes) and the
call-site inventory pin (a new resolution call site cannot default its instant).
"""

from __future__ import annotations

import ast
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identifier_ownership import (
    OWNERSHIP_EPOCH,
    OwnershipInterval,
    intervals_overlap,
    iso_instant,
)
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

NOW = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
JUNE = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)  # meetings before the transfer
JULY = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)  # the recorded boundary
AUGUST = datetime(2026, 8, 1, 0, 0, tzinfo=UTC)  # meetings after the transfer
ADDR = "alex@oldco.example"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _person(engine: PeopleEngine, email: str, name: str, observed: datetime) -> str:
    signal = make_identity_signal(
        [make_identifier(email, identifier_type=IdentifierType.email, observed_at=observed)],
        display_name=IdentityName(value=name, source="test", confidence=1.0),
        source="test",
    )
    [cid] = engine.assert_identities([signal])
    return str(cid.value)


def _resolve_at(engine: PeopleEngine, email: str, at: datetime) -> str | None:
    got = engine.resolve(
        make_identifier(email, identifier_type=IdentifierType.email, observed_at=at)
    )
    return str(got.value) if got is not None else None


# ── vocabulary ───────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_half_open_interval_arithmetic() -> None:
    a = OwnershipInterval(
        canonical_id="p1",
        valid_from="2026-06-01T00:00:00+00:00",
        valid_until="2026-07-01T00:00:00+00:00",
    )
    b = OwnershipInterval(canonical_id="p2", valid_from="2026-07-01T00:00:00+00:00")
    # A clean handover at one instant is a succession, not an overlap.
    assert not a.overlaps(b) and not b.overlaps(a)
    # The boundary instant belongs to exactly one holder: the successor.
    assert not a.contains("2026-07-01T00:00:00+00:00")
    assert b.contains("2026-07-01T00:00:00+00:00")
    # Any shared instant is an overlap (the dispute case), in both directions.
    c = OwnershipInterval(canonical_id="p3", valid_from="2026-06-15T00:00:00+00:00")
    assert a.overlaps(c) and c.overlaps(a)
    assert intervals_overlap(OWNERSHIP_EPOCH, None, OWNERSHIP_EPOCH, None)


@pytest.mark.unit
def test_empty_interval_refused() -> None:
    from universal_contacts.schemas.errors import ResolutionError

    with pytest.raises(ResolutionError):
        OwnershipInterval(
            canonical_id="p1",
            valid_from="2026-07-01T00:00:00+00:00",
            valid_until="2026-07-01T00:00:00+00:00",
        )


# ── schema + migration ───────────────────────────────────────────────────────


def _legacy_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE persons (id TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
          preferred_name TEXT NOT NULL, is_owner INTEGER NOT NULL DEFAULT 0,
          owner_source TEXT, owner_confirmed_at TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE identifiers (
          seq INTEGER PRIMARY KEY AUTOINCREMENT,
          canonical_id TEXT NOT NULL REFERENCES persons(id) CHECK (canonical_id <> ''),
          identifier_type TEXT NOT NULL CHECK (identifier_type <> ''),
          value TEXT NOT NULL CHECK (value <> ''),
          normalized_value TEXT NOT NULL CHECK (normalized_value <> ''),
          source TEXT NOT NULL CHECK (source <> ''),
          observed_at TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
          ingested_at TEXT NOT NULL DEFAULT '',
          UNIQUE(identifier_type, normalized_value));
        INSERT INTO persons VALUES ('alex', 'Alex', 0, NULL, NULL, 't', 't');
        INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,
          source, observed_at) VALUES ('alex', 'email', 'alex@oldco.example',
          'alex@oldco.example', 'test', '2026-06-15T00:00:00+00:00');
        """
    )
    return conn


@pytest.mark.unit
def test_migration_is_idempotent_and_preserves_rows() -> None:
    conn = _legacy_db()
    storage._migrate_identifier_ownership_intervals(conn)
    first = conn.execute(
        "SELECT seq, canonical_id, valid_from, valid_until FROM identifiers"
    ).fetchall()
    storage._migrate_identifier_ownership_intervals(conn)  # second run: no-op
    second = conn.execute(
        "SELECT seq, canonical_id, valid_from, valid_until FROM identifiers"
    ).fetchall()
    assert first == second == [(1, "alex", OWNERSHIP_EPOCH, None)]


@pytest.mark.unit
def test_migration_changes_no_attribution() -> None:
    """Resolve every value before and after migration — identical answers (task 1.4)."""
    conn = _legacy_db()
    pre = conn.execute(
        "SELECT normalized_value, canonical_id FROM identifiers ORDER BY normalized_value"
    ).fetchall()
    storage._migrate_identifier_ownership_intervals(conn)
    for value, expected in pre:
        # An epoch-open interval answers identically for ANY instant, old or new.
        for at in ("1999-01-01T00:00:00+00:00", "2026-06-01T00:00:00+00:00", iso_instant(NOW)):
            assert storage.lookup_identifier(conn, "email", value, as_of=at) == expected


@pytest.mark.unit
def test_overlap_refused_by_schema_both_directions() -> None:
    """The write is refused by the schema, not only by the writer — both directions (3.3)."""
    conn = _legacy_db()
    storage._migrate_identifier_ownership_intervals(conn)
    conn.execute("INSERT INTO persons VALUES ('jordan', 'Jordan', 0, NULL, NULL, 't', 't')")
    # An open proposed interval overlapping the open row: refused.
    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,"
            " source, observed_at, valid_from) VALUES ('jordan', 'email',"
            " 'alex@oldco.example', 'alex@oldco.example', 't', 'x', '2026-07-01T00:00:00+00:00')"
        )
    # Close the holder, open a successor — then a CLOSED interval overlapping history: refused.
    conn.execute("UPDATE identifiers SET valid_until = '2026-07-01T00:00:00+00:00' WHERE seq = 1")
    conn.execute(
        "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,"
        " source, observed_at, valid_from) VALUES ('jordan', 'email', 'alex@oldco.example',"
        " 'alex@oldco.example', 't', 'x', '2026-07-01T00:00:00+00:00')"
    )
    with pytest.raises(sqlite3.IntegrityError, match="overlap"):
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,"
            " source, observed_at, valid_from, valid_until) VALUES ('jordan', 'email',"
            " 'alex@oldco.example', 'alex@oldco.example', 't', 'x',"
            " '2026-06-20T00:00:00+00:00', '2026-06-25T00:00:00+00:00')"
        )


# ── as-of resolution + transfers, end to end through the REAL engine ─────────


@pytest.mark.fixture
def test_own004_shape_end_to_end() -> None:
    """One address, two holders, meetings on both sides of the boundary (task 6.1)."""
    engine = _engine()
    alex = _person(engine, ADDR, "Alex", JUNE)
    jordan = _person(engine, "jordan@newco.example", "Jordan", JUNE)

    # Before any transfer: every instant resolves to Alex (open-ended mapping).
    assert _resolve_at(engine, ADDR, JUNE) == alex
    assert _resolve_at(engine, ADDR, AUGUST) == alex

    result = engine.record_identifier_transfer(
        IdentifierType.email, ADDR, jordan, boundary_at=JULY, now=NOW
    )
    assert result["status"] == "transferred"

    # As-of attribution: meetings before the transfer belong to Alex, after to Jordan.
    assert _resolve_at(engine, ADDR, JUNE) == alex
    assert _resolve_at(engine, ADDR, AUGUST) == jordan
    # The boundary instant belongs to the successor (half-open).
    assert _resolve_at(engine, ADDR, JULY) == jordan
    # Idempotent re-record: no-op.
    again = engine.record_identifier_transfer(
        IdentifierType.email, ADDR, jordan, boundary_at=JULY, now=NOW
    )
    assert again == {"status": "already_held", "closed": 0, "opened": 0}


@pytest.mark.fixture
def test_transfer_rewrites_no_settled_attribution() -> None:
    """Interval rows move; nothing else in the store does (task 4.1)."""
    engine = _engine()
    alex = _person(engine, ADDR, "Alex", JUNE)
    jordan = _person(engine, "jordan@newco.example", "Jordan", JUNE)
    conn = engine._conn_or_raise()
    persons_before = conn.execute("SELECT id, preferred_name FROM persons ORDER BY id").fetchall()

    engine.record_identifier_transfer(IdentifierType.email, ADDR, jordan, boundary_at=JULY, now=NOW)
    persons_after = conn.execute("SELECT id, preferred_name FROM persons ORDER BY id").fetchall()
    assert persons_before == persons_after
    # The prior holder KEEPS the historical interval — history is not pulled away from Alex.
    rows = conn.execute(
        "SELECT canonical_id, valid_from, valid_until FROM identifiers "
        "WHERE normalized_value = ? ORDER BY valid_from",
        (ADDR,),
    ).fetchall()
    assert rows == [
        (alex, OWNERSHIP_EPOCH, iso_instant(JULY)),
        (jordan, iso_instant(JULY), None),
    ]


@pytest.mark.fixture
def test_boundary_correction_is_recorded_and_idempotent() -> None:
    """A mistaken boundary closes/reopens at the corrected date and records itself (4.3)."""
    engine = _engine()
    _person(engine, ADDR, "Alex", JUNE)
    jordan = _person(engine, "jordan@newco.example", "Jordan", JUNE)
    engine.record_identifier_transfer(IdentifierType.email, ADDR, jordan, boundary_at=JULY, now=NOW)

    corrected = datetime(2026, 7, 15, 0, 0, tzinfo=UTC)
    result = engine.record_identifier_transfer(
        IdentifierType.email, ADDR, jordan, boundary_at=corrected, now=NOW
    )
    assert result["status"] == "corrected"
    # Attribution follows the corrected boundary in both directions.
    assert _resolve_at(engine, ADDR, datetime(2026, 7, 10, tzinfo=UTC)) != jordan
    assert _resolve_at(engine, ADDR, datetime(2026, 7, 20, tzinfo=UTC)) == jordan
    # Correcting EARLIER works too (shrink-then-grow ordering under the triggers).
    earlier = datetime(2026, 6, 20, 0, 0, tzinfo=UTC)
    assert (
        engine.record_identifier_transfer(
            IdentifierType.email, ADDR, jordan, boundary_at=earlier, now=NOW
        )["status"]
        == "corrected"
    )
    assert _resolve_at(engine, ADDR, datetime(2026, 6, 25, tzinfo=UTC)) == jordan
    # The correction is recorded, never a silent replacement.
    conn = engine._conn_or_raise()
    audits = conn.execute(
        "SELECT correction_type, old_value, new_value FROM corrections "
        "WHERE correction_type LIKE 'identifier_transfer%' ORDER BY applied_at, correction_id"
    ).fetchall()
    kinds = [a[0] for a in audits]
    assert kinds.count("identifier_transfer") == 1
    assert kinds.count("identifier_transfer_correction") == 2


@pytest.mark.fixture
def test_instant_outside_every_interval_resolves_to_nobody() -> None:
    """A fresh value first held from an explicit boundary: earlier instants resolve to none."""
    engine = _engine()
    jordan = _person(engine, "jordan@newco.example", "Jordan", JUNE)
    result = engine.record_identifier_transfer(
        IdentifierType.email, "fresh@newco.example", jordan, boundary_at=JULY, now=NOW
    )
    assert result["status"] == "opened"
    assert _resolve_at(engine, "fresh@newco.example", JUNE) is None  # never the nearest holder
    assert _resolve_at(engine, "fresh@newco.example", AUGUST) == jordan


@pytest.mark.fixture
def test_sequential_handover_is_not_quarantined() -> None:
    """A recorded succession leaves both real people holding their spans — no neutral stub (3.2)."""
    engine = _engine()
    _person(engine, ADDR, "Alex", JUNE)
    jordan = _person(engine, "jordan@newco.example", "Jordan", JUNE)
    engine.record_identifier_transfer(IdentifierType.email, ADDR, jordan, boundary_at=JULY, now=NOW)
    conn = engine._conn_or_raise()
    holders = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT canonical_id FROM identifiers WHERE normalized_value = ?", (ADDR,)
        )
    }
    names = {
        str(r[0])
        for r in conn.execute(
            f"SELECT preferred_name FROM persons WHERE id IN ({','.join('?' * len(holders))})",
            tuple(holders),
        )
    }
    assert names == {"Alex", "Jordan"}, "no neutral cardless stub was minted"


@pytest.mark.unit
def test_no_boundary_is_ever_inferred() -> None:
    """Grep-proof: nothing calls the transfer seam outside the explicit engine API + tests (4.2)."""
    src_root = Path(__file__).resolve().parents[3]
    offenders: list[str] = []
    for py in src_root.glob("packages/*/src/**/*.py"):
        text = py.read_text()
        if "record_identifier_transfer(" not in text:
            continue
        rel = str(py.relative_to(src_root))
        if rel.endswith(("universal_contacts/storage.py", "universal_contacts/engine.py")):
            continue  # the seam + its one wrapper
        offenders.append(rel)
    assert not offenders, f"a non-owner path records ownership boundaries: {offenders}"


# ── call-site inventory pin (task 2.3) ───────────────────────────────────────

#: EVERY production call site of the as-of value lookups. A new call site fails this pin until
#: it is reviewed here — supplying the right instant is a per-site decision, never a default.
EXPECTED_LOOKUP_CALL_SITES = {
    ("universal_contacts/storage.py", "clear_stale_activation_stamps"),
    ("universal_contacts/engine.py", "resolve"),
    # The transfer wrapper probes the CURRENT holder (explicit present) before recording,
    # to invalidate both parties' replay outcomes.
    ("universal_contacts/engine.py", "record_identifier_transfer"),
    ("universal_contacts/engine.py", "resolve_batch"),
    # The tombstone-aware suppression probe: as-of the observation, like resolve.
    ("universal_contacts/engine.py", "is_forgotten_identifier"),
    ("universal_contacts/engine.py", "_resolve_owner_target"),
    # Owner-fold evidence: does the self-stamp carry a key the owner held at that moment?
    ("universal_contacts/engine.py", "_self_stamp_carries_owner_key"),
    ("universal_contacts/engine.py", "find_or_activate_person"),
    ("universal_contacts/resolution.py", "_resolve_signal"),
    ("universal_contacts/bootstrap/bootstrap.py", "_build_owner_candidates"),
}


@pytest.mark.unit
def test_lookup_call_site_inventory_is_pinned() -> None:
    src_root = Path(__file__).resolve().parents[1]
    found: set[tuple[str, str]] = set()
    for py in src_root.glob("src/**/*.py"):
        text = py.read_text()
        if "lookup_identifier(" not in text and "lookup_email_any_type(" not in text:
            continue
        tree = ast.parse(text)
        rel = str(py.relative_to(src_root / "src"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                for call in ast.walk(node):
                    if isinstance(call, ast.Call):
                        fn = call.func
                        name = (
                            fn.attr
                            if isinstance(fn, ast.Attribute)
                            else fn.id
                            if isinstance(fn, ast.Name)
                            else ""
                        )
                        if name in ("lookup_identifier", "lookup_email_any_type"):
                            found.add((rel, node.name))
                            kwargs = {k.arg for k in call.keywords}
                            assert "as_of" in kwargs, (
                                f"{rel}::{node.name} calls {name} without an explicit as_of"
                            )
    # Definitions themselves don't count as call sites.
    found.discard(("universal_contacts/storage.py", "lookup_identifier"))
    found.discard(("universal_contacts/storage.py", "lookup_email_any_type"))
    assert found == EXPECTED_LOOKUP_CALL_SITES, (
        f"unreviewed lookup call sites: {found ^ EXPECTED_LOOKUP_CALL_SITES}"
    )


@pytest.mark.unit
def test_released_contact_card_is_not_a_current_merge_grade_link() -> None:
    """quickfix contact-id-history-leak: a card whose tenure ENDED must vanish from the
    current-holdings reader (merge links, veto pairs, splits) while staying resolvable
    through the as-of lookup — sliced values are attribution-grade, never merge-grade."""
    from universal_contacts import storage

    engine = _engine()
    holder = _person(engine, "card.holder@example.com", "Card Holder", NOW - timedelta(days=30))
    card_signal = make_identity_signal(
        [
            make_identifier("card.holder@example.com", identifier_type=IdentifierType.email),
            make_identifier("CARD-123", identifier_type=IdentifierType.apple_contact_id),
        ],
        source="test",
        co_occurrence_context="contact card",
    )
    engine.assert_identities([card_signal])

    conn = engine._conn_or_raise()
    assert storage.get_apple_contact_ids(conn, holder) == ["CARD-123"]

    released = engine.record_identifier_release(
        IdentifierType.apple_contact_id, "CARD-123", boundary_at=NOW, now=NOW
    )
    assert released["status"] == "released"

    assert storage.get_apple_contact_ids(conn, holder) == [], (
        "a released card acted as a CURRENT holding"
    )
    # History survives: the tenure still resolves for the time it was held (as-of).
    held_at = NOW - timedelta(days=1)
    got = engine.resolve(
        make_identifier(
            "CARD-123", identifier_type=IdentifierType.apple_contact_id, observed_at=held_at
        )
    )
    assert got is not None and str(got.value) == holder
