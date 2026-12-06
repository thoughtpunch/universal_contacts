"""Identity vocabulary: identifier types, raw identifiers, and person summaries."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from universal_contacts.schemas.evidence import IdentitySignal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.types import Confidence


class IdentifierType(StrEnum):
    email = "email"
    phone_e164 = "phone_e164"
    slack_uid = "slack_uid"
    slack_email = "slack_email"
    github_handle = "github_handle"
    apple_contact_id = "apple_contact_id"
    whatsapp_phone = "whatsapp_phone"
    whatsapp_user_jid = "whatsapp_user_jid"
    # WhatsApp privacy JID (e.g. "<id>@lid") — a stable per-account handle that is
    # NOT a phone number. Phone-based JIDs ("<digits>@s.whatsapp.net") normalize to
    # phone_e164 instead so they auto-link to iMessage/Contacts.
    whatsapp_jid = "whatsapp_jid"
    imessage_id = "imessage_id"
    teams_uid = "teams_uid"
    notion_uid = "notion_uid"
    zoom_email = "zoom_email"
    calendar_email = "calendar_email"
    owner_self = "owner_self"
    # Definitive social platform identifiers
    linkedin_url = "linkedin_url"  # https://www.linkedin.com/in/username
    facebook_url = "facebook_url"  # https://www.facebook.com/username
    twitter_handle = "twitter_handle"  # username without @
    instagram_handle = "instagram_handle"  # username without @
    # iMessage handle (Apple service IDs not resolvable as phone or email)
    imessage_handle = "imessage_handle"
    # Professional / organizational context (from CNContact org fields)
    org = "org"  # organizationName — employer or organization
    job_title = "job_title"  # jobTitle — role/position label
    department = "department"  # departmentName — team or department
    # Generic fallbacks
    url = "url"
    service_shortcode = "service_shortcode"
    system = "system"


# Merge tier classification: HARD keys trigger a merge on exact match alone;
# SOFT keys contribute to a confidence score but cannot merge unilaterally.
# This dict is exhaustive — every IdentifierType member must appear.
MERGE_TIER: dict[IdentifierType, Literal["hard", "soft"]] = {
    IdentifierType.email: "hard",
    IdentifierType.phone_e164: "hard",
    IdentifierType.slack_uid: "hard",
    IdentifierType.slack_email: "hard",
    IdentifierType.github_handle: "hard",
    IdentifierType.apple_contact_id: "hard",
    IdentifierType.whatsapp_phone: "hard",
    IdentifierType.whatsapp_user_jid: "hard",
    IdentifierType.whatsapp_jid: "hard",
    IdentifierType.imessage_id: "hard",
    IdentifierType.teams_uid: "hard",
    IdentifierType.notion_uid: "hard",
    IdentifierType.zoom_email: "hard",
    IdentifierType.calendar_email: "hard",
    IdentifierType.owner_self: "soft",
    IdentifierType.linkedin_url: "hard",
    IdentifierType.facebook_url: "hard",
    IdentifierType.twitter_handle: "hard",
    IdentifierType.instagram_handle: "hard",
    IdentifierType.imessage_handle: "soft",
    IdentifierType.url: "soft",
    IdentifierType.service_shortcode: "soft",
    IdentifierType.system: "soft",
    IdentifierType.org: "soft",
    IdentifierType.job_title: "soft",
    IdentifierType.department: "soft",
}

_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")
_SERVICE_SHORTCODE_RE = re.compile(r"^\d{3,6}$")

# A raw Slack user/bot id: a "U"/"W"/"B" sigil + 7+ uppercase-alphanumerics (e.g. "U08SD2RDWNS").
# Slack lowercases nothing in real ids, but historical rows have stored lower-case copies, so the
# check is case-insensitive on a token that is otherwise all one case and id-shaped.
_SLACK_UID_NAME_RE = re.compile(r"^[UWB][A-Z0-9]{6,}$", re.IGNORECASE)

# A raw Microsoft AAD/Entra userId: a canonical UUID (e.g. "48d31887-5fad-4d73-a9f5-3c356e68a038").
# A Teams sender/mention whose roster gave no email or display name resolves to only this GUID — the
# Teams equivalent of a bare Slack ``U0…`` stub, held out of counterparties per RZI-018.
_AAD_UID_NAME_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def is_opaque_provider_handle(name: str | None) -> bool:
    """Return True when ``name`` is a raw opaque PROVIDER MACHINE HANDLE (e.g. a Slack ``U0…`` id).

    The narrow detector (RZI-014, RZI-018) for "this person's name is a raw machine handle that
    carries no real identity" — the symptom of a provider that could not resolve a real profile
    (incomplete Slack auth leaving a raw ``U08SD2RDWNS``). Used by the identity-HOLD seam to keep
    such records out of obligation/relationship counterparties + owner-facing surfaces until auth is
    fixed and a re-sync resolves them.

    Deliberately EXCLUDES email/phone-shaped names: a person named by their email or phone is a
    real, contactable, recoverable person (``counterparty_unresolved``), never an opaque handle —
    holding them would drop legitimate counterparties. Empty is NOT a handle (it is just missing).
    """
    if not name:
        return False
    token = name.strip()
    if not token or " " in token:
        return False
    return bool(_SLACK_UID_NAME_RE.match(token) or _AAD_UID_NAME_RE.match(token))


def is_opaque_identity_name(name: str | None) -> bool:
    """Return True when ``name`` is not a real human name but a raw identifier value.

    Broad detector: a raw provider handle (Slack ``U0…``), an email address, a phone number, or an
    empty/missing name. Used by the identity-accretion upgrade + opaque-stub collapse, where it is
    always safe and desirable to upgrade such a name to a real one (or merge a stub named by a raw
    identifier value into the identity that value now belongs to). For the obligation HOLD use the
    narrower :func:`is_opaque_provider_handle` instead — email/phone names are real, held handles
    are not.
    """
    if not name:
        return True
    token = name.strip()
    if not token or " " in token:
        return False
    if _SLACK_UID_NAME_RE.match(token) or _AAD_UID_NAME_RE.match(token):
        return True
    return bool(_E164_RE.match(token) or "@" in token)


class IdentityNameKind(StrEnum):
    display_name = "display_name"
    geo_label = "geo_label"
    candidate = "candidate"


class IdentityName(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        validate_assignment=True,
        revalidate_instances="always",
    )

    value: str = Field(description="Human-readable identity label or candidate name.")
    source: str = Field(description="Provider or inference source that produced this label.")
    confidence: Confidence = Field(description="Confidence in this label for the identity.")
    kind: IdentityNameKind = Field(
        default=IdentityNameKind.display_name,
        description="Whether this is a resolved display name, geo label, or candidate.",
    )

    @field_validator("value", "source")
    @classmethod
    def non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("IdentityName value/source must not be blank.")
        return stripped


class RawIdentifier(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        validate_assignment=True,
        revalidate_instances="always",
    )

    identifier_type: IdentifierType = Field(description="The type/namespace of this identifier.")
    value: str = Field(description="The raw identifier value (e.g. email address, phone number).")
    source: str = Field(description="Which provider or system this identifier was observed in.")
    observed_at: datetime = Field(description="When this identifier was observed.")

    @field_validator("value")
    @classmethod
    def validate_identifier_shape(cls, v: str, info: ValidationInfo) -> str:
        identifier_type = info.data.get("identifier_type")
        if identifier_type == IdentifierType.phone_e164 and not _E164_RE.fullmatch(v):
            raise ValueError("phone_e164 identifiers must be normalized +E.164 numbers.")
        is_shortcode = identifier_type == IdentifierType.service_shortcode
        if is_shortcode and not _SERVICE_SHORTCODE_RE.fullmatch(v):
            raise ValueError("service_shortcode identifiers must be short numeric service codes.")
        is_whatsapp_jid = identifier_type in (
            IdentifierType.whatsapp_user_jid,
            IdentifierType.whatsapp_jid,
        )
        if is_whatsapp_jid and "@" not in v:
            raise ValueError("WhatsApp user JIDs must include their provider suffix.")
        return v


class RawParticipant(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        validate_assignment=True,
        revalidate_instances="always",
    )

    identifiers: list[RawIdentifier] = Field(
        description="One or more identifiers for this participant.",
    )
    role: str | None = Field(
        default=None, description="Optional role label (e.g. 'organizer', 'attendee')."
    )
    display_name: IdentityName | None = Field(
        default=None,
        description="Typed participant display label with provenance and confidence.",
    )

    @field_validator("identifiers")
    @classmethod
    def at_least_one_identifier(cls, v: list[RawIdentifier]) -> list[RawIdentifier]:
        if len(v) < 1:
            raise ValueError("RawParticipant must have at least one identifier.")
        return v


class EntityKind(StrEnum):
    """Primary facet of a canonical entity: a human person, or an org/automated service.

    ``organization``/``service``-faceted entities are excluded by default from
    person-relationship surfaces (temperature/heated/cooled, pulse, nudges) — a bank or a
    calendar bot is never a warming friendship. The owner can reclassify in either
    direction; that assertion is durable through recompute.
    """

    person = "person"
    organization = "organization"
    service = "service"


class PersonSummary(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        validate_assignment=True,
        revalidate_instances="always",
    )

    canonical_id: CanonicalID = Field(description="The resolved canonical person identity.")
    preferred_name: str = Field(description="Display name for this person.")
    identifiers: list[RawIdentifier] = Field(description="All known identifiers for this person.")
    last_seen_at: datetime | None = Field(
        default=None, description="Last time this person was observed."
    )
    notes: str | None = Field(default=None, description="Free-text notes about this person.")
    entity_kind: EntityKind = Field(
        default=EntityKind.person,
        description="Primary facet: person | organization | service (org/service entities "
        "are excluded by default from person-relationship surfaces).",
    )


class ForgetScope(StrEnum):
    """The blast radius of a person-forget (RZI-022).

    ``whole_person`` is the full reversible soft-delete tombstone + identifier-suppression
    cascade. ``this_context`` is the narrow receipt-scoped drop (no tombstone) reserved for the
    product "just this meeting" path. Constrained in code, not DDL.
    """

    whole_person = "whole_person"
    this_context = "this_context"


class ForgetRecord(BaseModel):
    """One forgotten canonical identity — the shared forget/list read-model row (RZI-022).

    The single typed shape deserialized by product Settings, the cockpit `forgotten` route, and
    `the forgotten-person listing` (RZI-008 parity / RZI-012 one read-model). ``label`` is a display-safe
    string (preferred name, else an opaque "Someone from example.com"-style label) — never a raw
    identifier. Aggregate + display-safe only; no PII dump.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    canonical_id: CanonicalID = Field(description="The forgotten canonical person identity.")
    label: str = Field(description="Display-safe label for the forgotten person (never a raw id).")
    forgotten_at: datetime = Field(description="When the owner forgot this person (UTC).")
    reason: str | None = Field(default=None, description="Optional owner-supplied reason.")
    scope: ForgetScope = Field(
        default=ForgetScope.whole_person, description="The forget blast radius."
    )
    rebuild_pending: bool = Field(
        default=False,
        description="True when a derivation rebuild is still draining (RZI-018 honesty).",
    )


