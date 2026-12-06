"""Shared name cleaning, validation, and email-prefix inference utilities.

Used by universal-contacts (engine), mail adapters (name extraction), and any future package
that needs to clean display names or infer names from email addresses.

Public API
----------
FREE_EMAIL_PROVIDERS        frozenset[str] -- mass/free email provider domains
is_free_provider            email -> bool
is_role_address             email/local-part -> bool
clean_display_name          (raw, email) -> str | None
infer_name_from_email       email -> str | None
best_preferred_name         (display_name, email) -> str
"""

from __future__ import annotations

import re

# ── Free email provider blocklist ─────────────────────────────────────────────

FREE_EMAIL_PROVIDERS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "yahoo.com",
        "yahoo.co.uk",
        "yahoo.co.in",
        "yahoo.fr",
        "yahoo.de",
        "yahoo.es",
        "hotmail.com",
        "hotmail.co.uk",
        "hotmail.fr",
        "hotmail.de",
        "hotmail.es",
        "outlook.com",
        "outlook.fr",
        "outlook.de",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "protonmail.com",
        "proton.me",
        "aol.com",
        "gmx.com",
        "gmx.de",
        "gmx.net",
        "mail.com",
        "zoho.com",
        "yandex.com",
        "yandex.ru",
        "fastmail.com",
        "fastmail.fm",
        "googlemail.com",
        "hey.com",
        "tutanota.com",
        "tutanota.de",
        "tuta.io",
        "pm.me",
        "mailfence.com",
        "disroot.org",
        "riseup.net",
        "cock.li",
        "inbox.com",
        "mail.ru",
        "list.ru",
        "bk.ru",
        "inbox.ru",
        "rediffmail.com",
        "sina.com",
        "163.com",
        "126.com",
        "qq.com",
    },
)

# Role addresses -- generic mailbox prefixes that are never person names
_ROLE_ADDRESSES: frozenset[str] = frozenset(
    {
        "info",
        "hello",
        "support",
        "contact",
        "admin",
        "administrator",
        "noreply",
        "no-reply",
        "donotreply",
        "do-not-reply",
        "team",
        "ops",
        "operations",
        "hr",
        "careers",
        "jobs",
        "recruiting",
        "sales",
        "billing",
        "legal",
        "help",
        "service",
        "services",
        "notifications",
        "alerts",
        # Automated meeting tooling (first-run-critical-path: an organizer-only service
        # address must never mint a person identity — PAR-008/ID-016 class).
        "scheduler",
        "scheduling",
        "notetaker",
        "calendar",
        "booking",
        "bookings",
        "meetings",
        "reservations",
        "events",
        "newsletter",
        "news",
        "marketing",
        "press",
        "media",
        "privacy",
        "security",
        "abuse",
        "postmaster",
        "webmaster",
        "mailer-daemon",
        "root",
        "bounce",
        "bounces",
        "reply",
        "everyone",
        "all",
        "staff",
        "company",
        "general",
        "it",
    },
)

# Corruption artifact substrings in display names
_CORRUPTION_SUBSTRINGS: tuple[str, ...] = (
    "display name:",
    "display_name:",
    "displayname:",
)

# Delimiters used in email local-parts to separate name components
_EMAIL_LOCAL_SPLIT_RE = re.compile(r"[.\-_+]")


def is_free_provider(email: str) -> bool:
    """Return True if the email domain is a mass/free email provider."""
    if "@" not in email:
        return False
    domain = email.rsplit("@", 1)[1].lower()
    return domain in FREE_EMAIL_PROVIDERS


def is_role_address(value: str) -> bool:
    """Return True when an email or local-part is a generic role/non-person mailbox."""
    local = value.rsplit("@", 1)[0] if "@" in value else value
    return local.strip().lower() in _ROLE_ADDRESSES


def clean_display_name(raw: str | None, email: str) -> str | None:
    """Return a cleaned display name, or None if the raw value is corrupt/unusable.

    Filters applied (in order):
    - None or empty → None
    - ≤ 2 characters after stripping → None
    - Equals the email (case-insensitive) → None
    - Contains '@' (email address masquerading as a name) → None
    - Contains a known corruption artifact substring → None

    If all filters pass, returns the stripped string.
    """
    if not raw:
        return None
    stripped = raw.strip()
    if not stripped or len(stripped) <= 2:
        return None
    if stripped.lower() == email.lower():
        return None
    if "@" in stripped:
        return None
    # iCal CN= truncation artifact: field ends with a bare apostrophe (cut off at comma)
    if stripped.endswith("'"):
        return None
    # Base64-padding artifact: encoded blobs ('+EAA=') arrive as WhatsApp pushnames /
    # vCard fields; no human name ends with '='.
    if stripped.endswith("="):
        return None
    lower = stripped.lower()
    for artifact in _CORRUPTION_SUBSTRINGS:
        if artifact in lower:
            return None
    return stripped


def infer_name_from_email(email: str) -> str | None:
    """Deterministic email-local-part gate — never fabricates a name from a corpus.

    This helper preserves its public signature for existing callers, but it no
    longer guesses a person's name from the email local-part or any global names
    corpus. A syntactically plausible local-part is NOT evidence of a real name:
    corpus membership produced false first names for opaque handles and dragged a
    heavy names/country dataset into the signed runtime.

    It returns ``None`` in every case except when a caller has already proven the
    local-part is unusable — i.e. it exists only to short-circuit obviously
    non-name addresses. Higher-quality names come from source display names,
    signatures, owner corrections, and the product-wired batch name-candidate pass
    (``lightweight-name-inference-batches``) — never from this synchronous helper.

    Returns ``None`` when:
    1. The value is not an email (no ``@``)
    2. The domain is a free/mass email provider
    3. The first local-part token is a role address
    4. The first local-part token is fewer than 3 characters
    5. Any otherwise-plausible local-part (no corroborated candidate evidence here)
    """
    if "@" not in email:
        return None

    local, domain = email.rsplit("@", 1)
    local = local.lower()
    domain = domain.lower()

    if domain in FREE_EMAIL_PROVIDERS:
        return None

    tokens = [t for t in _EMAIL_LOCAL_SPLIT_RE.split(local) if t]
    if not tokens:
        return None

    first_token = tokens[0]
    if first_token in _ROLE_ADDRESSES:
        return None
    if len(first_token) < 3:
        return None

    # No corpus lookup: a plausible local-part is not corroborated name evidence.
    # Names are improved by display-name/signature evidence or the batch candidate
    # pass, not by this synchronous helper.
    return None


def best_preferred_name(display_name: str | None, email: str) -> str:
    """Return the best available preferred name for a person identified by email.

    Priority:
    1. Cleaned display name (if not corrupt or empty)
    2. Raw email address (honest fallback — no fabricated name)

    This selector never calls a corpus-backed email-prefix inference path, never
    calls an LLM, and never fabricates a display name from local-part syntax. When
    no clean display name exists the email address stands until non-LLM display
    evidence, an owner correction, or a corroborated batch candidate improves it.
    """
    cleaned = clean_display_name(display_name, email)
    if cleaned is not None:
        return cleaned

    return email
