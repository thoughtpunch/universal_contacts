"""Canonical identifier type for resolved persons and entities."""

from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class CanonicalID(BaseModel):
    """Immutable, hashable wrapper around a UUID for resolved entity identity."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    value: UUID = Field(description="The underlying UUID for this canonical entity.")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, CanonicalID):
            return self.value == other.value
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.value)

    def __str__(self) -> str:
        return str(self.value)

    @classmethod
    def new(cls) -> CanonicalID:
        """Create a new CanonicalID with a random UUID."""
        return cls(value=uuid4())
