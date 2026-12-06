"""Credential store boundary.

Paid/remote enrichment providers never read credentials themselves: they receive a
:class:`SecretStore` and ask it for a key by name at call time, self-disabling when
the key is absent. The only built-in implementation is :class:`EnvSecretStore`
(``UNIVERSAL_CONTACTS_SECRET_<KEY>`` environment variables). Roselyn's vault /
Keychain / agent-socket custody was intentionally NOT vendored — inject your own
``SecretStore`` for anything stronger.
"""

from __future__ import annotations

import logging
import os
from typing import Protocol, runtime_checkable

logger = logging.getLogger("universal_contacts.secrets")

#: Prefix for environment-backed secrets, e.g. ``UNIVERSAL_CONTACTS_SECRET_TELNYX_API_KEY``.
SECRET_ENV_PREFIX = "UNIVERSAL_CONTACTS_SECRET_"


@runtime_checkable
class SecretStore(Protocol):
    """Read/write credential store."""

    def get(self, key: str) -> str | None:
        """Return secret value or None if not set."""
        ...

    def set(self, key: str, value: str) -> None:
        """Store a secret. No-op in read-only backends."""
        ...

    def delete(self, key: str) -> None:
        """Remove a secret. No-op in read-only backends."""
        ...


class EnvSecretStore:
    """Read-only secret store backed by ``UNIVERSAL_CONTACTS_SECRET_*`` environment variables.

    ``set()`` and ``delete()`` are no-ops.
    """

    def get(self, key: str) -> str | None:
        return os.environ.get(f"{SECRET_ENV_PREFIX}{key.upper()}")

    def set(self, key: str, value: str) -> None:
        logger.debug("EnvSecretStore.set() is a no-op", extra={"key": key})

    def delete(self, key: str) -> None:
        logger.debug("EnvSecretStore.delete() is a no-op", extra={"key": key})


def default_secret_store() -> SecretStore:
    """Return the default secret store (environment variables only)."""
    return EnvSecretStore()
