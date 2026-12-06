"""Completeness contracts: explicit empty-with-reason (RZI-019 / E042)."""

from __future__ import annotations

from universal_contacts.schemas.completeness import CompletenessContract, TableClassification
from universal_contacts.schemas.source_provenance import SourceBackedRelation, SourceRelationCategory

__all__ = ["completeness_contracts", "source_backed_relations", "table_classifications"]

#: Written reason this package currently declares no contracts (E042 conscious exemption).
COMPLETENESS_CONTRACTS_EMPTY_REASON = (
    "The people store's integrity is governed by the identity-accretion invariant and the "
    "merge ledger (RZI-001/RZI-003); no audited hollow-write class exists here yet — "
    "declare the first contract with its finding."
)


def source_backed_relations() -> list[SourceBackedRelation]:
    """People source-backed relations (§2.3, post-launch-global-provenance).

    The people store's source-backed relations are all **provider-grain**, never a finer
    source-config grain. A canonical identity spans sources by construction (the same person's
    email arrives from ``apple_contacts``, ``gmail``, and ``imessage``), so no single mailbox /
    thread / channel "owns" an identifier, a name variant, or an identity-candidate finding — the
    honest source-config grain is the PROVIDER that vacuumed the row (the ``source`` column, which
    for ``identity_candidate_findings`` is ``IdentitySignal.source``, the only source field the
    signal carries). Rather than invent a fake finer physical ``source_id`` (a hollow write), each
    relation is exposed through an indexed ``<name>_by_source`` VIEW (defined in ``storage.py``)
    that aliases ``source`` to both ``provider`` and ``source_id`` so ``WHERE source_id = ?``
    (queried by provider) is uniform with the rest of the system. ``state`` category: these carry
    only the source grain, with no separate ``source_item_id`` citation grain at identity grain.

    ``phone_enrichment`` is deliberately ABSENT: it is a derived cache keyed by a normalized phone
    number and enriched from external phone-lookup APIs (``providers_used_json`` / ``name_source``),
    not from any configured owner source. It has no source-config ``source_id`` grain and no literal
    ``source_id`` column, so it is not a source-backed relation (and E045-R3 does not flag it).
    """
    return [
        SourceBackedRelation(
            relation="identifiers_by_source",
            provider="people",
            provider_mixed=True,
            is_view=True,
            category=SourceRelationCategory.state,
        ),
        SourceBackedRelation(
            relation="name_variants_by_source",
            provider="people",
            provider_mixed=True,
            is_view=True,
            category=SourceRelationCategory.state,
        ),
        SourceBackedRelation(
            relation="identity_candidate_findings_by_source",
            provider="people",
            provider_mixed=True,
            is_view=True,
            category=SourceRelationCategory.state,
        ),
    ]


def completeness_contracts() -> list[CompletenessContract]:
    return []


