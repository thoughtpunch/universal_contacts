"""Family Sharing reader — reads macOS Family Sharing participants at bootstrap time.

Two sources tried in order:
  1. ~/Library/Accounts/Accounts4.sqlite — preferred (ZFAMILYMEMBER table)
  2. defaults export com.apple.icloud.fmfd — fallback plist

Role → inferred_relation mapping:
  organizer          → spouse_or_partner (confidence 0.80)
  parent_guardian    → parent           (confidence 0.85)
  member + age < 18  → child            (confidence 0.90)
  member + age >= 18 → unknown          (confidence 0.40)
  member + no age    → unknown          (confidence 0.30)

Self/you entry is excluded. Returns [] on any failure (never raises).
"""

from __future__ import annotations

import logging
import plistlib
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

from universal_contacts.schemas.db import ReaderTrace, readonly_uri, set_query_only

logger = logging.getLogger("universal_contacts.bootstrap.family_sharing")

#: Direct source-DB read declarations (RZI-012 traceability; enforced by E032).
READER_TRACES: dict[str, ReaderTrace] = {
    "family_sharing_bootstrap": ReaderTrace(
        read_model_owner="universal-contacts bootstrap (macOS Family Sharing participants)",
        read_shape="ZFAMILYMEMBER name/role/age rows (non-self) from the Accounts store",
        inclusion_predicate=(
            "Tier 1 read of the owner's own Accounts database; only family-sharing "
            "participant identities are extracted, as owner-relation candidates"
        ),
        degraded_state=(
            "missing DB/table returns None and falls through to the FMFD plist, then an "
            "explicit family_sharing_unavailable log — never a fabricated family"
        ),
    ),
}

_ACCOUNTS_DB = Path.home() / "Library" / "Accounts" / "Accounts4.sqlite"

_ROLE_TO_RELATION: dict[str, str] = {
    "organizer": "spouse_or_partner",
    "parent_guardian": "parent",
    "parentguardian": "parent",
    "parent/guardian": "parent",
}

_RELATION_CONFIDENCE: dict[str, float] = {
    "spouse_or_partner": 0.80,
    "parent": 0.85,
    "child": 0.90,
    "unknown": 0.30,
}


@dataclass
class FamilySharingParticipant:
    name: str
    role: str | None
    age: int | None
    inferred_relation: str
    confidence: float


def _normalize_role(role: str | None) -> str | None:
    if not role:
        return None
    return role.lower().replace(" ", "_").replace("/", "_").replace("-", "")


def _infer_relation(role: str | None, age: int | None) -> tuple[str, float]:
    norm = _normalize_role(role)
    if norm:
        for key, rel in _ROLE_TO_RELATION.items():
            if norm == key or norm.startswith(key):
                return rel, _RELATION_CONFIDENCE[rel]
    if age is not None and age < 18:
        return "child", 0.90
    if age is not None and age >= 18:
        return "unknown", 0.40
    return "unknown", 0.30


class FamilySharingReader:
    """Reads Family Sharing participants from macOS local data sources."""

    def read(self) -> list[FamilySharingParticipant]:
        """Return Family Sharing participants (excluding self). Never raises."""
        try:
            result = self._read_from_accounts_db()
            if result is not None:
                return result
        except Exception:
            logger.debug("family_sharing_accounts_db_failed", exc_info=True)

        try:
            result = self._read_from_fmfd_plist()
            if result is not None:
                return result
        except Exception:
            logger.debug("family_sharing_fmfd_failed", exc_info=True)

        logger.info("family_sharing_unavailable")
        return []

    def _read_from_accounts_db(self) -> list[FamilySharingParticipant] | None:
        if not _ACCOUNTS_DB.exists():
            return None
        conn = sqlite3.connect(readonly_uri(_ACCOUNTS_DB), uri=True, timeout=3)
        set_query_only(conn)
        conn.row_factory = sqlite3.Row
        try:
            try:
                rows = conn.execute(
                    """
                    SELECT ZFULLNAME, ZROLE, ZAGE, ZISSELF
                    FROM ZFAMILYMEMBER
                    WHERE ZISSELF = 0 OR ZISSELF IS NULL
                    ORDER BY ZFULLNAME
                    """,
                ).fetchall()
            except sqlite3.OperationalError:
                return None
            if not rows:
                return None
            participants: list[FamilySharingParticipant] = []
            for row in rows:
                name = str(row["ZFULLNAME"] or "").strip()
                if not name:
                    continue
                role = str(row["ZROLE"] or "").strip() or None
                age_raw = row["ZAGE"]
                age = int(age_raw) if age_raw is not None else None
                rel, conf = _infer_relation(role, age)
                participants.append(
                    FamilySharingParticipant(
                        name=name,
                        role=role,
                        age=age,
                        inferred_relation=rel,
                        confidence=conf,
                    )
                )
            return participants if participants else None
        finally:
            conn.close()

    def _read_from_fmfd_plist(self) -> list[FamilySharingParticipant] | None:
        result = subprocess.run(
            ["defaults", "export", "com.apple.icloud.fmfd", "-"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0 or not result.stdout:
            return None
        data = plistlib.loads(result.stdout)
        family_members = data.get("FamilyMembers") or []
        if not family_members:
            return None

        participants: list[FamilySharingParticipant] = []
        for member in family_members:
            if not isinstance(member, dict):
                continue
            is_self = bool(
                member.get("isMe") or member.get("isSelf") or member.get("isCurrentUser")
            )
            if is_self:
                continue
            full_name = (
                member.get("fullName")
                or f"{member.get('firstName', '')} {member.get('lastName', '')}".strip()
            )
            if not full_name:
                continue
            role: str | None = member.get("role") or member.get("familyRole") or None
            age_raw = member.get("age") or member.get("ageClassification")
            age: int | None = None
            if isinstance(age_raw, int):
                age = age_raw
            elif isinstance(age_raw, str) and age_raw.isdigit():
                age = int(age_raw)
            rel, conf = _infer_relation(role, age)
            participants.append(
                FamilySharingParticipant(
                    name=full_name,
                    role=role,
                    age=age,
                    inferred_relation=rel,
                    confidence=conf,
                )
            )
        return participants if participants else None


# Backwards-compatible alias
FamilyMember = FamilySharingParticipant


def read_family_sharing() -> list[FamilySharingParticipant]:
    """Standalone convenience wrapper for backwards compatibility."""
    return FamilySharingReader().read()
