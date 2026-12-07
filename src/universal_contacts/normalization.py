"""Identifier normalization for deterministic identity merging.

All identifier values are normalized before storage and lookup.
Normalizing the same value twice produces the same result (idempotent).
"""

from __future__ import annotations

import re

from universal_contacts.schemas.identity import IdentifierType, RawIdentifier
from universal_contacts.schemas.phone import normalize_phone_e164

# Gmail and its alias domain treat dots in the local part and +tags as
# transparent — user+tag@googlemail.com and user@gmail.com
# are the same delivery address.
_GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})

#: Every identifier type that carries an email address. An address is one mailbox whichever
#: system observed it, so the whole family shares ONE normalizer (:func:`normalize_email`).
EMAIL_FAMILY_TYPES: frozenset[IdentifierType] = frozenset(
    {
        IdentifierType.email,
        IdentifierType.slack_email,
        IdentifierType.zoom_email,
        IdentifierType.calendar_email,
    }
)
_EMAIL_FAMILY_VALUES = frozenset(member.value for member in EMAIL_FAMILY_TYPES)


# One "@", a non-empty local part, and a dotted domain with no empty label or whitespace.
_EMAIL_KEY_RE = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")

# Fillers a source writes when it has no value. None of them identifies anyone.
_PLACEHOLDER_KEYS = frozenset(
    {"unknown", "none", "null", "nil", "n/a", "na", "undefined", "-", "?"}
)


def is_usable_key(identifier_type: str, normalized: str) -> bool:
    """Whether a normalized value is fit to be an identity key at all.

    The shared ingest and lookup boundary: a value that fails here is neither looked up nor
    attached, whatever its declared type — a provider that sends ``email="unknown"`` for
    every sender it could not read has not observed one shared mailbox. An email-family key
    must be a well-formed address; every other key must be a real value, not a filler.
    """
    if identifier_type in _EMAIL_FAMILY_VALUES:
        return _EMAIL_KEY_RE.fullmatch(normalized) is not None
    return bool(normalized.strip()) and normalized.strip().lower() not in _PLACEHOLDER_KEYS


def current_key(identifier_type: str, stored_key: str) -> str:
    """A stored normalized key as today's normalizer writes it.

    Append-only audit rows (owner removals, releases, transfers) keep the key that was current
    when they were written. An email-family key recorded by the older lowercase-only rule is
    read back through :func:`normalize_email`, which is idempotent on a key it produced.
    """
    return normalize_email(stored_key) if identifier_type in _EMAIL_FAMILY_VALUES else stored_key


def normalize_email(email: str) -> str:
    """Return the canonical form of an email address.

    For Gmail / googlemail.com:
      - strip whitespace and lowercase the entire address
      - strip +tag suffixes from the local part
      - strip dots from the local part
      - normalize googlemail.com → gmail.com

    For all other domains: lowercase and strip whitespace only.

    This function is pure and idempotent (safe to call twice).
    """
    email = email.strip().lower()
    if "@" not in email:
        return email

    local, domain = email.rsplit("@", 1)

    if domain in _GMAIL_DOMAINS:
        local = local.split("+")[0]  # strip +tag
        local = local.replace(".", "")  # strip dots
        domain = "gmail.com"  # normalize googlemail.com → gmail.com

    return f"{local}@{domain}"


def normalize(identifier: RawIdentifier) -> str:
    """Return the normalized form of an identifier's value.

    The normalized value is used for storage (identifiers.normalized_value)
    and lookup. Two identifiers match if and only if they share the same
    identifier_type and normalized value.
    """
    return normalize_identifier_value(identifier.identifier_type, identifier.value)


def normalize_identifier_value(itype: IdentifierType, value: str) -> str:
    """Normalize an identifier value without requiring an observation."""

    if itype in EMAIL_FAMILY_TYPES:
        return normalize_email(value)

    if itype == IdentifierType.phone_e164:
        # The single canonical normalizer (phonenumbers-backed): storage and every provider
        # use it, so the stored key equals the emitted key (no two-key split). The old
        # hand-rolled regex is removed. When the value cannot be parsed as a valid number,
        # we keep it stripped (deterministic) rather than fabricating a guessed E.164 key.
        return normalize_phone_e164(value) or value.strip()

    if itype in (
        IdentifierType.slack_uid,
        IdentifierType.teams_uid,
        IdentifierType.notion_uid,
        IdentifierType.apple_contact_id,
    ):
        return value.strip()

    if itype in (
        IdentifierType.github_handle,
        IdentifierType.twitter_handle,
        IdentifierType.instagram_handle,
        IdentifierType.url,
        IdentifierType.service_shortcode,
        IdentifierType.system,
        IdentifierType.owner_self,
    ):
        return value.strip().lower().lstrip("@")

    if itype == IdentifierType.linkedin_url:
        # LinkedIn: lowercase, strip trailing slash, strip tracking query params
        v = value.strip().lower()
        v = v.split("?")[0].split("#")[0].rstrip("/")
        return v

    if itype == IdentifierType.facebook_url:
        # Facebook profile.php?id=XXXX — the id= IS the identifier, must preserve it.
        # Strip only non-id query params and fragments.
        v = value.strip().lower()
        v = v.split("#")[0]  # drop fragment
        if "profile.php" in v and "id=" in v:
            # Extract just the id param — it's the canonical identifier
            m = re.search(r"[?&]id=(\d+)", v)
            if m:
                return f"https://www.facebook.com/profile.php?id={m.group(1)}"
        # Vanity URL (facebook.com/username): strip all query params
        return v.split("?")[0].rstrip("/")

    if itype in (
        IdentifierType.imessage_id,
        IdentifierType.imessage_handle,
        IdentifierType.whatsapp_phone,
        IdentifierType.whatsapp_user_jid,
        IdentifierType.whatsapp_jid,
    ):
        return value.strip().lower()

    # Fallback: strip and lowercase
    return value.strip().lower()