def table_classifications() -> list[TableClassification]:
    """Total required|sparse classification of every column of every owned table (E046).

    required = a column a valid row cannot omit (canonical id / text PK / FK / join key /
    provenance / owner-entity ref / required enum): DB-backstopped NOT NULL (+ CHECK<>'' for
    text). sparse = every other column with a written reason (nullable, or NOT NULL but not
    subject to the empty-string CHECK — timestamps, numeric flags, free-text/JSON content)."""
    return [
        TableClassification(
            store="people",
            table="directory_cards",
            required=("card_id", "source", "content_digest"),
            sparse={
                "display_name": "NOT NULL structural; '' = a card with no name",
                "relation_labels": "NOT NULL JSON list content; '[]' for most cards",
                "relation_names": "NOT NULL JSON list content; '[]' for most cards",
                "is_me": "NOT NULL numeric flag; not empty-CHECK'd",
                "activated_canonical_id": "nullable: set only once the card activates",
                "activation_provenance": "nullable: set at activation (CHECK'd enum)",
                "ingested_at": "audit/observation timestamp; not empty-CHECK'd",
                "first_seen_at": "audit/observation timestamp; not empty-CHECK'd",
                "last_seen_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="directory_identifiers",
            required=("source", "card_id", "identifier_type", "value", "normalized_value"),
            sparse={
                "ingested_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="family_candidate_suggestions",
            required=("id", "card_id", "suggested_relation", "evidence_digest", "status"),
            sparse={
                "source": "NOT NULL DEFAULT provider id; provider-qualified card reference",
                "display_name": "NOT NULL structural; mirrors the card's (possibly empty) name",
                "score": "NOT NULL numeric score; not empty-CHECK'd",
                "evidence_json": "NOT NULL JSON content; '{}' default",
                "resolved_at": "nullable: set only when the owner confirms/rejects",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="corrections",
            required=(
                "correction_id",
                "correction_type",
                "entity_canonical_id",
                "reason",
                "source",
            ),
            sparse={
                "corrected_by": "NOT NULL structural; no empty-string CHECK",
                "entity_b_canonical_id": "nullable; optional/conditional field",
                "field": "nullable; optional/conditional field",
                "old_value": "optional free-text/JSON; absent when uncomputed",
                "new_value": "optional free-text/JSON; absent when uncomputed",
                "applied_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="entity_kind_assertions",
            required=("canonical_id", "entity_kind"),
            sparse={
                "asserted_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="correction_idempotency_keys",
            required=("idempotency_key", "endpoint", "response_json"),
            sparse={
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="identifiers",
            required=(
                "seq",
                "canonical_id",
                "identifier_type",
                "value",
                "normalized_value",
                "source",
                "valid_from",
            ),
            sparse={
                "observed_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
                "ingested_at": "audit/observation timestamp; not empty-CHECK'd",
                "valid_until": "open interval = NULL (still held); set only by a recorded transfer",
            },
        ),
        TableClassification(
            store="people",
            table="identity_candidate_findings",
            required=("id", "content_hash", "signal_json", "source"),
            sparse={
                "observed_at": "audit/observation timestamp; not empty-CHECK'd",
                "emitted_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="identity_projection_state",
            required=("finding_id", "status", "replay_hits", "resolve_count"),
            sparse={
                "canonical_id": "nullable; optional/conditional field",
                "projected_at": "audit/observation timestamp; not empty-CHECK'd",
                "error": "nullable; optional/conditional field",
                "input_digest": "nullable; NULL = legacy/pre-contract row → stale, never fresh",
                "projection_version": "nullable; NULL = legacy/pre-contract row → stale",
                "last_replayed_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="merge_candidates",
            required=("id", "a_canonical_id", "b_canonical_id", "score"),
            sparse={
                "reasons": "structural free-text/JSON; not empty-CHECK'd",
                "status": "NOT NULL structural; no empty-string CHECK",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
                "attempted_at": "drain rotation cursor; NULL until first adjudication attempt",
            },
        ),
        TableClassification(
            store="people",
            table="merge_log",
            required=("seq", "merged_from_canonical_id", "merged_into_canonical_id", "reason"),
            sparse={
                "merged_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="merge_veto",
            required=("seq", "a_source_item_id", "b_source_item_id"),
            sparse={
                "vetoed_at": "audit/observation timestamp; not empty-CHECK'd",
                "reason": "nullable; optional/conditional field",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="name_variants",
            required=("seq", "canonical_id", "variant", "source", "observed_count"),
            sparse={
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="name_candidates",
            required=("id", "canonical_id", "fingerprint", "source", "status"),
            sparse={
                "evidence_ids": "structural free-text/JSON; not empty-CHECK'd",
                "candidate_name": "nullable; absent until the model emits a candidate",
                "confidence": "nullable; absent until the model emits a candidate",
                "rationale_code": "nullable; optional/conditional field",
                "abstain_reason": "nullable; set only when the model abstains",
                "run_id": "nullable; set when a perceiver run processes the row",
                "enqueued_at": "audit/observation timestamp; not empty-CHECK'd",
                "observed_at": "optional timestamp; absent until the candidate is emitted",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="persons",
            required=("id", "is_owner"),
            sparse={
                "preferred_name": "NOT NULL structural; no empty-string CHECK",
                "owner_source": "nullable; optional/conditional field",
                "owner_confirmed_at": "optional timestamp; absent until its event",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="phone_enrichment",
            required=("normalized_number", "entity_type", "confidence", "provisional", "stale"),
            sparse={
                "category": "NOT NULL structural; no empty-string CHECK",
                "display_name": "nullable; optional/conditional field",
                "evidence_json": "structural free-text/JSON; not empty-CHECK'd",
                "providers_used_json": "structural free-text/JSON; not empty-CHECK'd",
                "geo_country": "nullable; optional/conditional field",
                "geo_region": "nullable; optional/conditional field",
                "carrier": "nullable; optional/conditional field",
                "timezones_json": "structural free-text/JSON; not empty-CHECK'd",
                "line_type": "nullable; optional/conditional field",
                "name_source": "nullable; optional/conditional field",
                "enriched_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="soft_match_log",
            required=("id", "a_canonical_id", "b_canonical_id", "score"),
            sparse={
                "reasons": "structural free-text/JSON; not empty-CHECK'd",
                "logged_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="sync_state",
            required=("source",),
            sparse={
                "watermark": "nullable; optional/conditional field",
                "last_sync_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
        TableClassification(
            store="people",
            table="veto_pairs",
            required=("a_canonical_id", "b_canonical_id", "reason"),
            sparse={
                "vetoed_at": "audit/observation timestamp; not empty-CHECK'd",
                "created_at": "audit/observation timestamp; not empty-CHECK'd",
                "updated_at": "audit/observation timestamp; not empty-CHECK'd",
            },
        ),
    ]
