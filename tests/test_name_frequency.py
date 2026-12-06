"""Unit tests for name_frequency module."""

from __future__ import annotations

import pytest

from universal_contacts.name_frequency import full_name_expected_count, rarity_weight


@pytest.mark.unit
def test_rare_name_returns_low_expected_count() -> None:
    # "zorvan quillabrook" — not in either frequency table, uses fallback
    assert full_name_expected_count("zorvan", "quillabrook") <= 500


@pytest.mark.unit
def test_common_name_returns_high_expected_count() -> None:
    assert full_name_expected_count("john", "smith") > 5000


@pytest.mark.unit
def test_gabriel_rivera_is_in_auto_merge_zone() -> None:
    # This is the canonical test case — must be ≤ 500 to auto-merge
    assert full_name_expected_count("gabriel", "rivera") <= 500


@pytest.mark.unit
def test_unknown_first_name_does_not_raise() -> None:
    # Should return a finite positive float using fallback
    result = full_name_expected_count("zzxzxzx", "smith")
    assert isinstance(result, float)
    assert result > 0


@pytest.mark.unit
def test_unknown_last_name_does_not_raise() -> None:
    result = full_name_expected_count("john", "zzxzxzxzx")
    assert isinstance(result, float)
    assert result > 0


@pytest.mark.unit
def test_both_unknown_names_do_not_raise() -> None:
    result = full_name_expected_count("zzxzxzx", "zzxzxzx")
    assert isinstance(result, float)
    assert result >= 0


@pytest.mark.unit
def test_determinism() -> None:
    a = full_name_expected_count("michael", "johnson")
    b = full_name_expected_count("michael", "johnson")
    assert a == b


@pytest.mark.unit
def test_rarity_weight_is_in_range() -> None:
    w = rarity_weight("john", "smith")
    assert 0.0 <= w <= 1.0


@pytest.mark.unit
def test_rarity_weight_rare_name_is_high() -> None:
    # Rare name should produce weight close to 1.0
    assert rarity_weight("zorvan", "quillabrook") > 0.99


@pytest.mark.unit
def test_rarity_weight_common_name_is_low() -> None:
    # Very common name should produce low weight
    assert rarity_weight("john", "smith") < 0.70


@pytest.mark.unit
def test_case_insensitive_lookup() -> None:
    lower = full_name_expected_count("john", "smith")
    upper = full_name_expected_count("JOHN", "SMITH")
    mixed = full_name_expected_count("John", "Smith")
    assert lower == upper == mixed
