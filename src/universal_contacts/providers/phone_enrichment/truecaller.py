"""TruecallerProvider — crowd reputation (spam / name), opt-in only.

Truecaller's model submits the queried number to a crowd database, so this
provider requires explicit user consent AND a vault credential. With consent
False it returns None immediately, before the vault key is ever read. The engine
short-circuits remaining name lookups on a confirmed-spam result.

Official Truecaller API access is limited; when unavailable this ships as a
documented stub that raises NotImplementedError inside the network call.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType
from universal_contacts.schemas.secrets import SecretStore

logger = logging.getLogger("universal_contacts.provider.phone_enrichment.truecaller")

#: Spam scores at/above this mark the number as spam.
_SPAM_THRESHOLD = 0.80


class TruecallerProvider:
    """Crowd-reputation lookup (spam flagging + name), gated on explicit consent."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="truecaller",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.SIMPLE_AUTH,
        reads="crowd-sourced spam score and name via Truecaller (opt-in)",
        emits=["EnrichmentResult"],
        requires=["user consent + TRUECALLER_API_KEY (via the secret store)"],
        self_identity_source="n/a — enrichment only runs for non-owner numbers",
    )

    def __init__(
        self,
        user_consented_to_crowd_lookup: bool,
        secret_store: SecretStore,
    ) -> None:
        self._consented = user_consented_to_crowd_lookup
        self._secrets = secret_store

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        if not self._consented:
            # No consent → no lookup, no network, vault key not even read.
            return None
        key = self._secrets.get("TRUECALLER_API_KEY")
        if not key:
            return None
        payload = self._fetch(number, key)
        if payload is None:
            return None
        spam_score = float(payload.get("spam_score") or 0.0)
        if spam_score >= _SPAM_THRESHOLD:
            return EnrichmentResult(
                normalized_number=number,
                entity_type=PhoneEntityType.spam,
                category="spam",
                display_name=None,
                confidence=0.85,
                evidence=[f"crowd-flagged as spam (score {spam_score:.2f})"],
                providers_used=["TruecallerProvider"],
                provisional=False,
                name_source=None,
                enriched_at=now,
            )
        name = payload.get("name")
        if not name:
            return None
        return EnrichmentResult(
            normalized_number=number,
            entity_type=PhoneEntityType.person,
            category="",
            display_name=str(name),
            confidence=0.70,
            evidence=[f"crowd-sourced name: {name}"],
            providers_used=["TruecallerProvider"],
            provisional=False,
            name_source="truecaller",
            enriched_at=now,
        )

    def _fetch(self, number: str, api_key: str) -> dict[str, Any] | None:
        """Query the Truecaller API.

        Official API access is restricted; this is a documented stub. When a
        usable endpoint becomes available, implement the request here.
        """
        raise NotImplementedError(
            "Truecaller API access is not yet available; implement _fetch when it is."
        )
