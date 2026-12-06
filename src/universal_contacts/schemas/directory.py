"""Directory-card contracts — Contacts as a directory, never a population source.

`first-run-critical-path` (interaction-anchored-person-activation): the address book is a
LOOKUP SPACE, not a People factory. A provider reads every card (deletion truth needs the
complete seen-set) and emits :class:`DirectoryCard` rows to the People engine's raw directory
index — no resolution, no evidence, no model. Canonical People are minted only through
activation: the Me card + owner alias closure, the relation-web seed, an interaction
identifier hitting the index, or an explicit owner pick.

Tier-1 models (frozen/strict): these cross the provider→engine boundary.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from universal_contacts.schemas.identity import IdentifierType


class ActivationProvenance(StrEnum):
    """Why a directory card became a real person (stamped at activation, RZI-001)."""

    interaction = "interaction"
    owner_pick = "owner_pick"
    relation_seed = "relation_seed"


class DirectoryIdentifier(BaseModel):
    """One raw identifier on a directory card (normalization happens at the engine seam)."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    identifier_type: IdentifierType = Field(description="Typed identifier kind.")
    value: str = Field(description="Raw identifier value as the source presented it.")


class DirectoryRelation(BaseModel):
    """One card relation as a TYPED (label, name) pair — the canonical shape.

    The stored JSON columns (labels/names) are storage-boundary projections of these pairs;
    no transformation may carry the two sides separately (first-run-integrity-hardening,
    audit finding 3 / review R6)."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    label: str = Field(description="Normalized relation label (e.g. spouse/child/related).")
    name: str = Field(description="The person name the relation points at.")


class DirectoryCard(BaseModel):
    """One address-book card in the raw directory index — data, not yet a person."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    card_id: str = Field(description="Provider-native card identifier (the seen-set key).")
    source: str = Field(description="Provider name (e.g. apple_contacts).")
    display_name: str = Field(default="", description="Card display name ('' when absent).")
    identifiers: tuple[DirectoryIdentifier, ...] = Field(
        default=(), description="Every identifier on the card (emails, phones, the card id)."
    )
    relations: tuple[DirectoryRelation, ...] = Field(
        default=(),
        description=(
            "Typed (label, name) relation pairs — the canonical shape; used by the "
            "relation-web seed; empty for most cards."
        ),
    )
    is_me: bool = Field(default=False, description="True only for the owner's Me card.")
    content_digest: str = Field(
        description="Digest over the card's identity-bearing content (change detection)."
    )
    observed_at: datetime = Field(description="When this complete read observed the card.")

    @property
    def relation_labels(self) -> tuple[str, ...]:
        """Storage-boundary projection of the typed pairs (never carried separately)."""
        return tuple(r.label for r in self.relations)

    @property
    def relation_names(self) -> tuple[str, ...]:
        """Storage-boundary projection of the typed pairs (never carried separately)."""
        return tuple(r.name for r in self.relations)


class DirectoryUpsertSummary(BaseModel):
    """Aggregate outcome of one directory upsert batch (PII-free, loggable)."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    cards: int = Field(description="Cards upserted (new + changed + unchanged).")
    changed: int = Field(description="Cards whose content digest changed (new included).")
    removed: int = Field(description="Cards removed because the seen-set no longer has them.")
    activated_by_interaction: int = Field(
        default=0,
        description="Cards activated because an identifier matched an existing person.",
    )
