"""OwnerGroundTruthBootstrap — multi-signal owner detection and family stub setup.

Runs synchronously inside PeopleEngine.initialize() after schema setup, before
_ready = True. All reads are Tier 0/1 (local, offline, no credentials). Never raises.

The backplane flushes bootstrap family stubs as RelationshipEvidence
after both PeopleEngine and RelationshipEngine are initialized.

Usage (in PeopleEngine.initialize()):
    bootstrap = OwnerGroundTruthBootstrap(
        signal_reader=MacOSSignalReader(),
        family_reader=FamilySharingReader(),
        me_reader=ContactsMeProactiveReader(),
        now=self._get_now(),
    )
    result = bootstrap.run(conn)
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from universal_contacts import storage
from universal_contacts.bootstrap.contacts_me_proactive import MeCardData
from universal_contacts.bootstrap.family_sharing import FamilySharingParticipant
from universal_contacts.bootstrap.signals import HeldOwnerSignal, OwnerSignal, OwnerSignalReader
from universal_contacts.normalization import normalize_email
from universal_contacts.schemas.owner_profile import OwnerCandidate
from universal_contacts.schemas.timestamps import iso_utc

logger = logging.getLogger("universal_contacts.bootstrap")

_SOURCE_FAMILY_SHARING = "family_sharing"
_SOURCE_CONTACTS_ME = "contacts_me_card"


@dataclass
class BootstrapFamilyStub:
    """A family member identified at bootstrap time, stored as a persons stub."""

    canonical_id: str
    name: str
    inferred_relation: str  # spouse_or_partner | child | parent | sibling | unknown
    confidence: float
    source: str  # family_sharing | contacts_me_card


@dataclass
class BootstrapResult:
    # Inference NEVER stamps the owner (explicit-owner-self-identification). It only
    # produces ranked candidates for the user to confirm; owner_stamped stays False.
    owner_stamped: bool = False
    sources_used: list[str] = field(default_factory=list)
    owner_candidate_count: int = 0
    family_stub_count: int = 0
    work_domains: frozenset[str] = field(default_factory=frozenset)


@runtime_checkable
class FamilySharingReadProvider(Protocol):
    def read(self) -> list[FamilySharingParticipant]: ...


@runtime_checkable
class ContactsMeReadProvider(Protocol):
    def read(self) -> MeCardData: ...


class OwnerGroundTruthBootstrap:
    """Bootstrap owner identity and family stubs from macOS Tier 0/1 sources.

    Idempotent: if owner is already stamped, skips owner detection (but still
    creates family stubs in case new family members were added). Running on an
    already-bootstrapped DB is safe and fast.

    After run(), callers can retrieve:
        - get_family_stubs() → list[BootstrapFamilyStub] for backplane flush
        - get_work_domains() → frozenset[str] for OwnerSphereContext seeding
    """

    def __init__(
        self,
        *,
        signal_reader: OwnerSignalReader,
        family_reader: FamilySharingReadProvider,
        me_reader: ContactsMeReadProvider,
        now: datetime,
    ) -> None:
        self._signal_reader = signal_reader
        self._family_reader = family_reader
        self._me_reader = me_reader
        self._now = now.isoformat() if isinstance(now, datetime) else str(now)
        self._family_stubs: list[BootstrapFamilyStub] = []
        self._owner_candidates: list[OwnerCandidate] = []
        self._held_signals: list[HeldOwnerSignal] = []
        self._work_domains: frozenset[str] = frozenset()

    def run(self, conn: sqlite3.Connection) -> BootstrapResult:
        """Detect owner *candidates* and create family stubs. Never stamps the owner.

        Owner identity is established only by explicit user confirmation
        (explicit-owner-self-identification). Inference here yields a ranked candidate
        list for the confirmation choice. Never raises.
        """
        result = BootstrapResult()

        try:
            signals = self._collect_owner_signals()
            # Permission-denied reads held by the reader (RZI-007): drained once per run and
            # surfaced on the owner-confirm payload as the honest "N hidden" aggregate.
            self._held_signals = list(self._signal_reader.drain_held())
            self._work_domains = self._derive_work_domains(signals)
            result.work_domains = self._work_domains
            result.sources_used = [s.source for s in signals]
            self._owner_candidates = self._build_owner_candidates(conn, signals)
            result.owner_candidate_count = len(self._owner_candidates)
        except Exception:
            logger.warning("owner_bootstrap_candidate_detection_failed", exc_info=True)

        try:
            stub_count = self._collect_family_stubs(conn)
            result.family_stub_count = stub_count
        except Exception:
            logger.warning("owner_bootstrap_family_stub_failed", exc_info=True)

        if result.sources_used or result.owner_candidate_count:
            logger.info(
                "owner_bootstrap_complete",
                extra={
                    "sources_used": result.sources_used,
                    "owner_candidate_count": result.owner_candidate_count,
                    "family_stub_count": result.family_stub_count,
                    "work_domains": list(self._work_domains),
                },
            )

        return result

    def get_owner_candidates(self) -> list[OwnerCandidate]:
        """Return ranked owner candidates detected during run() (highest confidence
        first). These pre-fill the confirmation choice; they never establish the owner."""
        return list(self._owner_candidates)

    def get_held_signals(self) -> list[HeldOwnerSignal]:
        """Permission-denied owner-signal reads from the last run() (typed, aggregate-safe)."""
        return list(self._held_signals)

    def get_family_stubs(self) -> list[BootstrapFamilyStub]:
        """Return family stubs created during run(). Call after run()."""
        return list(self._family_stubs)

    def get_work_domains(self) -> frozenset[str]:
        """Return candidate work domains derived from Accounts4.sqlite. Call after run()."""
        return self._work_domains

    # ── Owner candidate detection (no auto-stamp) ─────────────────────────────

    def _build_owner_candidates(
        self,
        conn: sqlite3.Connection,
        signals: list[OwnerSignal],
    ) -> list[OwnerCandidate]:
        """Build a ranked owner-candidate list from OS signals. Stamps nothing.

        Each distinct email becomes a candidate; composite confidence rewards
        agreement across sources (mirrors the prior resolver weighting). Candidates
        already resolvable to a people.db person carry that canonical_id.
        """
        if not signals:
            logger.warning(
                "owner_bootstrap_no_signals",
                extra={"hint": "Sign in to iCloud or configure git user.email"},
            )
            return []

        email_sources: dict[str, list[OwnerSignal]] = {}
        for sig in signals:
            for email in sig.emails:
                email_sources.setdefault(email.strip().lower(), []).append(sig)

        if not email_sources:
            logger.warning(
                "owner_bootstrap_no_email",
                extra={"hint": "No email found in any OS signal"},
            )
            return []

        fallback_name = self._best_name(signals)
        candidates: list[OwnerCandidate] = []
        for norm_email, agreeing in email_sources.items():
            base_conf = max(s.confidence for s in agreeing)
            composite = min(1.0, base_conf + 0.05 * (len(agreeing) - 1))
            best_sig = max(agreeing, key=lambda s: s.confidence)
            original_email = next(
                (e for s in agreeing for e in s.emails if e.strip().lower() == norm_email),
                norm_email,
            )
            canonical_id = storage.lookup_identifier(
                conn, "email", normalize_email(norm_email), as_of=iso_utc(datetime.fromisoformat(self._now))
            )
            candidates.append(
                OwnerCandidate(
                    display_name=best_sig.name or fallback_name,
                    email=original_email,
                    canonical_id=canonical_id,
                    source=best_sig.source,
                    confidence=composite,
                )
            )

        candidates.sort(key=lambda c: c.confidence, reverse=True)
        return candidates

    @staticmethod
    def _best_name(signals: list[OwnerSignal]) -> str | None:
        """Longest non-empty name across signals (a reasonable display default)."""
        best_name: str | None = None
        for sig in signals:
            if sig.name and (best_name is None or len(sig.name) > len(best_name)):
                best_name = sig.name
        return best_name

    def _collect_owner_signals(self) -> list[OwnerSignal]:
        """Call all signal reader methods, return non-None results.

        The OS-account signals run first; their emails then SEED the Contacts co-membership reader,
        which expands to every same-card email (the owner's full identity graph) — so onboarding can
        surface all disparate identities for one-shot merge/link into the durable owner.
        """
        candidates: list[OwnerSignal | None] = [
            self._signal_reader.read_accounts_db(),
            self._signal_reader.read_mobileme_accounts(),
            self._signal_reader.read_id_fullname(),
            self._signal_reader.read_git_config(),
            self._signal_reader.read_computer_name(),
            self._signal_reader.read_ssh_key_comments(),
            self._signal_reader.read_dscl_realname(),
        ]
        base = [s for s in candidates if s is not None]
        seed_emails = sorted({e.strip() for s in base for e in s.emails if e.strip()})
        if seed_emails:
            contacts_signal = self._signal_reader.read_contacts_me(seed_emails)
            if contacts_signal is not None:
                base.append(contacts_signal)
        return base

    @staticmethod
    def _derive_work_domains(signals: list[OwnerSignal]) -> frozenset[str]:
        """Extract candidate work domains from accounts_db signal's work_domains field."""
        domains: set[str] = set()
        for sig in signals:
            if sig.source == "accounts_db":
                domains.update(sig.work_domains)
        return frozenset(domains)

    # ── Family stub creation ──────────────────────────────────────────────────

    def _collect_family_stubs(self, conn: sqlite3.Connection) -> int:
        """Read Family Sharing + Me card, create persons stubs. Returns count."""
        candidates: list[dict[str, Any]] = []

        fs_participants = self._family_reader.read()
        for p in fs_participants:
            candidates.append(
                {
                    "name": p.name,
                    "inferred_relation": p.inferred_relation,
                    "source": _SOURCE_FAMILY_SHARING,
                    "confidence": p.confidence,
                }
            )

        me_data: MeCardData = self._me_reader.read()
        for rel in me_data.contact_relations:
            if rel.inferred_relation == "unknown":
                continue
            # contacts_me_card wins for same name — remove family_sharing entry
            candidates = [
                c
                for c in candidates
                if not (
                    c["name"].lower() == rel.name.lower() and c["source"] == _SOURCE_FAMILY_SHARING
                )
            ]
            candidates.append(
                {
                    "name": rel.name,
                    "inferred_relation": rel.inferred_relation,
                    "source": _SOURCE_CONTACTS_ME,
                    "confidence": 0.95,
                }
            )

        self._family_stubs = []
        for candidate in candidates:
            name: str = candidate["name"]
            # Check if a persons stub already exists by name lookup
            existing_rows = conn.execute(
                "SELECT id FROM persons WHERE preferred_name = ? AND is_owner = 0 LIMIT 1",
                (name,),
            ).fetchall()
            if existing_rows:
                canonical_id = existing_rows[0][0]
            else:
                canonical_id = str(uuid.uuid4())
                with conn:
                    storage.create_person(conn, canonical_id, name, self._now)

            self._family_stubs.append(
                BootstrapFamilyStub(
                    canonical_id=canonical_id,
                    name=name,
                    inferred_relation=candidate["inferred_relation"],
                    confidence=candidate["confidence"],
                    source=candidate["source"],
                )
            )

        return len(self._family_stubs)
