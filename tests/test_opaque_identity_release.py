"""Held opaque-identity release: accretion upgrade + day_pass stub collapse (RZI-018)."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

NOW = datetime(2026, 6, 29, 12, 0, tzinfo=UTC)


def _engine(tmp_path: Path) -> PeopleEngine:
    engine = PeopleEngine(db_path=str(tmp_path / "people.db"), now=NOW)
    engine.initialize()
    return engine


def _uid_signal(uid: str, name: str | None) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.slack_uid,
                value=uid,
                source="slack",
                observed_at=NOW,
            ),
        ],
        co_occurrence_context="slack",
        display_name=(IdentityName(value=name, source="slack", confidence=0.8) if name else None),
        source="slack",
        observed_at=NOW,
    )


def _preferred_name(engine: PeopleEngine, canonical_id: object) -> str:
    with sqlite3.connect(engine._db_path) as conn:
        row = conn.execute(
            "SELECT preferred_name FROM persons WHERE id = ?", (str(canonical_id),)
        ).fetchone()
    return str(row[0]) if row else ""


@pytest.mark.unit
def test_opaque_uid_stub_upgrades_on_first_real_name(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    # Auth incomplete: a UID-only signal creates a person named by the raw UID (held).
    [cid] = engine.assert_identities([_uid_signal("U08SD2RDWNS", None)])
    assert _preferred_name(engine, cid) == "U08SD2RDWNS"

    # Auth fixed + re-sync: the SAME slack_uid now carries a real name → immediate upgrade,
    # not stranded behind the count>=3 accretion gate.
    [cid2] = engine.assert_identities([_uid_signal("U08SD2RDWNS", "Alice Example")])
    assert cid2 == cid
    assert _preferred_name(engine, cid) == "Alice Example"


@pytest.mark.unit
def test_already_resolved_identity_is_not_destroyed(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    [cid] = engine.assert_identities([_uid_signal("U0REAL", "Bob Real")])
    assert _preferred_name(engine, cid) == "Bob Real"
    # A later opaque re-emission must never downgrade a real name.
    engine.assert_identities([_uid_signal("U0REAL", None)])
    assert _preferred_name(engine, cid) == "Bob Real"


@pytest.mark.unit
def test_day_pass_orphan_stub_goes_to_review_when_identifier_arrives(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    orphan_id = str(uuid.uuid4())
    # Simulate a day_pass orphan: a person whose ONLY name is the raw UID, with NO slack_uid
    # identifier (created from a name-string ref while auth was incomplete).
    with sqlite3.connect(engine._db_path) as conn:
        conn.execute(
            "INSERT INTO persons (id, preferred_name, created_at, updated_at, is_active, is_owner) "
            "VALUES (?, ?, ?, ?, 1, 0)",
            (orphan_id, "U08SD2RDWNS", NOW.isoformat(), NOW.isoformat()),
        )
        conn.execute(
            "INSERT INTO name_variants (canonical_id, variant, source, observed_count, "
            "created_at, updated_at) VALUES (?, ?, 'day_pass', 1, ?, ?)",
            (orphan_id, "U08SD2RDWNS", NOW.isoformat(), NOW.isoformat()),
        )
        conn.commit()

    # The real slack_uid identifier arrives with the real name. A display name stores no
    # account key, so the orphan (named by the raw handle) is NOT absorbed on name equality:
    # the identifier resolves to its own person and the pair is queued for the owner.
    [cid] = engine.assert_identities([_uid_signal("U08SD2RDWNS", "Alice Example")])
    assert str(cid) != orphan_id
    assert _preferred_name(engine, cid) == "Alice Example"
    with sqlite3.connect(engine._db_path) as conn:
        pending = conn.execute(
            "SELECT a_canonical_id, b_canonical_id FROM merge_candidates WHERE status = 'pending'"
        ).fetchall()
        merges = conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0]
    assert [set(row) for row in pending] == [{str(cid), orphan_id}]
    assert merges == 0
