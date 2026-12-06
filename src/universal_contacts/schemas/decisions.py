"""Decision vocabulary: cross-engine pending decisions surfaced to the owner.

DecisionItem is the canonical type for anything the owner needs to decide on --
merge candidates, sphere uncertainty, obligation resolution, family roles, etc.
These models define the review contract between the engine and its host.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from universal_contacts.schemas.types import Confidence


class DecisionType(StrEnum):
    belief = "belief"
    merge_candidate = "merge_candidate"
    sphere_uncertain = "sphere_uncertain"
    obligation_resolution = "obligation_resolution"
    family_role = "family_role"
    calendar_type = "calendar_type"
    correction_propagation = "correction_propagation"
    timezone_drift = "timezone_drift"


class DecisionRefKind(StrEnum):
    """Typed vocabulary for what a decision reference points at (RZI-013).

    Only ``person`` may populate person-typed columns (``subject_canonical_id``) and
    person-rendering surfaces (PersonLink). Every other kind is an engine-local record
    identity used for dedupe, execution routing, or pair/context rendering.
    """

    person = "person"
    merge_candidate = "merge_candidate"
    relationship_edge = "relationship_edge"
    obligation = "obligation"
    belief_inference = "belief_inference"
    calendar_event = "calendar_event"
    schema_kind = "schema_kind"
    propagation_group = "propagation_group"
    owner_fact = "owner_fact"


class DecisionRef(BaseModel):
    """A typed reference from a decision to an entity or engine-local record.

    Used for subject references (what the decision is *about*) and the optional
    action target (what acting on the decision *operates on*). An id in a ref is
    only meaningful together with its ``kind`` — a ``merge_candidate`` id merely
    *looks like* a canonical person id and must never flow into person-typed
    columns or person-link surfaces (RZI-004 hard typing).
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    kind: DecisionRefKind = Field(description="What namespace/type this reference points at.")
    id: str = Field(min_length=1, description="Identifier within the referenced namespace.")


class DecisionItem(BaseModel):
    """A pending decision item surfaced from an engine for the owner to act on.

    Each engine queries its own state for unresolved items and produces DecisionItems.
    The backplane aggregator collects these, prioritises them, and writes them to
    beliefs.db pending_inferences for the interactive-decisions flow to surface in chat.

    Decision identity is split (decision-subject-source-typing):

    - the **source/action target** (``source_engine`` + ``source_id`` + ``source_kind``)
      identifies the engine-local review item — used for dedupe and execution routing,
      NEVER as a subject entity;
    - the optional **subject references** (``subject_refs``) carry the typed entities
      the decision is about. Only a validated ``kind == person`` ref may populate
      ``subject_canonical_id`` / person-link surfaces. A merge candidate's subjects are
      the two people in the pair — its source/action target is the candidate itself.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    decision_type: DecisionType = Field(description="Category of decision required.")
    source_engine: str = Field(description="Engine that produced this item, e.g. 'universal-contacts'.")
    source_id: str = Field(
        description="Engine-local identifier for the item, e.g. merge candidate UUID."
    )
    source_kind: DecisionRefKind = Field(
        description=(
            "Typed kind of the engine-local record identified by source_id "
            "(e.g. merge_candidate, relationship_edge, obligation)."
        )
    )
    subject_refs: list[DecisionRef] = Field(
        default_factory=list,
        description=(
            "Zero or more typed subject references — the entities this decision is about. "
            "Empty for subjectless decisions (valid). Only kind == person refs may render "
            "as person links or populate subject_canonical_id."
        ),
    )
    action_ref: DecisionRef | None = Field(
        default=None,
        description=(
            "Optional richer action target when acting on the decision operates on a "
            "record other than the source item itself."
        ),
    )
    subject_description: str = Field(
        description="Human-readable description of the subject, e.g. 'Alex R (alex@example.com)'."
    )
    engine_belief: str = Field(description="What the engine currently believes, in plain English.")
    engine_confidence: Confidence = Field(description="the engine's confidence in the current belief.")
    evidence_summary: str = Field(
        description="One or two sentence summary of the evidence behind the belief."
    )
    available_actions: list[str] = Field(
        description="Action labels the owner can take, e.g. ['confirm', 'reject', 'defer']."
    )
    priority: int = Field(ge=0, le=100, description="Priority 0-100; higher = surface sooner.")
