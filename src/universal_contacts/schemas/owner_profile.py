"""Owner candidate — a ranked, unconfirmed guess at the person the engine works for."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class OwnerCandidate(BaseModel):
    """A ranked owner candidate surfaced for explicit user confirmation.

    Produced by ``OwnerGroundTruthBootstrap`` from macOS Tier 0/1 signals (account
    emails, Contacts me-card, etc.). A candidate ONLY pre-fills the confirmation
    choice — it never establishes ground truth. The user confirms one (or an
    explicit identity), which is the only path to becoming the owner.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    display_name: str | None = None
    email: str | None = None
    # Set when the candidate already resolves to an existing people.db person.
    canonical_id: str | None = None
    # Signal origin, e.g. "accounts_db", "mobileme", "git_config", "contacts_me_card".
    source: str
    confidence: float
