"""Name frequency estimation for merge-confidence scoring.

Bundles US Census 2010 surname data and SSA first-name frequency data as static
JSON files. All lookups are in-memory (loaded once at module import).

Usage:
    from universal_contacts.name_frequency import full_name_expected_count, rarity_weight

Thresholds used by the name-only merge path:
    <= 500         -> auto-merge (P(false merge) < 0.025%)
    500 - 5000    -> near-miss log
    > 5000        -> skip name-only path entirely

Formula:
    full_name_expected_count(first, last) =
        P(first) x P(last) x US_POPULATION
    = surnames[last] x firstnames[first] / US_POPULATION

Population reference: 310,000,000 (US Census 2010 baseline, consistent with data)
"""

from __future__ import annotations

import json
from pathlib import Path

_DATA_DIR = Path(__file__).parent / "data"


# Load data once at module import. Keys are lowercase strings.
# _meta and _source keys are filtered out.
def _load(filename: str) -> dict[str, int]:
    raw = json.loads((_DATA_DIR / filename).read_text())
    return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, int)}


_SURNAMES: dict[str, int] = _load("surnames.json")
_FIRSTNAMES: dict[str, int] = _load("firstnames.json")

# Reference population used in the data files (2010 Census baseline)
_US_POPULATION: int = 310_000_000

# Fallback count for names absent from the frequency tables.
# 0.01% prevalence ≈ 31,000 people, but we use 5,000 to be conservative
# (absent from our top-N table means the name is rare, not mid-frequency).
_FALLBACK_COUNT: int = 5_000

# Maximum expected count — used for rarity_weight normalisation denominator.
# "john smith" produces ~36,000; we cap normalisation at 100,000.
_MAX_EXPECTED: float = 100_000.0


def full_name_expected_count(first: str, last: str) -> float:
    """Estimate how many people in the US have this full name combination.

    Uses the independent-distribution approximation:
        expected = P(first) x P(last) x US_POPULATION
                 = count(first) x count(last) / US_POPULATION

    Args:
        first: First name (any case — normalised to lowercase internally).
        last:  Last name (any case — normalised to lowercase internally).

    Returns:
        Estimated count as a float. Always positive. Never raises.

    """
    first_lower = first.strip().lower()
    last_lower = last.strip().lower()

    first_count = _FIRSTNAMES.get(first_lower, _FALLBACK_COUNT)
    last_count = _SURNAMES.get(last_lower, _FALLBACK_COUNT)

    return (first_count * last_count) / _US_POPULATION


def rarity_weight(first: str, last: str) -> float:
    """Return a rarity weight in [0.0, 1.0] for use in merge scoring.

    Rare names -> weight close to 1.0 (strong signal).
    Common names -> weight close to 0.0 (weak signal).

    The weight is 1 - clamp(expected_count / MAX_EXPECTED, 0, 1),
    so a name with expected_count = 0 gets 1.0 and one at or above
    MAX_EXPECTED gets 0.0.
    """
    expected = full_name_expected_count(first, last)
    clamped = min(expected / _MAX_EXPECTED, 1.0)
    return round(1.0 - clamped, 6)


def given_name_frequency(first: str) -> float:
    """Reference share of people carrying this given name (count / reference population).

    A name absent from the bundled table gets the conservative fallback count. Used by
    ``matching.FrequencyTables`` as the smoothing prior for a store's own given-name counts.
    """
    return _FIRSTNAMES.get(first.strip().lower(), _FALLBACK_COUNT) / _US_POPULATION


def surname_frequency(last: str) -> float:
    """Reference share of people carrying this surname (count / reference population)."""
    return _SURNAMES.get(last.strip().lower(), _FALLBACK_COUNT) / _US_POPULATION
