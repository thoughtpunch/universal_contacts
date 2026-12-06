"""The single canonical phone → E.164 normalizer (RZI-014; gate E029).

``normalize_phone_e164`` is the **one** home for turning a raw phone string
into an E.164 key. ``universal-contacts`` ``normalize()`` AND every provider/engine
E.164-formatting site call it, so the **stored** key equals the **emitted**
key — the divergence (a hand-rolled regex vs ``phonenumbers``) that split one
number across two ``phone_e164`` keys can no longer happen.

It is ``phonenumbers``-backed and returns ``None`` when the input cannot be
parsed as a *possible* number. It does NOT fall back to a hand-rolled regex,
because the regex producing a *different* key is exactly the bug.
"""

from __future__ import annotations

import phonenumbers

from universal_contacts.schemas.errors import ConfigError

__all__ = ["normalize_phone_e164"]


def normalize_phone_e164(raw: str, *, default_region: str = "US") -> str | None:
    """Return the E.164 form of ``raw``, or ``None`` when it is not a phone number.

    ``phonenumbers``-backed: parse with ``default_region``, require
    ``is_possible_number``, format as E.164. Used by storage AND every provider
    so the stored key equals the emitted key. There is no regex fallback — an
    unparseable/non-phone input returns ``None`` and the caller decides how to
    type the value (it is never coerced into a guessed E.164 key).

    The bar is ``is_possible_number``, NOT ``is_valid_number``: a normalizer
    whose job is to produce a stable matching key must not *drop* a real number
    just because a region's ``phonenumbers`` metadata is incomplete (that would
    silently lose a contact). ``is_possible_number`` still rejects non-phones —
    3-6 digit service short codes and clearly-malformed strings are not
    "possible", so they correctly stay ``None`` and are typed elsewhere
    (``infer_identifier_type``). This also matches the permissiveness the
    pre-consolidation storage/extraction paths already had.
    """
    try:
        parsed = phonenumbers.parse(raw, default_region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(parsed):
        return None
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def validate_phone_region(region: str) -> str:
    """Validate and canonicalize a configured libphonenumber region."""
    region = region.strip().upper()
    if region not in phonenumbers.SUPPORTED_REGIONS:
        raise ConfigError(
            "Invalid phone region. Use a two-letter region such as US or CR.",
            details={"step": "phone_region", "user_action": "Set a supported region."},
        )
    return region
