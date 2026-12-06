"""Confidence scoring for soft-key-only merge candidates.

All functions are pure -- no I/O, no DB access, deterministic.
Used by PeopleEngine._process_signal when only soft-key identifiers
(URL/social/service handles) match existing canonicals and no hard-key match exists.

Scoring formula (weights sum to 1.0):
  soft_key_weight    = 0.40  flat, capped at 1 soft-key match
  name_weight        = token_sort_ratio(norm(a), norm(b)) / 100.0 * 0.45
                       (names are normalized via normalize_name_for_scoring
                        before comparison -- Bob↔Robert score as identical)
  org_overlap_weight = 0.15 if both orgs non-None and share a token, else 0.0

Default auto-merge threshold: 0.85
  → requires near-perfect name match + soft-key co-occurrence to fire
  → soft key alone (0.40) cannot merge
  → perfect name alone (0.45) cannot merge
  → both together (0.85) exactly hits the threshold
"""

from __future__ import annotations

from rapidfuzz.fuzz import token_sort_ratio

from universal_contacts.name_frequency import full_name_expected_count, rarity_weight
from universal_contacts.name_normalization import normalize_name_for_scoring
from universal_contacts.schemas.phonetic import phonetic_key

# A phonetic-key match raises a weak token similarity up to this floor — but no higher, so a
# phonetic match ALONE stays below the name-only auto-merge gate (0.92): phonetic is a
# candidate-generation / scoring signal, never a merge decision (E11a/E11d).
_PHONETIC_SIMILARITY_FLOOR = 0.90


def score_soft_merge(
    a_name: str,
    b_name: str,
    shared_soft_keys: int,
    a_org: str | None,
    b_org: str | None,
) -> tuple[float, dict[str, float]]:
    """Compute merge confidence for a soft-key-only candidate pair.

    Args:
        a_name: preferred name of the first candidate
        b_name: preferred name of the second candidate
        shared_soft_keys: number of soft-key identifiers shared between the two
        a_org: optional org/company name for the first candidate
        b_org: optional org/company name for the second candidate

    Returns:
        (total_score, breakdown) where total_score is in [0.0, 1.0] and
        breakdown maps component names to their individual contributions.

    """
    if shared_soft_keys == 0:
        return 0.0, {
            "soft_key_weight": 0.0,
            "name_weight": 0.0,
            "org_overlap_weight": 0.0,
        }

    soft_key_weight = 0.40  # flat contribution; additional matches don't add more

    norm_a = normalize_name_for_scoring(a_name)
    norm_b = normalize_name_for_scoring(b_name)
    raw_similarity = token_sort_ratio(norm_a, norm_b)  # 0-100
    name_weight = (raw_similarity / 100.0) * 0.45

    org_overlap_weight = 0.0
    if a_org is not None and b_org is not None:
        a_tokens = set(a_org.lower().split())
        b_tokens = set(b_org.lower().split())
        if a_tokens & b_tokens:
            org_overlap_weight = 0.15

    total_score = soft_key_weight + name_weight + org_overlap_weight
    breakdown = {
        "soft_key_weight": soft_key_weight,
        "name_weight": round(name_weight, 6),
        "org_overlap_weight": org_overlap_weight,
    }
    return round(total_score, 6), breakdown


def score_name_only_merge(
    a_name: str,
    b_name: str,
) -> tuple[float, dict[str, float]]:
    """Score a name-only merge candidate (no shared hard or soft-key identifiers).

    The score combines name similarity and name rarity. A rare name that is
    highly similar to another produces a high score; a common name that matches
    produces a low score (because it could easily be a different person).

    Formula:
        norm_a, norm_b = normalize_name_for_scoring(a_name / b_name)
        name_similarity = token_sort_ratio(norm_a, norm_b) / 100.0
        expected        = full_name_expected_count(first, last) from a_name
        r_weight        = rarity_weight(first, last)   # 0.0 (common) → 1.0 (rare)
        final_score     = name_similarity * r_weight

    Args:
        a_name: Preferred name of the first candidate.
        b_name: Preferred name of the second candidate.

    Returns:
        (final_score, breakdown) where breakdown contains:
            name_similarity, rarity_weight, expected_count, final_score

    """
    norm_a = normalize_name_for_scoring(a_name)
    norm_b = normalize_name_for_scoring(b_name)

    token_similarity = token_sort_ratio(norm_a, norm_b) / 100.0

    # Phonetic feature (E11a/E11d): a shared phonetic key raises a weak token similarity up to a
    # floor BELOW the auto-merge gate — surfacing phonetic variants (Cathy/Kathy) as candidates
    # without ever letting phonetic alone reach an auto-merge. Token-strong matches are unchanged.
    # phonetic_key does its own normalization, so it runs on the raw names (the scoring-normalized
    # form drops single-token names, which would defeat the phonetic match).
    primary_a = phonetic_key(a_name)[0]
    phonetic_match = 1.0 if primary_a and primary_a == phonetic_key(b_name)[0] else 0.0
    name_similarity = max(token_similarity, _PHONETIC_SIMILARITY_FLOOR * phonetic_match)

    # Parse first/last from the normalized form of a_name for frequency lookup.
    # normalize_name_for_scoring returns "<first_lower> <Last>" (first + last only).
    parts_a = norm_a.strip().split()
    if len(parts_a) >= 2:
        first_a = parts_a[0]
        last_a = parts_a[-1]
    elif len(parts_a) == 1:
        first_a = parts_a[0]
        last_a = ""
    else:
        first_a = ""
        last_a = ""

    expected = full_name_expected_count(first_a, last_a) if first_a else 0.0
    r_weight = rarity_weight(first_a, last_a) if first_a else 0.0

    final_score = round(name_similarity * r_weight, 6)

    breakdown: dict[str, float] = {
        "name_similarity": round(name_similarity, 6),
        "token_similarity": round(token_similarity, 6),
        "phonetic_match": phonetic_match,
        "rarity_weight": r_weight,
        "expected_count": round(expected, 4),
        "final_score": final_score,
    }
    return final_score, breakdown
