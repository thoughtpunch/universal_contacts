"""Entity-kind classification — is this canonical entity a person, or an org/service?

Deterministic, identifier-first heuristics (pre-launch-daily-report-trust): a correspondent
whose identity is an automated service (role mailbox, no-reply sender, SMS shortcode) or an
organization (corporate-suffixed name) carries that facet as its primary classification and
is excluded by default from person-relationship surfaces. An owner assertion always wins over
this classifier and is applied outside it (see ``PeopleEngine.reclassify_entity_kinds``).

Generic wordlists only — no real company, domain, or person tokens (Zero-Order rule).
"""

from __future__ import annotations

import re

from universal_contacts.schemas.identity import EntityKind, IdentifierType, RawIdentifier
from universal_contacts.schemas.name_utils import is_role_address

# Local-part substrings that mark an automated/service mailbox even when the exact local
# part is not a role address ("noreply+tag", "orders-notification", "mailer-daemon@…",
# "Fidelity.Alerts@…"). Each is a near-certain automated-sender marker — a human mailbox is
# not named "…alerts…"/"…noreply…".
_SERVICE_LOCAL_SUBSTRINGS: tuple[str, ...] = (
    "noreply",
    "no-reply",
    "no_reply",
    "donotreply",
    "do-not-reply",
    "notification",
    "notifications",
    "mailer-daemon",
    "autoreply",
    "auto-reply",
    "auto-confirm",
    "bounce",
    "alerts",
    "e-receipt",
    "statements",
)

# Name tokens that mark an organization — restricted to UNAMBIGUOUS corporate/legal suffixes
# only (matched on whole lowercase words). Common nouns like "bank"/"company"/"university"/
# "investments" were removed: a whole-word match on those is NOT near-certain (a nickname or
# surname — "Grandma Bank", "Dave University" — would be silently hidden from the warmth
# surface), which violates this file's own "every rule must be near-certain" contract. An
# organization that is not caught by a legal suffix here is caught by its automated mailbox
# (e.g. a bank's "…alerts@" / "no-reply@" sender) or left as a person for the owner to
# reclassify — never a real person silently dropped.
_ORG_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "inc",
        "llc",
        "ltd",
        "llp",
        "plc",
        "gmbh",
        "corp",
        "corporation",
        "incorporated",
    }
)

# Identifier types only real people carry — any of these present means "not automated"
# for the phone-shortcode check (mirrors the universal-contacts CLI display heuristic).
_REAL_PERSON_IDENTIFIER_TYPES: frozenset[IdentifierType] = frozenset(
    {
        IdentifierType.email,
        IdentifierType.slack_uid,
        IdentifierType.slack_email,
        IdentifierType.github_handle,
        IdentifierType.linkedin_url,
        IdentifierType.apple_contact_id,
    }
)

_NAME_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _email_local(value: str) -> str:
    return value.rsplit("@", 1)[0].strip().lower() if "@" in value else value.strip().lower()


def _is_service_email(value: str) -> bool:
    local = _email_local(value)
    if is_role_address(local):
        return True
    return any(marker in local for marker in _SERVICE_LOCAL_SUBSTRINGS)


def _is_shortcode_phone(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 0 < len(digits) <= 6


def classify_entity_kind(preferred_name: str, identifiers: list[RawIdentifier]) -> EntityKind:
    """Classify one canonical entity as person / organization / service.

    Identifier signals first (a no-reply mailbox or SMS shortcode is definitive), then the
    conservative org-name token check. Defaults to ``person`` — misclassifying a person as a
    service hides a real relationship, so every rule here must be near-certain.
    """
    email_types = {IdentifierType.email, IdentifierType.slack_email, IdentifierType.zoom_email}
    emails = [i.value for i in identifiers if i.identifier_type in email_types]
    calendar_emails = [
        i.value for i in identifiers if i.identifier_type is IdentifierType.calendar_email
    ]

    # Service: any explicit shortcode identifier, or every email is an automated mailbox.
    if any(i.identifier_type is IdentifierType.service_shortcode for i in identifiers):
        return EntityKind.service
    if emails and all(_is_service_email(v) for v in emails):
        return EntityKind.service
    if not emails and calendar_emails and all(_is_service_email(v) for v in calendar_emails):
        return EntityKind.service

    # Service: phone/handle-only identity where every number is a shortcode (automated SMS
    # sender) — but never when a real-person identifier type is present.
    has_real_person_type = any(
        i.identifier_type in _REAL_PERSON_IDENTIFIER_TYPES for i in identifiers
    )
    phone_types = {
        IdentifierType.phone_e164,
        IdentifierType.whatsapp_phone,
        IdentifierType.imessage_handle,
        IdentifierType.imessage_id,
    }
    phones = [i.value for i in identifiers if i.identifier_type in phone_types]
    if phones and not has_real_person_type and all(_is_shortcode_phone(v) for v in phones):
        return EntityKind.service

    # Organization: conservative whole-word name-token match.
    tokens = set(_NAME_TOKEN_RE.findall(preferred_name.lower()))
    if tokens & _ORG_NAME_TOKENS:
        return EntityKind.organization

    return EntityKind.person
