"""Free WhatsApp-local name providers for phone enrichment."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from universal_contacts.providers.phone_enrichment._common import BUSINESS_TOKENS
from universal_contacts.schemas.db import ReaderTrace, connect_readonly
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType

#: Direct source-DB read declarations (RZI-012 traceability; enforced by E032).
READER_TRACES: dict[str, ReaderTrace] = {
    "whatsapp_name_enrichment": ReaderTrace(
        read_model_owner="universal-contacts phone-enrichment (WhatsApp pushname/group-member names)",
        read_shape="one display-name row per queried phone JID (pushname or contact name)",
        inclusion_predicate=(
            "single-identifier lookups for non-owner phone identities under enrichment; "
            "no feed of source rows is surfaced"
        ),
        degraded_state="missing/unreadable WA DB returns None (no enrichment), never a fake name",
    ),
}


def _phone_jid_candidates(number: str) -> list[str]:
    # E.164 via the single canonical normalizer (RZI-014/E029) so JID lookups key identically.
    e164 = normalize_phone_e164(number)
    if e164 is None:
        return []
    digits = e164.removeprefix("+")
    return [f"{digits}@s.whatsapp.net", digits]


def _entity_for_name(name: str) -> PhoneEntityType:
    return PhoneEntityType.business if BUSINESS_TOKENS.search(name) else PhoneEntityType.person


def _result(
    *,
    number: str,
    display_name: str,
    name_source: str,
    provider_name: str,
    confidence: float,
    now: datetime,
) -> EnrichmentResult:
    entity = _entity_for_name(display_name)
    return EnrichmentResult(
        normalized_number=number,
        entity_type=entity,
        category="" if entity is PhoneEntityType.business else "personal",
        display_name=display_name,
        confidence=confidence,
        evidence=[f"{name_source}: {display_name}"],
        providers_used=[provider_name],
        provisional=True,
        name_source=name_source,
        enriched_at=now,
    )


class WhatsAppPushNameProvider:
    """Reads WhatsApp push names from the local macOS WhatsApp database."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="whatsapp_push_name",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.LOCAL_FILE,
        reads="WhatsApp local ZWAPROFILEPUSHNAME table",
        emits=["EnrichmentResult"],
        requires=["WhatsApp local database readable with Full Disk Access"],
        self_identity_source="n/a — enrichment only runs for non-owner phone identities",
    )

    def __init__(self, db_path: Path | str | None) -> None:
        self._db_path = Path(db_path) if db_path is not None else None

    def enrich(
        self,
        number: str,
        context_messages: list[str],
        now: datetime,
    ) -> EnrichmentResult | None:
        del context_messages
        if self._db_path is None or not self._db_path.exists():
            return None
        candidates = _phone_jid_candidates(number)
        if not candidates:
            return None
        placeholders = ",".join("?" for _ in candidates)
        try:
            with connect_readonly(self._db_path) as conn:
                row = conn.execute(
                    f"""
                    SELECT ZPUSHNAME AS push_name
                    FROM ZWAPROFILEPUSHNAME
                    WHERE ZJID IN ({placeholders})
                      AND ZPUSHNAME IS NOT NULL
                      AND ZPUSHNAME != ''
                    ORDER BY Z_PK DESC
                    LIMIT 1
                    """,
                    tuple(candidates),
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        name = str(row["push_name"] or "").lstrip("~").strip()
        if not name:
            return None
        return _result(
            number=number,
            display_name=name,
            name_source="whatsapp_pushname",
            provider_name=type(self).__name__,
            confidence=0.42,
            now=now,
        )


class GroupMemberNameProvider:
    """Reads WhatsApp group-member contact names from the local database."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="whatsapp_group_member_name",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.LOCAL_FILE,
        reads="WhatsApp local ZWAGROUPMEMBER table",
        emits=["EnrichmentResult"],
        requires=["WhatsApp local database readable with Full Disk Access"],
        self_identity_source="n/a — enrichment only runs for non-owner phone identities",
    )

    def __init__(self, db_path: Path | str | None) -> None:
        self._db_path = Path(db_path) if db_path is not None else None

    def enrich(
        self,
        number: str,
        context_messages: list[str],
        now: datetime,
    ) -> EnrichmentResult | None:
        del context_messages
        if self._db_path is None or not self._db_path.exists():
            return None
        candidates = _phone_jid_candidates(number)
        if not candidates:
            return None
        placeholders = ",".join("?" for _ in candidates)
        try:
            with connect_readonly(self._db_path) as conn:
                row = conn.execute(
                    f"""
                    SELECT ZCONTACTNAME AS contact_name, ZFIRSTNAME AS first_name
                    FROM ZWAGROUPMEMBER
                    WHERE ZMEMBERJID IN ({placeholders})
                    ORDER BY Z_PK DESC
                    LIMIT 1
                    """,
                    tuple(candidates),
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        name = str(row["contact_name"] or row["first_name"] or "").strip()
        if not name:
            return None
        return _result(
            number=number,
            display_name=name,
            name_source="whatsapp_group_member",
            provider_name=type(self).__name__,
            confidence=0.45,
            now=now,
        )
