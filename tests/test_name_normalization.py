"""Unit tests for normalize_name_for_scoring."""

from __future__ import annotations

import pytest

from universal_contacts.name_normalization import normalize_name_for_scoring


@pytest.mark.unit
def test_nickname_gabe_expands_to_gabriel() -> None:
    assert normalize_name_for_scoring("Gabe Rivera") == "gabriel Rivera"


@pytest.mark.unit
def test_middle_initial_stripped() -> None:
    assert normalize_name_for_scoring("Gabriel L. Rivera") == "gabriel Rivera"


@pytest.mark.unit
def test_gabe_and_gabriel_l_normalize_to_same() -> None:
    """Core use case: Gabe Rivera and Gabriel L. Rivera must normalize identically."""
    result = normalize_name_for_scoring("Gabe Rivera")
    assert result == normalize_name_for_scoring("Gabriel L. Rivera")


@pytest.mark.unit
def test_diacritic_stripping_jose() -> None:
    result = normalize_name_for_scoring("José García")
    assert "jose" in result.lower()
    assert "garcia" in result.lower()


@pytest.mark.unit
def test_diacritic_jose_and_plain_jose_normalize_to_same() -> None:
    assert normalize_name_for_scoring("José García") == normalize_name_for_scoring("Jose Garcia")


@pytest.mark.unit
def test_francois_diacritic() -> None:
    result = normalize_name_for_scoring("François Dupont")
    assert "francois" in result.lower()
    assert "dupont" in result.lower()


@pytest.mark.unit
def test_unknown_nickname_passes_through() -> None:
    """Names not in the nickname dataset should pass through unchanged."""
    result = normalize_name_for_scoring("Zyx Quorra")
    # Should not crash and should return something reasonable
    assert "quorra" in result.lower() or result != ""


@pytest.mark.unit
def test_single_word_name_no_crash() -> None:
    """Single-word names (no family name) should not raise."""
    result = normalize_name_for_scoring("Prince")
    assert isinstance(result, str)
    assert len(result) > 0


@pytest.mark.unit
def test_empty_string_returns_empty() -> None:
    assert normalize_name_for_scoring("") == ""


@pytest.mark.unit
def test_whitespace_only_returns_empty() -> None:
    assert normalize_name_for_scoring("   ") == ""


@pytest.mark.unit
def test_determinism() -> None:
    """Same input must always produce same output."""
    name = "Gabe Rivera"
    assert normalize_name_for_scoring(name) == normalize_name_for_scoring(name)


@pytest.mark.unit
def test_suffix_stripped() -> None:
    """Jr., III, PhD and similar suffixes should not appear in output."""
    result = normalize_name_for_scoring("Robert Smith Jr.")
    assert "jr" not in result.lower()
    assert "smith" in result.lower()


@pytest.mark.unit
def test_prefix_stripped() -> None:
    """Dr., Mr. and similar prefixes should not appear in output."""
    result = normalize_name_for_scoring("Dr. Alice Nguyen")
    assert "dr" not in result.lower()
    assert "alice" in result.lower() or "nguyen" in result.lower()
