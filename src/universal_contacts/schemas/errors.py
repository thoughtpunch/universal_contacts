"""Typed errors raised by the contact engine and its adapters.

All errors extend UniversalContactsError. Engines and providers
raise specific subclasses — never bare Exception, ValueError, or RuntimeError.
"""

from __future__ import annotations

import re
from typing import Any


def _class_name_to_screaming_snake(name: str) -> str:
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z\d])([A-Z])", r"\1_\2", s)
    return s.upper()


class UniversalContactsError(Exception):
    """Base error for all universal_contacts errors."""

    code: str = ""
    details: dict[str, Any]

    def __init__(self, *args: Any, details: dict[str, Any] | None = None) -> None:
        super().__init__(*args)
        self.details = details or {}
        if not self.__class__.__dict__.get("code"):
            self.__class__.code = _class_name_to_screaming_snake(type(self).__name__)

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": type(self).__name__,
            "code": self.code,
            "message": str(self),
            "details": self.details,
        }


# Provider errors
class ProviderError(UniversalContactsError):
    """A data provider encountered an error."""


class ProviderUnavailableError(ProviderError):
    """The external data source is unreachable or offline."""

    code = "PROVIDER_UNAVAILABLE"


class ProviderAuthError(ProviderError):
    """Authentication with the data source failed."""

    code = "PROVIDER_AUTH"


# Resolution errors
class ResolutionError(UniversalContactsError):
    """An identity resolution operation failed."""


class AmbiguousMergeError(ResolutionError):
    """Multiple candidate merges are plausible and cannot be auto-resolved."""

    code = "AMBIGUOUS_MERGE"


# Engine errors
class EngineError(UniversalContactsError):
    """An engine encountered an error."""


class EngineNotReadyError(EngineError):
    """The engine has not been initialized or migrated."""

    code = "ENGINE_NOT_READY"


class OwnerNotSetError(EngineError):
    """The owner canonical ID is required but has not been stamped in people.db.

    Run `universal-contacts sync` to detect your identity as the owner, or
    run `universal-contacts set-owner <canonical_id>` to set it manually.
    """

    code = "OWNER_NOT_SET"


class OwnerNotConfirmedError(EngineError):
    """An owner-scoped operation ran without a user-confirmed owner.

    The owner is the singular root identity (RZI-003) and MUST be established by
    explicit user confirmation — never by inference. A "confirmed owner" is
    ``is_owner = 1 AND owner_source = 'user_confirmed'``. An inferred-but-unconfirmed
    owner row (e.g. ``inferred_legacy``) does NOT satisfy this gate.

    Owner-scoped runs (sync / derive / perceive / project / brief / calendar / chat /
    query, and owner-scoped CLI commands) halt fail-closed with this error until the
    user confirms. The daemon still starts in activation-only mode so the user can
    confirm via ``universal-contacts set-owner <id> --confirm`` / ``universal-contacts set-owner <id> --confirm``.
    """

    code = "OWNER_NOT_CONFIRMED"


# Configuration errors
class ConfigError(UniversalContactsError):
    """A configuration value is invalid or missing."""

    code = "CONFIG_ERROR"


# Storage errors
class StorageError(UniversalContactsError):
    """A storage operation failed."""

    code = "STORAGE_ERROR"


class TimestampError(UniversalContactsError):
    """A timestamp could not be produced in the canonical UTC ISO-8601 form.

    Raised by ``universal_contacts.schemas.timestamps.iso_utc`` when handed a timezone-naive
    datetime — the contract forbids silently interpreting it as local time, since
    that would make cross-DB string comparison and replay ambiguous.
    """

    code = "TIMESTAMP_ERROR"
