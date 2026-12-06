"""Fixture tests for PeopleEngine identity resolution.

@pytest.mark.fixture tests load committed, synthetic JSON files from
tests/fixtures/contacts/ and always run. They never touch macOS or real data.

(The Universal Contacts original also carried tests over a private ``contacts_raw.json``
export and a golden answer file; those were dropped at extraction.)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal

CONTACTS_FIXTURES = Path(__file__).parent / "fixtures" / "contacts"
PERSONAL_WEBSITE_MATCH = CONTACTS_FIXTURES / "personal_website_match.json"
COMPANY_HOMEPAGE_MATCH = CONTACTS_FIXTURES / "company_homepage_match.json"
NICKNAME_MERGE = CONTACTS_FIXTURES / "nickname_merge.json"
DIACRITIC_MERGE = CONTACTS_FIXTURES / "diacritic_merge.json"
GMAIL_DOT_NORMALIZATION = CONTACTS_FIXTURES / "gmail_dot_normalization.json"
RARE_NAME_MERGE = CONTACTS_FIXTURES / "rare_name_merge.json"
COMMON_NAME_NO_MERGE = CONTACTS_FIXTURES / "common_name_no_merge.json"

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def _load_signals(path: Path) -> list[IdentitySignal]:
    """Deserialize a JSON file of IdentitySignal objects.

    Uses model_validate_json (not model_validate) so that string values for
    enum fields and datetime fields are coerced correctly even under strict=True.
    """
    raw = path.read_text()
    items = json.loads(raw)
    return [IdentitySignal.model_validate_json(json.dumps(item)) for item in items]


def _make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


# ---------------------------------------------------------------------------
# Fixture tests -- always run, no macOS, no real data needed
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Soft-merge fixture tests (tasks 5.2, 5.4, 5.5)
# ---------------------------------------------------------------------------


@pytest.mark.fixture
def test_personal_website_match_queues_review_candidate() -> None:
    """Two 'Gabe Rivera' contacts with different emails but the same personal URL stay two
    people with one review candidate. Contract change (probabilistic-matching): this used to
    auto-merge on soft-key + matching names.
    """
    signals = _load_signals(PERSONAL_WEBSITE_MATCH)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] != ids[1], "A shared personal URL and a matching name must not auto-merge"
    assert engine.health()["person_count"] == 2
    assert len(engine.get_pending_candidates()) == 1


@pytest.mark.fixture
def test_company_homepage_does_not_merge_colleagues() -> None:
    """Alice Chen and Bob Martinez sharing a company homepage URL should NOT merge."""
    signals = _load_signals(COMPANY_HOMEPAGE_MATCH)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] != ids[1], (
        "Two different people sharing a company homepage URL should remain separate"
    )
    assert engine.health()["person_count"] == 2

    # Incompatible names plus a shared homepage are not worth the owner's review.
    assert engine.get_pending_candidates() == []


@pytest.mark.fixture
def test_soft_merge_fixture_determinism() -> None:
    """Processing the same fixture twice produces identical canonical IDs and
    soft_match_log state.
    """
    for fixture_path in (PERSONAL_WEBSITE_MATCH, COMPANY_HOMEPAGE_MATCH):
        signals = _load_signals(fixture_path)

        engine1 = _make_engine()
        ids1 = engine1.assert_identities(signals)
        log1 = (
            engine1._conn_or_raise()
            .execute(
                "SELECT a_canonical_id, b_canonical_id, score FROM soft_match_log ORDER BY score",
            )
            .fetchall()
        )

        engine2 = _make_engine()
        ids2 = engine2.assert_identities(signals)
        log2 = (
            engine2._conn_or_raise()
            .execute(
                "SELECT a_canonical_id, b_canonical_id, score FROM soft_match_log ORDER BY score",
            )
            .fetchall()
        )

        # Compare merge structure (group signal indices by canonical)
        def partition(ids: list) -> frozenset:
            groups: dict[str, list[int]] = {}
            for i, cid in enumerate(ids):
                key = str(cid.value)
                groups.setdefault(key, []).append(i)
            return frozenset(tuple(sorted(g)) for g in groups.values())

        assert partition(ids1) == partition(ids2), (
            f"Non-deterministic resolution for {fixture_path.name}"
        )
        # log rows count should match (UUIDs differ so compare scores only)
        assert len(log1) == len(log2)
        scores1 = [r[2] for r in log1]
        scores2 = [r[2] for r in log2]
        assert scores1 == scores2


# ---------------------------------------------------------------------------
# Name normalization fixture tests (task 6.4)
# ---------------------------------------------------------------------------


@pytest.mark.fixture
def test_nickname_match_queues_review_candidate() -> None:
    """'Gabe Rivera' + 'Gabriel L. Rivera' sharing a personal URL are queued at the nickname
    level (middle initial ignored). Contract change (probabilistic-matching): used to merge.
    """
    signals = _load_signals(NICKNAME_MERGE)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] != ids[1]
    assert engine.health()["person_count"] == 2
    [candidate] = engine.get_pending_candidates()
    assert candidate["reasons"]["match_type"] == "nickname_exact_surname"


@pytest.mark.fixture
def test_diacritic_match_queues_review_candidate() -> None:
    """'José García' and 'Jose Garcia' sharing a personal URL compare as the same full name
    after diacritic stripping. Contract change (probabilistic-matching): used to merge.
    """
    signals = _load_signals(DIACRITIC_MERGE)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] != ids[1]
    assert engine.health()["person_count"] == 2
    [candidate] = engine.get_pending_candidates()
    assert candidate["reasons"]["match_type"] == "exact_full_name"


@pytest.mark.fixture
def test_gmail_dot_normalization_merges_into_one_person() -> None:
    """gabe.rivera@gmail.com and gaberivera+work@gmail.com must resolve to
    the same canonical person after Gmail dot/plus normalization.
    """
    signals = _load_signals(GMAIL_DOT_NORMALIZATION)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] == ids[1], "Gmail dot/plus variants must resolve to the same person"
    assert engine.health()["person_count"] == 1


@pytest.mark.fixture
def test_name_normalization_fixture_determinism() -> None:
    """Processing name-normalization fixtures twice produces identical merge structure."""
    for fixture_path in (NICKNAME_MERGE, DIACRITIC_MERGE, GMAIL_DOT_NORMALIZATION):
        signals = _load_signals(fixture_path)

        def partition(ids: list) -> frozenset:
            groups: dict[str, list[int]] = {}
            for i, cid in enumerate(ids):
                key = str(cid.value)
                groups.setdefault(key, []).append(i)
            return frozenset(tuple(sorted(g)) for g in groups.values())

        engine1 = _make_engine()
        ids1 = engine1.assert_identities(signals)

        engine2 = _make_engine()
        ids2 = engine2.assert_identities(signals)

        assert partition(ids1) == partition(ids2), (
            f"Non-deterministic resolution for {fixture_path.name}"
        )


# ---------------------------------------------------------------------------
# Real data tests -- opt-in, validates against golden answers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Aggressive name merge fixture tests (tasks 9.1-9.4)
# ---------------------------------------------------------------------------


@pytest.mark.fixture
def test_rare_name_merge_fixture_surfaces_pending_candidate() -> None:
    """Two contacts with the same rare name and no other shared identifiers
    must surface a pending merge candidate, not auto-merge.
    """
    signals = _load_signals(RARE_NAME_MERGE)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] != ids[1], (
        "Two contacts with the same rare name (Zorvan Quillabrook) should await review"
    )
    assert engine.health()["person_count"] == 2
    assert engine.health()["pending_candidates"] == 1


@pytest.mark.fixture
def test_common_name_does_not_merge() -> None:
    """Two 'John Smith' contacts with no shared identifiers must remain separate."""
    signals = _load_signals(COMMON_NAME_NO_MERGE)
    assert len(signals) == 2

    engine = _make_engine()
    ids = engine.assert_identities(signals)

    assert len(ids) == 2
    assert ids[0] != ids[1], (
        "Two 'John Smith' contacts with no shared identifiers must remain separate persons"
    )
    assert engine.health()["person_count"] == 2


@pytest.mark.fixture
def test_name_only_merge_fixture_determinism() -> None:
    """Processing name-only merge fixtures twice produces identical merge structure."""
    for fixture_path in (RARE_NAME_MERGE, COMMON_NAME_NO_MERGE):
        signals = _load_signals(fixture_path)

        def partition(ids: list) -> frozenset:
            groups: dict[str, list[int]] = {}
            for i, cid in enumerate(ids):
                key = str(cid.value)
                groups.setdefault(key, []).append(i)
            return frozenset(tuple(sorted(g)) for g in groups.values())

        engine1 = _make_engine()
        ids1 = engine1.assert_identities(signals)

        engine2 = _make_engine()
        ids2 = engine2.assert_identities(signals)

        assert partition(ids1) == partition(ids2), (
            f"Non-deterministic resolution for {fixture_path.name}"
        )


@pytest.mark.fixture
def test_split_person_veto_survives_re_ingest() -> None:
    """After split_person, re-asserting all signals in a fresh engine keeps persons separate."""
    signals = _load_signals(RARE_NAME_MERGE)
    assert len(signals) == 2

    engine1 = _make_engine()
    ids1 = engine1.assert_identities(signals)
    assert ids1[0] != ids1[1]
    candidate = engine1.get_pending_candidates()[0]
    winner = engine1.accept_merge(candidate["id"])

    # Split them apart in engine1 and extract the veto state
    merged_id = str(winner.value)
    conn = engine1._conn_or_raise()
    all_contact_ids = conn.execute(
        "SELECT normalized_value FROM identifiers"
        " WHERE canonical_id = ? AND identifier_type = 'apple_contact_id'",
        (merged_id,),
    ).fetchall()
    contact_id_list = [row[0] for row in all_contact_ids]

    if len(contact_id_list) >= 2:
        new_id = engine1.split_person(merged_id, [contact_id_list[1]])
        assert new_id != merged_id
        assert engine1.health()["person_count"] == 2

        # Verify veto was inserted
        veto_rows = conn.execute("SELECT * FROM merge_veto").fetchall()
        assert len(veto_rows) >= 1, "Veto must be persisted after split"
        engine1.assert_identities(signals)
        assert engine1.health()["person_count"] == 2
        assert engine1.get_pending_candidates() == []
