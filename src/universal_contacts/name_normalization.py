"""Name normalization for soft-merge scoring.

Provides `normalize_name_for_scoring(name)` which produces a canonical form
suitable for fuzzy comparison via token_sort_ratio. Normalization steps:
  1. Diacritic stripping — José → Jose, François → Francois (via unidecode).
  2. Component parsing — strip middle initials, suffixes (Jr., III), prefixes
     (Dr., Mr.) using nameparser.HumanName. Retain first + last only.
  3. Nickname expansion — Bob → Robert, etc. via the nicknames library.
     Strategy: if the first name has its own nicknames (is already canonical),
     use it as-is; otherwise look up its canonical forms and pick the
     alphabetically first one. Unknown names pass through unchanged.

This module is pure — no I/O, no DB access, deterministic.
"""

from __future__ import annotations

from functools import lru_cache

from nameparser import HumanName
from nicknames import NickNamer
from unidecode import unidecode

# Module-level singleton — NickNamer loads its CSV once on first instantiation.
_nicknamer = NickNamer()


def normalize_name_for_scoring(name: str) -> str:
    """Return a canonical form of *name* for use in similarity scoring.

    Applies diacritic stripping, middle-initial removal, and nickname
    expansion so that "Gabe Rivera" and "Gabriel L. Rivera" both return
    the same string.

    Args:
        name: Raw display name (e.g. "Gabriel L. Rivera", "José García").

    Returns:
        Normalized string suitable for token_sort_ratio comparison.
        Empty string if *name* is empty or whitespace-only.

    """
    if not name or not name.strip():
        return ""

    # Step 1: strip diacritics
    ascii_name = unidecode(name).strip()
    if not ascii_name:
        return ""

    # Step 2: parse into components, keep first + last only
    parsed = HumanName(ascii_name)
    first = parsed.first.strip()
    last = parsed.last.strip()

    # Fallback: if nameparser produces no first name, use the full decoded string
    if not first:
        return ascii_name

    # Step 3: expand nickname → canonical formal name
    first_lower = first.lower()
    canonical_first = _expand_nickname(first_lower)

    # Reconstruct
    parts = [canonical_first] + ([last] if last else [])
    return " ".join(parts)


@lru_cache(maxsize=512)
def _expand_nickname(first_lower: str) -> str:
    """Return the canonical form of *first_lower* (already lowercased).

    If the name has its own nicknames (i.e. it IS a canonical name in the
    dataset), return it unchanged. Otherwise look up what canonical names
    it is a nickname for and pick the alphabetically first one. If unknown,
    return it unchanged.

    Result is cached — safe for repeated calls with the same name.
    """
    # If the name already has nicknames, it IS canonical in this dataset.
    if _nicknamer.nicknames_of(first_lower):
        return first_lower

    canonicals = _nicknamer.canonicals_of(first_lower)
    if canonicals:
        return sorted(canonicals)[0]

    return first_lower