class ForgetImpact(BaseModel):
    """Aggregate dry-run impact of a whole-person forget — counts only, never PII (RZI-022).

    Every bucket is a non-negative count; a zero bucket is simply not rendered by the UI. This is
    the ``impact`` payload of the forget dry-run (``confirmed=false``).
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    obligations: int = Field(default=0, ge=0)
    relationships: int = Field(default=0, ge=0)
    days: int = Field(default=0, ge=0)
    conversations: int = Field(default=0, ge=0)
    beliefs: int = Field(default=0, ge=0)
    sources: int = Field(default=0, ge=0)
    degraded_buckets: tuple[str, ...] = Field(
        default=(),
        description=(
            "Buckets whose count could not be computed (the store's counter raised). Surfaced "
            "honestly (RZI-007) as a typed degraded marker — never collapsed into a silent zero."
        ),
    )


def make_owner_identity_signal(
    source: str,
    identifiers: Sequence[RawIdentifier],
    *,
    now: datetime,
    display_name: IdentityName | None = None,
) -> IdentitySignal:
    """Build the owner self-stamp ``IdentitySignal(is_self=True)`` — one canonical home.

    The owner-centric ``is_self=True`` convention (and its
    ``co_occurrence_context=f"{source}: owner"`` context) is a single testable
    contract here rather than a per-provider copy-paste ritual a new provider can
    get subtly wrong (a "silent owner miss"). The factory *builds* the signal; it
    does NOT decide whether to emit — each provider keeps its
    ``if identity_sink is None or not owner: return`` guard at the call site.

    The ``IdentitySignal`` import is function-local: ``IdentitySignal`` lives in
    ``evidence.py``, which imports ``RawIdentifier`` from this module, so a
    module-level import would be circular.
    """
    from universal_contacts.schemas.evidence import IdentitySignal

    return IdentitySignal(
        identifiers=list(identifiers),
        co_occurrence_context=f"{source}: owner",
        display_name=display_name,
        source=source,
        observed_at=now,
        is_self=True,
    )
