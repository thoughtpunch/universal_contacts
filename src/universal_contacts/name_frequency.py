"""Reference name frequencies for the probabilistic matcher.

Bundles US Census 2010 surname data and SSA first-name frequency data as static JSON files.
All lookups are in-memory (loaded once at module import). ``matching.FrequencyTables`` shrinks
a store's own name counts toward these reference shares, so a value seen once cannot dominate.

Population reference: 310,000,000 (US Census 2010 baseline, consistent with the data).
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


def given_name_frequency(first: str) -> float:
    """Reference share of people carrying this given name (count / reference population).

    A name absent from the bundled table gets the conservative fallback count. Used by
    ``matching.FrequencyTables`` as the smoothing prior for a store's own given-name counts.
    """
    return _FIRSTNAMES.get(first.strip().lower(), _FALLBACK_COUNT) / _US_POPULATION


def surname_frequency(last: str) -> float:
    """Reference share of people carrying this surname (count / reference population)."""
    return _SURNAMES.get(last.strip().lower(), _FALLBACK_COUNT) / _US_POPULATION
