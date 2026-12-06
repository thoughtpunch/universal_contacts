"""Phonetic key utility (E11a): Double-Metaphone primary+alternate, Soundex fallback.

A pure, deterministic blocking key shared in ``the shared schemas`` so any package can generate
phonetic candidate pairs. This is a CANDIDATE-GENERATION signal ONLY — it never decides a
merge (that gating lives in ``universal-contacts``). No I/O, no logging, no time, no DB.
"""

from __future__ import annotations

from metaphone import doublemetaphone

# Soundex consonant groups (standard algorithm). Vowels + H/W/Y are dropped.
_SOUNDEX_MAP = {
    "B": "1",
    "F": "1",
    "P": "1",
    "V": "1",
    "C": "2",
    "G": "2",
    "J": "2",
    "K": "2",
    "Q": "2",
    "S": "2",
    "X": "2",
    "Z": "2",
    "D": "3",
    "T": "3",
    "L": "4",
    "M": "5",
    "N": "5",
    "R": "6",
}


def _normalize(name: str) -> str:
    """Lowercase, keep letters + spaces, collapse whitespace. Pure."""
    kept = "".join(c if (c.isalpha() or c.isspace()) else " " for c in name.lower())
    return " ".join(kept.split())


def _soundex(token: str) -> str:
    """Classic Soundex of a single token (uppercase letter + 3 digits).

    ``token`` is a non-empty, letters-only word from :func:`_normalize`; every letter
    upper-cases to at least one letter, so ``letters`` is never empty.
    """
    letters = [c for c in token.upper() if c.isalpha()]
    first = letters[0]
    out = first
    prev = _SOUNDEX_MAP.get(first, "")
    for c in letters[1:]:
        code = _SOUNDEX_MAP.get(c, "")
        if code and code != prev:
            out += code
        # H and W do not reset the "previous code" (they are transparent); vowels do.
        if c not in ("H", "W"):
            prev = code
        if len(out) >= 4:
            break
    return (out + "000")[:4]


def phonetic_key(name: str) -> tuple[str, str]:
    """Return a ``(primary, alternate)`` phonetic key for a name.

    Double-Metaphone primary + alternate codes over the normalized name; when Double-Metaphone
    yields no primary code, falls back to Soundex of the first token (alternate empty). Returns
    ``("", "")`` for a name with no usable letters. Pure and deterministic — equal inputs always
    return equal keys, and two phonetic spellings of one name share a primary code.
    """
    norm = _normalize(name)
    if not norm:
        return ("", "")
    primary, alternate = doublemetaphone(norm)
    if primary:
        return (primary, alternate)
    # Double-Metaphone produced nothing usable — fall back to Soundex of the first token.
    first_token = norm.split()[0]
    return (_soundex(first_token), "")
