"""Unit tests for the bundled reference name frequencies."""

from __future__ import annotations

import pytest

from universal_contacts.name_frequency import given_name_frequency, surname_frequency

pytestmark = pytest.mark.unit


def test_common_names_are_more_frequent_than_unknown_ones() -> None:
    assert given_name_frequency("john") > given_name_frequency("zorvan") > 0
    assert surname_frequency("smith") > surname_frequency("quillabrook") > 0


def test_unknown_names_share_one_conservative_fallback() -> None:
    assert given_name_frequency("zzxzxzx") == given_name_frequency("zorvan")
    assert surname_frequency("zzxzxzx") == surname_frequency("quillabrook")
    assert given_name_frequency("zorvan") == pytest.approx(5000 / 310_000_000)


def test_lookups_ignore_case_and_surrounding_space() -> None:
    assert given_name_frequency(" John ") == given_name_frequency("john")
    assert surname_frequency("SMITH") == surname_frequency("smith")
