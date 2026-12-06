"""Unit tests for soft-merge confidence scoring."""

from __future__ import annotations

import pytest

from universal_contacts.scoring import score_name_only_merge, score_soft_merge

# ---------------------------------------------------------------------------
# 2.3 perfect name match + 1 soft key → score == 0.85
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_perfect_name_match_with_soft_key_hits_threshold() -> None:
    score, breakdown = score_soft_merge(
        a_name="Gabe Rivera",
        b_name="Gabe Rivera",
        shared_soft_keys=1,
        a_org=None,
        b_org=None,
    )
    assert score == pytest.approx(0.85, abs=1e-6)
    assert breakdown["soft_key_weight"] == pytest.approx(0.40)
    assert breakdown["name_weight"] == pytest.approx(0.45)
    assert breakdown["org_overlap_weight"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 2.4 dissimilar names + same org → score < 0.85
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_dissimilar_names_same_org_below_threshold() -> None:
    score, _ = score_soft_merge(
        a_name="Alice Chen",
        b_name="Bob Martinez",
        shared_soft_keys=1,
        a_org="Acme Corp",
        b_org="Acme Corp",
    )
    assert score < 0.85


# ---------------------------------------------------------------------------
# 2.5 shared_soft_keys=0 → total score == 0.0
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_no_soft_key_match_scores_zero() -> None:
    score, breakdown = score_soft_merge(
        a_name="Gabe Rivera",
        b_name="Gabe Rivera",
        shared_soft_keys=0,
        a_org="Same Corp",
        b_org="Same Corp",
    )
    assert score == 0.0
    assert breakdown["soft_key_weight"] == 0.0
    assert breakdown["name_weight"] == 0.0
    assert breakdown["org_overlap_weight"] == 0.0


# ---------------------------------------------------------------------------
# 2.6 determinism test
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_scoring_is_deterministic() -> None:
    kwargs = dict(
        a_name="Gabe Rivera",
        b_name="Gabriel Rivera",
        shared_soft_keys=1,
        a_org="Acme",
        b_org="Acme",
    )
    result1 = score_soft_merge(**kwargs)  # type: ignore[arg-type]
    result2 = score_soft_merge(**kwargs)  # type: ignore[arg-type]
    assert result1 == result2


# ---------------------------------------------------------------------------
# Additional coverage
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_org_overlap_adds_weight() -> None:
    score_no_org, _ = score_soft_merge("Gabe Rivera", "Gabe Rivera", 1, None, None)
    score_with_org, breakdown = score_soft_merge("Gabe Rivera", "Gabe Rivera", 1, "Acme", "Acme")
    assert score_with_org > score_no_org
    assert breakdown["org_overlap_weight"] == pytest.approx(0.15)


@pytest.mark.unit
def test_no_org_overlap_when_different_orgs() -> None:
    _, breakdown = score_soft_merge("Gabe Rivera", "Gabe Rivera", 1, "Acme Corp", "Widget LLC")
    assert breakdown["org_overlap_weight"] == 0.0


@pytest.mark.unit
def test_extra_soft_keys_dont_increase_score() -> None:
    score_one, _ = score_soft_merge("Gabe Rivera", "Gabe Rivera", 1, None, None)
    score_many, _ = score_soft_merge("Gabe Rivera", "Gabe Rivera", 5, None, None)
    assert score_one == score_many


# ---------------------------------------------------------------------------
# Name normalization integration — Gabe↔Gabriel, José↔Jose
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_gabe_rivera_and_gabriel_l_rivera_score_at_threshold() -> None:
    """Nickname expansion + middle-initial stripping must push this to ≥ 0.85."""
    score, _ = score_soft_merge(
        a_name="Gabe Rivera",
        b_name="Gabriel L. Rivera",
        shared_soft_keys=1,
        a_org=None,
        b_org=None,
    )
    assert score >= 0.85, f"Expected ≥ 0.85, got {score}"


@pytest.mark.unit
def test_jose_garcia_accent_and_plain_score_at_threshold() -> None:
    """Diacritic stripping must push José García / Jose Garcia to ≥ 0.85."""
    score, _ = score_soft_merge(
        a_name="José García",
        b_name="Jose Garcia",
        shared_soft_keys=1,
        a_org=None,
        b_org=None,
    )
    assert score >= 0.85, f"Expected ≥ 0.85, got {score}"


@pytest.mark.unit
def test_alice_chen_and_bob_martinez_still_below_threshold() -> None:
    """Completely different names must not merge even after normalization."""
    score, _ = score_soft_merge(
        a_name="Alice Chen",
        b_name="Bob Martinez",
        shared_soft_keys=1,
        a_org=None,
        b_org=None,
    )
    assert score < 0.85, f"Expected < 0.85, got {score}"


# ---------------------------------------------------------------------------
# score_name_only_merge tests (task 7.1)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_name_only_rare_identical_names_score_high() -> None:
    score, breakdown = score_name_only_merge("Zorvan Quillabrook", "Zorvan Quillabrook")
    assert score >= 0.95, f"Expected ≥ 0.95, got {score}"
    assert breakdown["expected_count"] <= 500


@pytest.mark.unit
def test_name_only_common_name_has_high_expected_count() -> None:
    _, breakdown = score_name_only_merge("John Smith", "John Smith")
    assert breakdown["expected_count"] > 5000


@pytest.mark.unit
def test_name_only_dissimilar_names_score_low() -> None:
    score, _ = score_name_only_merge("Alice Chen", "Bob Martinez")
    assert score < 0.50, f"Expected < 0.50, got {score}"


@pytest.mark.unit
def test_name_only_breakdown_has_required_keys() -> None:
    _, breakdown = score_name_only_merge("Gabe Rivera", "Gabe Rivera")
    for key in ("name_similarity", "rarity_weight", "expected_count", "final_score"):
        assert key in breakdown, f"Missing key: {key}"


@pytest.mark.unit
def test_name_only_gabriel_rivera_auto_merge_zone() -> None:
    # Gabriel (expanded from Gabe) + Rivera: expected ~471 → auto-merge
    score, breakdown = score_name_only_merge("Gabe Rivera", "Gabriel Rivera")
    assert breakdown["expected_count"] <= 500
    assert score >= 0.90


@pytest.mark.unit
def test_name_only_score_is_deterministic() -> None:
    s1, b1 = score_name_only_merge("Gabe Rivera", "Gabriel L. Rivera")
    s2, b2 = score_name_only_merge("Gabe Rivera", "Gabriel L. Rivera")
    assert s1 == s2
    assert b1 == b2
