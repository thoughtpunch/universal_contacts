"""Evidence vocabulary: relationship signals and person observations."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from universal_contacts.schemas.identity import IdentityName, RawIdentifier, RawParticipant
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.types import Confidence


class EvidenceType(StrEnum):
    co_attendance = "co_attendance"
    communication_frequency = "communication_frequency"
    thread_participation = "thread_participation"
    channel_co_membership = "channel_co_membership"
    organizer_attendee_pattern = "organizer_attendee_pattern"
    cc_pattern = "cc_pattern"
    mention_pattern = "mention_pattern"
    delegation_pattern = "delegation_pattern"
    user_assertion = "user_assertion"
    external_data = "external_data"
    contact_relation = "contact_relation"
    external_domain_signal = "external_domain_signal"  # cross-org meeting attendance
    recurring_series = "recurring_series"  # persistent recurring meeting co-attendance
    engagement_signal = "engagement_signal"  # structural decline/cancellation (cooling)


class RelationshipSubtype(StrEnum):
    spouse = "spouse"
    child = "child"
    parent = "parent"
    sibling = "sibling"
    friend = "friend"
    known_contact = "known_contact"
    direct_manager = "direct_manager"
    direct_report = "direct_report"
    peer = "peer"
    collaborator = "collaborator"
    vendor = "vendor"
    client = "client"
    unknown = "unknown"


class IdentitySignal(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    identifiers: list[RawIdentifier] = Field(
        description="Identifiers believed to belong to the same person."
    )
    co_occurrence_context: str = Field(
        description=(
            "Human-readable explanation of why these identifiers co-occur. This is context "
            "only; names must travel in display_name, never as parsed substrings."
        )
    )
    display_name: IdentityName | None = Field(
        default=None,
        description="Typed identity label/name candidate with source and confidence.",
    )
    source: str = Field(description="Which provider or system produced this signal.")
    observed_at: datetime = Field(description="When this signal was observed.")
    is_self: bool = Field(
        default=False,
        description=(
            "True when these identifiers belong to the owner — the human on whose behalf "
            "Universal Contacts is authorized. Determined deterministically from the authorization "
            "context (e.g. EKParticipant.isCurrentUser, gmail.users.getProfile, "
            "messages.sender=='self'). Never inferred."
        ),
    )

    @field_validator("identifiers")
    @classmethod
    def at_least_one_identifier(cls, v: list[RawIdentifier]) -> list[RawIdentifier]:
        if len(v) < 1:
            raise ValueError("IdentitySignal must have at least one identifier.")
        return v

    @field_validator("co_occurrence_context")
    @classmethod
    def non_empty_context(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("co_occurrence_context must not be blank.")
        return v


class RelationshipEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    source: str = Field(description="Which provider or system produced this evidence.")
    from_canonical_id: CanonicalID = Field(
        description="The canonical person this evidence is about (source)."
    )
    to_canonical_id: CanonicalID = Field(
        description="The canonical person this evidence points to (target)."
    )
    evidence_type: EvidenceType = Field(description="The type of relationship signal.")
    signal: dict[str, Any] = Field(description="Type-specific signal data (non-empty).")
    confidence: Confidence = Field(
        default=1.0,
        description="Confidence score for this evidence (1.0 = observed fact; lower = inferred).",
    )
    dunbar_layer: int | None = Field(
        default=None, description="Dunbar intimacy tier (5, 15, 50, or 150) from CalendarEngine."
    )
    observed_at: datetime = Field(description="When this evidence was observed.")
    time_range: dict[str, Any] = Field(
        default_factory=dict, description="Optional time range for the evidence window."
    )
    supporting_data: dict[str, Any] = Field(
        default_factory=dict, description="Additional supporting data."
    )

    @field_validator("signal")
    @classmethod
    def signal_non_empty(cls, v: dict[str, Any]) -> dict[str, Any]:
        if not v:
            raise ValueError("signal must not be empty.")
        return v


class PersonObservation(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    canonical_id: CanonicalID | None = Field(
        default=None,
        description="The resolved canonical person identity (None when identity not yet resolved).",
    )
    participant: RawParticipant = Field(description="The raw participant identity observed.")
    observation_type: str = Field(
        description="Type of observation (e.g. 'email_volume', 'response_time')."
    )
    value: Any = Field(description="The observed value (type depends on observation_type).")
    source: str = Field(description="Which provider or system produced this observation.")
    observed_at: datetime = Field(description="When this observation was made.")
