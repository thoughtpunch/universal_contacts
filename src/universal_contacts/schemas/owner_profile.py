"""Owner profile — durable facts about the person the engine works for."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

FactSource = Literal["auto_detected", "sync_derived", "user_set"]

# Provenance for the owner *identity* row in people.db (distinct from OwnerProfile
# fact sources above). The owner becomes "the owner" ONLY via ``user_confirmed``.
# ``inferred`` / ``inferred_legacy`` rows are unconfirmed and never satisfy the gate.
OwnerSource = Literal["user_confirmed", "inferred", "inferred_legacy"]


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


class OwnerProfile(BaseModel):
    """Durable, auto-populated facts about the owner.

    Stored in owner.db with per-field source tracking (EAV: one row per key with its own
    ``FactSource``). user_set values are never overwritten by auto_detected or sync_derived.

    The owner's human metadata is the structured **contact card** (owner-rich-contact-card): the
    legal name (``given_name`` / ``family_name``) is kept SEPARATELY from the ``nickname``, plus
    ``org``, ``phones``, ``gender_identity``, and ``pronouns``. Each is an owner-profile key with
    its own provenance. ``emails`` reuses ``connected_emails`` and ``location`` is the existing
    coarse field. Assemble the API projection with ``OwnerContactCard.from_profile``.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    timezone: str = "UTC"
    machine_name: str | None = None
    location: str | None = None
    connected_emails: list[str] = []
    # The owner's WORKING-hours window — the canonical day boundary the one after-hours
    # predicate (`universal_contacts.schemas/interaction.is_after_hours`, RZI-014) reads. The onboarding
    # "your day" step edits these — never a second working-hours copy.
    interaction_day_start_hour: int = 8
    interaction_day_end_hour: int = 18

    # ── "Your day" schedule (onboarding-preferences-schedule): each field optional, skippable ──
    # Awake window (briefing-ready-when-you're-up timing); None = not set (defaults apply).
    awake_start_hour: int | None = Field(default=None, ge=0, le=23)
    awake_end_hour: int | None = Field(default=None, ge=0, le=23)
    # Family-time window (a work ping here reads as after-hours for the owner).
    family_start_hour: int | None = Field(default=None, ge=0, le=23)
    family_end_hour: int | None = Field(default=None, ge=0, le=23)
    # Normal work days as `date.weekday()` ints (0=Monday). None = not set: the after-hours
    # predicate applies no weekday rule (exactly the pre-change behavior when skipped).
    work_days: list[int] | None = None

    # ── Owner contact card (owner-rich-contact-card): legal name kept separate from nickname ──
    # The card IS the store of record for the owner's name. The retired flat fields
    # (``display_name`` / ``preferred_name``) were migrated into the card once
    # (``_migrate_owner_db``) and no reader or writer targets them anymore.
    given_name: str | None = None
    family_name: str | None = None
    nickname: str | None = None  # what the owner goes by — kept separate from the legal name
    org: str | None = None
    phones: list[str] = Field(default_factory=list)
    # Offered, NEVER assumed (never inferred from a name); empty = "prefer not to say".
    gender_identity: str | None = None
    pronouns: str | None = None

    @computed_field(return_type=str | None)  # type: ignore[prop-decorator]
    @property
    def display_name(self) -> str | None:
        """The owner-facing name, DERIVED from the card — never stored (owner-rich-contact-card).

        Prefers the ``nickname`` the owner goes by, then the given(+family) legal name. ``None``
        until the card carries a name (callers fall back to the people.db owner record).
        """
        if self.nickname:
            return self.nickname
        if self.given_name:
            if self.family_name:
                return f"{self.given_name} {self.family_name}".strip()
            return self.given_name
        return None


class OwnerContactCard(BaseModel):
    """The owner's structured human metadata (owner-rich-contact-card) — an OwnerProfile projection.

    LLM-proposed then owner-confirmed (RZI-005 perception → RZI-003 confirmation). The legal name
    (given/family) is kept separate from the nickname; pronouns/gender are offered, never assumed;
    location is a transparent soft guess with stated uses. No PII literal ever in source
    (Zero-Order) — every field is derived from the owner's own synced data at runtime.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    given_name: str | None = None
    family_name: str | None = None
    nickname: str | None = None
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    org: str | None = None
    gender_identity: str | None = None
    pronouns: str | None = None
    location: str | None = None

    @classmethod
    def from_profile(cls, profile: OwnerProfile) -> OwnerContactCard:
        """Assemble the contact card from a stored ``OwnerProfile`` (emails=connected_emails)."""
        return cls(
            given_name=profile.given_name,
            family_name=profile.family_name,
            nickname=profile.nickname,
            emails=list(profile.connected_emails),
            phones=list(profile.phones),
            org=profile.org,
            gender_identity=profile.gender_identity,
            pronouns=profile.pronouns,
            location=profile.location,
        )


class OwnerNameProposal(BaseModel):
    """A CANDIDATE structured name split for the owner to CONFIRM — never written directly.

    Produced by the confirm-step name proposal (LLM perception over the owner's own linked
    sources, RZI-005, or the deterministic no-LLM fallback from the strongest linked record).
    It pre-fills the confirm prompt ("I think you're Alice Example, but you go by Alex —
    right?"); only the owner's confirmation writes the card (RZI-003).
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    given_name: str | None = None
    family_name: str | None = None
    nickname: str | None = None
    # How the candidate was produced: "llm" (perception pass), "deterministic" (fallback), or
    # "owner_confirmed" (a user_set card fact overlaid the proposal — owner truth wins).
    method: Literal["llm", "deterministic", "owner_confirmed"] = "deterministic"
