"""Pure (network-free) helpers shared across phone-enrichment providers.

This module deliberately imports no HTTP library so the Tier-0
LocalHeuristicsProvider can use it without pulling in httpx. The HTTP boundary
lives in ``_http.py``, imported only by the paid Tier-3 providers.
"""

from __future__ import annotations

import re

#: Tokens that mark a name as a business rather than a person.
BUSINESS_TOKENS = re.compile(
    r"\b(inc|llc|ltd|corp|co|gmbh|s\.?a\.?|plc|office|service|services|clinic|"
    r"dental|dentist|orthodont\w*|hospital|medical|salon|studio|restaurant|cafe|"
    r"bank|insurance|realty|law|legal|dr|electricista|plomero)\b",
    re.IGNORECASE,
)


def looks_like_business(name: str) -> bool:
    """Return True if ``name`` contains a business-type token."""
    return bool(BUSINESS_TOKENS.search(name))


def title_case_if_caps(name: str) -> str:
    """Title-case an ALL-CAPS name; leave mixed-case names unchanged."""
    stripped = name.strip()
    if stripped and stripped == stripped.upper():
        return stripped.title()
    return stripped


def is_us_number(number: str) -> bool:
    """Return True if ``number`` is a US/North-American (+1) E.164 number."""
    import phonenumbers

    try:
        parsed = phonenumbers.parse(number, "US")
    except phonenumbers.NumberParseException:
        return False
    return phonenumbers.region_code_for_number(parsed) == "US"
