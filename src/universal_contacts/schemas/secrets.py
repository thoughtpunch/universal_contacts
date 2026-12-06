"""Credential store boundary.

Paid/remote enrichment providers never read credentials themselves: they receive a
:class:`SecretStore` and ask it for a key by name at call time, self-disabling when
the key is absent. The only built-in implementation is :class:`EnvSecretStore`
(``UNIVERSAL_CONTACTS_SECRET_<KEY>`` environment variables). Vault and
Keychain / agent-socket custody was intentionally NOT vendored — inject your own
``SecretStore`` for anything stronger.
"""

from __future__ import annotations

import os
from typing import Protocol, runtime_checkable

#: Prefix for environment-backed secrets, e.g. ``UNIVERSAL_CONTACTS_SECRET_TELNYX_API_KEY``.
SECRET_ENV_PREFIX = "UNIVERSAL_CONTACTS_SECRET_"


@runtime_checkable
class SecretStore(Protocol):
    """Credential lookup by key name (providers only ever read)."""

    def get(self, key: str) -> str | None:
        """Return secret value or None if not set."""
        ...


class EnvSecretStore:
    """Read-only secret store backed by ``UNIVERSAL_CONTACTS_SECRET_*`` environment variables."""

    def get(self, key: str) -> str | None:
        return os.environ.get(f"{SECRET_ENV_PREFIX}{key.upper()}")


def default_secret_store() -> SecretStore:
    """Return the default secret store (environment variables only)."""
    return EnvSecretStore()
