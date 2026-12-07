"""PeopleEngine — SQLite-backed identity resolution and person knowledge."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from typing import Any, cast

import universal_contacts.merge as merge_ops
from universal_contacts import merge_undo, name_batch, resolution, storage
from universal_contacts.bootstrap.bootstrap import OwnerGroundTruthBootstrap
from universal_contacts.bootstrap.signals import HeldOwnerSignal
from universal_contacts.classification import classify_entity_kind
from universal_contacts.errors import (
    AmbiguousReferenceError,
    CandidateNotFoundError,
    IdentifierConflictError,
    IdentityProjectionVersionError,
    InvalidCandidateStateError,
    InvalidSplitError,
    MergeError,
    NotForgottenError,
    OwnerCannotBeForgottenError,
    PeopleError,
    PersonNotFoundError,
)
from universal_contacts.name_extraction import NameExtractionInput, NameExtractor
from universal_contacts.normalization import (
    is_usable_key,
    normalize,
    normalize_email,
    normalize_identifier_value,
)
from universal_contacts.schemas.db import connect_user_store
from universal_contacts.schemas.engines import BaseEngine
from universal_contacts.schemas.enrichment import EnrichmentResult
from universal_contacts.schemas.errors import (
    EngineNotReadyError,
    OwnerNotConfirmedError,
)
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.health import IssueSeverity, IssueType
from universal_contacts.schemas.identity import (
    MERGE_TIER,
    EntityKind,
    ForgetRecord,
    ForgetScope,
    IdentifierType,
    IdentityNameKind,
    PersonSummary,
    RawIdentifier,
    is_opaque_identity_name,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.name_inference import (
    LLM_NAME_INFERENCE_SOURCE,
    NameCandidateBatchSummary,
)
from universal_contacts.schemas.observability import log_boundary
from universal_contacts.schemas.owner_profile import OwnerCandidate
from universal_contacts.schemas.phone import normalize_phone_e164, validate_phone_region
from universal_contacts.schemas.protocols import HealthSink, NullHealthSink
from universal_contacts.schemas.timestamps import iso_utc

logger = logging.getLogger("universal_contacts")

#: Owner-language remediation when a merge names a person already merged away or removed
#: (e.g. a stale profile or a second click) — rendered inline by the profile's merge flow.
_MERGE_GONE_ACTION = (
    "One of these people was already merged or removed. Reopen their profile and pick again."
)

#: Chunked-commit grain for identity projection (first-run-critical-path D7): one durable
#: transaction per this many signals — proven by an operation-count test, never a stopwatch.
PROJECTION_COMMIT_BATCH = 100

# Higher number = more authoritative owner signal.
# Contacts Me-card is ground truth; calendar isCurrentUser can be a shared/family account.
_OWNER_SOURCE_PRIORITY: dict[str, int] = {
    "owner_bootstrap": 200,  # Phase 0 — multi-signal OS bootstrap
    "family_sharing": 200,  # Phase 0 — same priority as bootstrap
    "contacts_me_proactive": 190,  # Phase 0 — proactive Me card read
    "macos_system_identity": 110,  # Phase 0 — legacy (kept for existing DBs)
    "apple_contacts": 100,
    "imessage": 80,
    "slack": 80,
    "whatsapp": 60,
    "apple_mail": 40,
    "gmail": 40,
    "apple_calendar": 20,
    "google_calendar": 20,
}

_CONSUMER_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.co.uk",
        "hotmail.com",
        "hotmail.co.uk",
        "icloud.com",
        "me.com",
        "mac.com",
        "outlook.com",
        "protonmail.com",
        "proton.me",
        "aol.com",
        "msn.com",
        "live.com",
    }
)


class PeopleEngine(BaseEngine):
    """Identity resolution engine backed by SQLite.

    Implements both PersonResolver and IdentitySink protocols.

    Never calls datetime.now() internally — accepts `now` as a constructor
    parameter so tests can control time deterministically.
    """

    def __init__(
        self,
        db_path: str = ":memory:",
        now: datetime | None = None,
        signal_reader: Any | None = None,
        family_reader: Any | None = None,
        me_reader: Any | None = None,
        llm: Any = None,
        health_sink: HealthSink | None = None,
        relationship_context_reader: Any | None = None,
        name_extractor: NameExtractor | None = None,
        *,
        scan_macos_identity: bool = False,
        default_phone_region: str = "US",
    ) -> None:
        self._db_path = db_path
        self.default_phone_region = validate_phone_region(default_phone_region)
        self._scan_macos_identity = scan_macos_identity
        self._now = now
        self._signal_reader = signal_reader
        self._family_reader = family_reader
        self._me_reader = me_reader
        self._llm = llm
        self._in_directory_activation = False
        self._health_sink: HealthSink = health_sink if health_sink is not None else NullHealthSink()
        self._name_extractor = name_extractor or NameExtractor(llm=llm)
        # Injected by the backplane (back-wired after RelationshipEngine exists, since people is
        # constructed first). The resolver reads sphere + thread co-occurrence ONLY through this —
        # never by opening relationships.db. None in naive mode (the resolver degrades safely).
        self._relationship_context_reader: Any | None = relationship_context_reader
        self._conn: sqlite3.Connection | None = None
        # On-disk DBs hand each thread its OWN connection (WAL handles cross-connection
        # concurrency). A single connection shared across the FastAPI threadpool and the
        # background scheduler corrupts in-flight cursors (observed: IndexError on
        # identifier rows / "bad parameter or other API misuse" / phantom-None columns).
        # :memory: DBs (tests) keep the single shared connection — per-thread connections
        # would each see an empty database.
        self._thread_conns = threading.local()
        self._ready = False
        self._fts_available: bool = False
        self._bootstrap: OwnerGroundTruthBootstrap | None = None
        # Last-run projection-replay aggregates (identity-projection-replay-contract): counts
        # only, no PII. None until the first assert_identities call of this process.
        self.last_replay_counters: dict[str, int] | None = None

    @property
    def engine_name(self) -> str:
        return "people"

    def _get_now_dt(self) -> datetime:
        """Return the engine clock as a datetime — the injected ``now`` when present.

        Domain writes MUST stamp time through this (never a raw ``datetime.now()``)
        so a test/replay that injects ``now`` is honoured deterministically.
        """
        if self._now is not None:
            return self._now
        return datetime.now(tz=UTC)

    def _get_now(self) -> str:
        """Return current timestamp as ISO string."""
        return self._get_now_dt().isoformat()

    def _conn_or_raise(self) -> sqlite3.Connection:
        if self._conn is None or not self._ready:
            raise EngineNotReadyError("PeopleEngine.initialize() must be called before use.")
        if self._db_path == ":memory:":
            return self._conn
        conn: sqlite3.Connection | None = getattr(self._thread_conns, "conn", None)
        if conn is None:
            conn = connect_user_store(self._db_path, check_same_thread=False)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 15000")
            self._thread_conns.conn = conn
        return conn

    def initialize(self) -> None:
        """Create tables and FTS index. Idempotent — safe to call multiple times."""
        if self._conn is None:
            conn = connect_user_store(self._db_path, check_same_thread=False)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            # The owner/family bootstrap below WRITES during init. Without a busy_timeout a write
            # racing a running daemon's write lock fails instantly ("database is locked") and
            # crashes construction (QA smoketest: intermittent initialization traceback). Match
            # the read-path connection's 15s wait so concurrent init waits for the lock, not dies.
            conn.execute("PRAGMA busy_timeout = 15000")
            self._conn = conn
        conn = self._conn

        storage.create_tables(conn)
        self._repair_derived_state(conn)

        # Try to create FTS5 virtual table for search
        try:
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS persons_fts
                USING fts5(
                    canonical_id UNINDEXED,
                    preferred_name,
                    identifier_values
                )
            """)
            self._fts_available = True
        except sqlite3.OperationalError as exc:
            if "no such module: fts5" not in str(exc):
                raise
            logger.warning("FTS5 not available in this SQLite build — falling back to LIKE search")
            self._fts_available = False

        if self._scan_macos_identity or any(
            reader is not None for reader in (self._signal_reader, self._family_reader, self._me_reader)
        ):
            self._bootstrap_owner(conn)

        conn.commit()
        self._ready = True

    def _repair_derived_state(self, conn: sqlite3.Connection) -> None:
        """Idempotent start-up repairs of derived state (no schema change).

        Returns falsely-closed review candidates to the queue, then brings stored
        email-family keys to the one family normalizer and queues any collision.

        Idempotent and transactional (derived ``normalized_value`` only). Two people found
        holding one mailbox are never merged here — the pair goes to the review queue.
        """
        now = self._get_now()
        with conn:
            reopened = storage.reopen_unbacked_merged_candidates(conn)
        if reopened:
            logger.info("unbacked_merged_candidates_reopened", extra={"count": reopened})
        with conn:
            summary = storage.rekey_email_family_identifiers(conn, now)
            pairs = [
                pair
                for pair in summary["collisions"]
                if all(storage.is_live_person(conn, canonical_id) for canonical_id in pair)
            ]
            queued = 0
            if pairs:
                context = resolution.match_context(conn)
                for a_id, b_id in pairs:
                    outcome = resolution.queue_scored_pair(
                        conn,
                        context,
                        a_id,
                        b_id,
                        now,
                        producer="email_family_rekey",
                        force=True,
                        extra={
                            "source": "email_family_rekey",
                            "match_type": "shared_mailbox",
                            "shared_identifier_types": ["email"],
                        },
                    )
                    queued += outcome == "queued"
        if summary["rekeyed"] or summary["redundant"] or pairs:
            logger.info(
                "email_family_identifiers_rekeyed",
                extra={
                    "rekeyed": summary["rekeyed"],
                    "redundant": summary["redundant"],
                    "collisions": len(pairs),
                    "candidates_queued": queued,
                },
            )

    def _bootstrap_owner(self, conn: sqlite3.Connection) -> None:
        from universal_contacts.bootstrap.contacts_me_proactive import (
            ContactsMeProactiveReader,
            MeCardData,
        )
        from universal_contacts.bootstrap.family_sharing import FamilySharingReader
        from universal_contacts.bootstrap.macos_reader import MacOSSignalReader
        from universal_contacts.bootstrap.signals import NullOwnerSignalReader

        class EmptyFamilyReader:
            def read(self) -> list[Any]:
                return []

        class EmptyMeReader:
            def read(self) -> MeCardData:
                return MeCardData()

        self._bootstrap = OwnerGroundTruthBootstrap(
            signal_reader=self._signal_reader or (
                MacOSSignalReader() if self._scan_macos_identity else NullOwnerSignalReader()
            ),
            family_reader=self._family_reader or (
                FamilySharingReader() if self._scan_macos_identity else EmptyFamilyReader()
            ),
            me_reader=self._me_reader or (
                ContactsMeProactiveReader() if self._scan_macos_identity else EmptyMeReader()
            ),
            now=self._get_now_dt(),
        )
        self._bootstrap.run(conn)
        for stub in self._bootstrap.get_family_stubs():
            storage.refresh_fts_for_person(conn, stub.canonical_id, self._fts_available)

    def reindex(self) -> int:
        """Rebuild the search index from the current people and identifier rows."""
        if not self._fts_available:
            raise PeopleError(
                "This database connection does not support FTS5.",
                details={"step": "reindex", "user_action": "Use a Python build with SQLite FTS5."},
            )
        conn = self._conn_or_raise()
        with conn:
            return storage.rebuild_persons_fts(conn)

    def health(self, *, check_fts: bool = False) -> dict[str, Any]:
        """Return engine health status."""
        if not self._ready or self._conn is None:
            return {
                "engine": self.engine_name,
                "status": "unavailable",
                "detail": "Not initialized",
                "person_count": 0,
                "pending_candidates": 0,
            }
        try:
            conn = self._conn_or_raise()
            person_count = storage.count_persons(conn)
            pending_candidates = storage.count_pending_candidates(conn)
            fts = storage.persons_fts_health(conn) if check_fts and self._fts_available else None
            return {
                "engine": self.engine_name,
                "status": "degraded" if fts and any(fts.values()) else "ready",
                "detail": None,
                "fts": fts,
                "fts_available": self._fts_available,
                "person_count": person_count,
                "pending_candidates": pending_candidates,
            }
        except sqlite3.Error as exc:
            return {
                "engine": self.engine_name,
                "status": "degraded",
                "detail": str(exc),
                "person_count": 0,
                "pending_candidates": 0,
            }

    # ── IdentitySink protocol ─────────────────────────────────────────────────

    @log_boundary
    def assert_identities(self, signals: list[IdentitySignal]) -> list[CanonicalID]:
        """Replay-safe identity assertion: stored projection state is the replay boundary.

        The public ``IdentitySink`` contract remains synchronous for callers: one CanonicalID is
        returned per input signal. Internally (identity-projection-replay-contract, RZI-037
        adopter):

        1. Compute the imported RZI-037 semantic-input digest per RAW signal (volatile
           observation stamps excluded) and BULK-LOAD stored projection state via the indexed
           digest probe — work is proportional to the batch, never total history.
        2. A finding whose stored projection matches (same digest, current projection version,
           valid canonical) is a CACHE HIT: return the stored canonical id. No resolver, no
           merge-candidate generation, no name extraction, no name-inference enqueue, no
           LLM-adjacent work runs for that finding.
        3. Only missing, stale-version, or corrupt (→ quarantined + typed counter) rows enter
           the bounded resolver path, which appends to the candidate log, resolves, applies the
           owner projection, and re-stamps digest + version.

        ``is_self`` signals always take the resolver path — the owner anchor is stamped by the
        resolver beat (exactly once, durably), never assumed from a cache row.
        """
        conn = self._conn_or_raise()
        emitted_at = self._get_now()
        current_version = storage.IDENTITY_PROJECTION_VERSION

        digests: list[str] = [storage.identity_signal_input_digest(s, conn) for s in signals]
        cacheable = [d for s, d in zip(signals, digests, strict=True) if not s.is_self]
        stored = storage.bulk_load_identity_projection_states(conn, cacheable)

        resolved: list[str | None] = [None] * len(signals)
        hit_finding_ids: list[str] = []
        miss_indices: list[int] = []
        # Stale-version rows re-resolve, but remember who the observation was projected to:
        # the resolver honours that only for a soft-only record its holder still carries.
        replays: dict[int, str] = {}
        merges_before = storage.merge_log_high_water(conn)
        stale_count = 0
        quarantined_count = 0
        with conn:
            for idx, (signal, digest) in enumerate(zip(signals, digests, strict=True)):
                row = None if signal.is_self else stored.get(digest)
                if row is None:
                    miss_indices.append(idx)
                    continue
                version = row["projection_version"]
                if version is not None and int(version) > current_version:
                    raise IdentityProjectionVersionError(
                        "Stored identity projection state carries an unknown (future) "
                        f"projection version {int(version)} > {current_version} — the people "
                        "store was written by newer code than this build.",
                        details={
                            "step": "assert_identities",
                            "stored_version": int(version),
                            "supported_version": current_version,
                            "user_action": (
                                "Update Universal Contacts to a version that can read the "
                                "durable candidate log."
                            ),
                            "fix_commands": [],
                        },
                    )
                if (
                    row["status"] == "projected"
                    and version is not None
                    and int(version) == current_version
                    and row["canonical_id"]
                    and row["canonical_valid"]
                ):
                    resolved[idx] = str(row["canonical_id"])
                    hit_finding_ids.append(str(row["finding_id"]))
                    continue
                if (
                    row["status"] == "projected"
                    and row["canonical_id"]
                    and (not row["canonical_valid"])
                ):
                    # Corrupt: the stored outcome references a canonical that no longer exists.
                    # Quarantine the row (typed, counted) and re-resolve THIS finding through the
                    # bounded miss path — never an unbounded historical replay (RZI-018 honesty).
                    storage.quarantine_identity_projection(
                        conn,
                        str(row["finding_id"]),
                        "canonical_id_missing",
                        emitted_at,
                    )
                    quarantined_count += 1
                    miss_indices.append(idx)
                    continue
                if row["status"] == "projected":
                    # NULL/legacy or older projection version — the explicit reprocess trigger.
                    stale_count += 1
                    replays[idx] = str(row["canonical_id"] or "")
                miss_indices.append(idx)
            if hit_finding_ids:
                storage.record_identity_replay_hits(conn, hit_finding_ids, emitted_at)

        # Pull-driven activation BEFORE resolution (first-run-critical-path D2 order:
        # existing-canonical → directory-hit-activate → canonical-from-interaction): a missed
        # identifier from ANY source pulls its directory card FIRST, so the batch's own
        # resolution then hard-matches the activated person — two addresses of one card in one
        # batch can never split into two people. Re-entrancy-guarded.
        if miss_indices and not self._in_directory_activation:
            self._activate_directory_matches(
                [signals[i] for i in miss_indices], datetime.fromisoformat(emitted_at)
            )

        # Bounded miss path: extraction + append + resolve + owner projection + re-stamp.
        # Chunked commits (first-run-critical-path D7): one durable transaction per
        # PROJECTION_COMMIT_BATCH signals, not one per signal — 2,566 cold cards were paying
        # thousands of encrypted-commit barriers. Resolution stays per-signal and deterministic;
        # only the commit grain changes.
        deferred = resolution.DeferredSoftPairs()
        # An exact repeat inside one batch is the same observation: it resolves once. Without
        # this, a record with no usable identifier would mint one person per repeat.
        batch_outcomes: dict[str, str] = {}
        for chunk_start in range(0, len(miss_indices), PROJECTION_COMMIT_BATCH):
            chunk = miss_indices[chunk_start : chunk_start + PROJECTION_COMMIT_BATCH]
            extracted = [(idx, self._trigger_name_extraction(signals[idx])) for idx in chunk]
            with conn:
                for idx, signal in extracted:
                    repeat_of = None if signal.is_self else batch_outcomes.get(digests[idx])
                    if repeat_of is not None:
                        resolved[idx] = repeat_of
                        continue
                    finding_id = storage.append_identity_candidate_finding(conn, signal, emitted_at)
                    canonical_id_str = resolution.process_signal(
                        conn,
                        signal,
                        emitted_at,
                        self._fts_available,
                        relationship_context_reader=self._relationship_context_reader,
                        deferred=deferred,
                        replay_of=replays.get(idx) or self._held_self_claim(conn, signal),
                    )
                    canonical_id_str = self._apply_owner_projection(
                        conn,
                        signal,
                        canonical_id_str,
                        emitted_at,
                    )
                    storage.mark_identity_projected(
                        conn,
                        finding_id,
                        canonical_id_str,
                        emitted_at,
                        input_digest=digests[idx],
                        projection_version=current_version,
                    )
                    resolved[idx] = canonical_id_str
                    batch_outcomes[digests[idx]] = canonical_id_str
        if miss_indices:
            # A record resolved late in the batch may have merged away a person an earlier
            # index (a cache hit included) already answered with: every answer follows the
            # merge chain to the person it is part of now.
            finals = {
                answer: storage.live_canonical(conn, answer)
                for answer in {c for c in resolved if c is not None}
            }
            resolved = [None if c is None else finals[c] for c in resolved]
            with conn:
                self._generate_merge_candidates_or_raise(conn, emitted_at, deferred)
                if storage.merge_log_high_water(conn) != merges_before:
                    self._apply_inherited_owner_assertions(conn, emitted_at)

        # Demote-revive sweep (D12): any resolved canonical that was soft-retired by demote
        # revives on a genuine re-appearance from ANY source; forgotten rows never revive.
        revived_candidates = {c for c in resolved if c is not None}
        if revived_candidates and not self._in_directory_activation:
            with conn:
                for canonical_id_value in revived_candidates:
                    if storage.revive_person_row(conn, canonical_id_value, emitted_at):
                        storage.restamp_cards_for_canonical(conn, canonical_id_value)

        counters = {
            "batch": len(signals),
            "hits": len(hit_finding_ids),
            "misses": len(miss_indices) - stale_count - quarantined_count,
            "stale_version": stale_count,
            "quarantined": quarantined_count,
            "resolver_invocations": len(miss_indices),
        }
        self.last_replay_counters = counters
        # A cache-hit-only call is routine replay telemetry. Keeping every hit at INFO turned a
        # retained Calendar history pass into thousands of durable log rows and hid the aggregate
        # phase receipt in noise. Resolver work, stale versions, and quarantine remain INFO.
        replay_log = logger.info if miss_indices else logger.debug
        replay_log("identity_projection_replay", extra=counters)

        results: list[CanonicalID] = []
        for canonical_str in resolved:
            # Every index is assigned above: a replay hit stores its canonical, and every other
            # index is in miss_indices, whose loop stores process_signal's str result.
            assert canonical_str is not None
            results.append(CanonicalID(value=_uuid_from_str(canonical_str)))

        # Mail-ingest (and any email-backed source) trigger: queue name-candidate inference for
        # resolved, non-owner, email-backed people whose canonical name is still identifier-shaped.
        # Runs ONLY for the miss path — a replay hit is zero-work by contract. Idempotent by
        # fingerprint; drained later by the post-sync perceiver; nothing here calls an LLM.
        if miss_indices:
            self._enqueue_name_inference(
                conn,
                [signals[i] for i in miss_indices],
                [resolved[i] for i in miss_indices],
                emitted_at,
            )
        return results

    def _enqueue_name_inference(
        self,
        conn: sqlite3.Connection,
        signals: list[IdentitySignal],
        canonical_strs: list[str | None],
        now: str,
    ) -> None:
        """Queue name-candidate work for name-poor, email-backed, non-owner resolved people."""
        seen: set[str] = set()
        to_queue: list[str] = []
        for signal, canonical in zip(signals, canonical_strs, strict=True):
            if canonical is None or signal.is_self:
                continue
            if not any(
                str(i.identifier_type) in name_batch.EMAIL_FAMILY_IDENTIFIER_TYPES
                for i in signal.identifiers
            ):
                continue
            if canonical in seen:
                continue
            seen.add(canonical)
            to_queue.append(canonical)
        if not to_queue:
            return
        items = storage.select_name_poor_candidates(
            conn, limit=len(to_queue), canonical_ids=to_queue
        )
        if not items:
            return
        with conn:
            for item in items:
                storage.enqueue_name_candidate(
                    conn,
                    item.canonical_id,
                    item.evidence_ids,
                    item.fingerprint,
                    now,
                    source=LLM_NAME_INFERENCE_SOURCE,
                )

    def _trigger_name_extraction(self, signal: IdentitySignal) -> IdentitySignal:
        """Run the one extractor organ for any bind that lacks a full typed name."""
        if (
            signal.display_name is not None
            and signal.display_name.kind != IdentityNameKind.geo_label
        ):
            return signal
        identifiers = [
            ident for ident in signal.identifiers if MERGE_TIER.get(ident.identifier_type) == "hard"
        ]
        if not identifiers:
            return signal
        # Calendar DERIVE deliberately asserts the provider-scoped calendar observation *and*
        # the same literal address at the canonical email grain.  That pair is sufficient
        # deterministic provenance for the low-confidence local-part label ("sally@…" →
        # "Sally") used by a Calendar-only first run.  Other one-grain email observations keep
        # the conservative raw-address fallback: a generic email alone is not name evidence.
        identifier_types = {ident.identifier_type for ident in identifiers}
        allow_calendar_local_part = {
            IdentifierType.calendar_email,
            IdentifierType.email,
        } <= identifier_types
        result = self._name_extractor.extract(
            NameExtractionInput(
                text=signal.co_occurrence_context,
                from_owner=False,
                hard_keys=tuple(ident.value for ident in identifiers),
                key_type=identifiers[0].identifier_type.value,
                channel=signal.source,
                known_name=None,
                metadata={"allow_email_local_part": allow_calendar_local_part},
            )
        )
        if not result.candidates:
            return signal
        return signal.model_copy(update={"display_name": result.candidates[0].name})

    @log_boundary
    def project_identities(
        self,
        now: datetime | None = None,
        *,
        reset: bool = False,
    ) -> dict[str, int]:
        """Fold appended identity-candidate findings into canonical identity state.

        ``reset=False`` is the normal forward PROJECT beat: only unprojected candidates are folded.
        ``reset=True`` rebuilds identity-derived state from the durable candidate log, used by
        replay/repair tests and operator reproject commands. Resolver thresholds and merge gates
        are not changed; this only changes timing and replayability.
        """
        now_str = (now or self._get_now_dt()).isoformat()
        confirmed_owner: tuple[str | None, set[str]] | None = None
        if reset:
            confirmed_owner = self._confirmed_owner_binding()
            self._append_owner_projection_seed(now_str)
            self.flush_identity_projection(now_str)

        projected = self._project_identity_candidates(
            finding_ids=None,
            now=now_str,
            include_projected=reset,
        )
        if reset:
            self._rebind_owner_decisions(confirmed_owner, now_str)
        # Stamp the entity-kind facet (classifier + durable owner assertions) on the freshly
        # projected persons. Runs on every beat — including a reset rebuild — so an owner
        # person↔service reclassification survives recompute (pre-launch-daily-report-trust).
        self.reclassify_entity_kinds(now or self._get_now_dt())
        conn = self._conn_or_raise()
        # Recorded transfers/releases survive rebuild (RZI-010, same contract as vetoes and
        # entity-kind assertions): a successor interval has no signal to replay, so the audit
        # rows are re-applied through the same idempotent seams on every beat.
        with conn:
            storage.reapply_identifier_transfers(conn, now_str)
        return {
            "identity_candidates": storage.count_identity_candidates(conn),
            "identity_candidates_projected": storage.count_projected_identity_candidates(conn),
            "identity_candidates_processed": projected,
            "person_count": storage.count_persons(conn),
        }

    def flush_identity_projection(self, now: str | None = None) -> None:
        """Clear the rebuildable identity tables; keep every ledger.

        People, identifiers, name variants, review candidates and the replay cache are derived
        and are removed. Merge history (every event, undo and snapshot), vetoes, corrections
        and the candidate log are provenance and stay; one ``rebuild`` marker event is appended
        to the merge log.
        """
        with self._conn_or_raise() as conn:
            storage.reset_identity_projection(
                conn, now=now or self._get_now(), fts_available=self._fts_available
            )

    def _confirmed_owner_binding(self) -> tuple[str | None, set[str]] | None:
        """The confirmed owner's ``(confirmed_at, identity keys)`` before a rebuild, if any."""
        conn = self._conn_or_raise()
        confirmation = storage.get_owner_confirmation(conn)
        if confirmation is None:
            return None
        owner_id, confirmed_at = confirmation
        return confirmed_at, set(storage.veto_keys(conn, owner_id))

    def _rebind_owner_decisions(
        self, confirmed_owner: tuple[str | None, set[str]] | None, now: str
    ) -> None:
        """Put the owner's decisions back on the records a rebuild re-created (owner facts win).

        The replay minted new canonical IDs. Distinct-person decisions were bound to identity
        keys and already held during the replay; here they get their canonical veto rows back.
        A confirmed owner stays confirmed on the rebuilt record that holds the owner's keys.
        """
        conn = self._conn_or_raise()
        with conn:
            vetoes = storage.rebind_key_vetoes(conn, now)
            owner_rebound = False
            if confirmed_owner is not None:
                confirmed_at, keys = confirmed_owner
                new_owner = storage.get_owner_id(conn)
                if new_owner is not None and keys & set(storage.veto_keys(conn, new_owner)):
                    storage.set_owner(
                        conn, new_owner, source="user_confirmed", confirmed_at=confirmed_at
                    )
                    owner_rebound = True
        log = logger.warning if vetoes["same_person"] or (
            confirmed_owner is not None and not owner_rebound
        ) else logger.info
        log(
            "owner_decisions_rebound_after_rebuild",
            extra={
                "vetoes_bound": vetoes["bound"],
                "vetoes_without_holder": vetoes["unbound"],
                "vetoes_on_one_record": vetoes["same_person"],
                "confirmed_owner_rebound": owner_rebound if confirmed_owner is not None else None,
            },
        )

    def _project_identity_candidates(
        self,
        *,
        finding_ids: list[str] | None,
        now: str,
        include_projected: bool = False,
    ) -> int:
        conn = self._conn_or_raise()
        rows = storage.list_identity_candidate_findings(
            conn,
            finding_ids=list(dict.fromkeys(finding_ids)) if finding_ids is not None else None,
            unprojected_only=not include_projected,
        )
        projected = 0
        # Chunked commits (first-run-critical-path D7): one transaction per
        # PROJECTION_COMMIT_BATCH replayed findings — same grain as the live assert path.
        deferred = resolution.DeferredSoftPairs()
        # The log holds one finding per observation, so a record seen on several syncs is
        # replayed several times. Its later copies are exact replays of the first.
        run_outcomes: dict[str, str] = {}
        for chunk_start in range(0, len(rows), PROJECTION_COMMIT_BATCH):
            chunk = rows[chunk_start : chunk_start + PROJECTION_COMMIT_BATCH]
            with conn:
                for row in chunk:
                    signal = cast(IdentitySignal, row["signal"])
                    record_digest = storage.identity_signal_input_digest(signal)
                    canonical_id_str = resolution.process_signal(
                        conn,
                        signal,
                        now,
                        self._fts_available,
                        relationship_context_reader=self._relationship_context_reader,
                        deferred=deferred,
                        replay_of=run_outcomes.get(record_digest)
                        or self._held_self_claim(conn, signal),
                    )
                    run_outcomes[record_digest] = canonical_id_str
                    canonical_id_str = self._apply_owner_projection(
                        conn,
                        signal,
                        canonical_id_str,
                        now,
                    )
                    # PROJECT-beat replay of the durable log: the stored signal is
                    # post-extraction, so this digest may differ from a live raw assert's — the
                    # live path then misses exactly once and re-stamps the raw-form digest
                    # (converging upsert, same PK).
                    storage.mark_identity_projected(
                        conn,
                        str(row["id"]),
                        canonical_id_str,
                        now,
                        input_digest=storage.identity_signal_input_digest(signal, conn),
                    )
                    projected += 1
        if projected:
            with conn:
                self._generate_merge_candidates_or_raise(conn, now, deferred)
        return projected

    def generate_merge_candidates(self) -> dict[str, int]:
        """Run deterministic post-projection merge-candidate producers."""
        conn = self._conn_or_raise()
        now = self._get_now()
        with conn:
            summary = self._generate_merge_candidates_or_raise(conn, now)
        logger.info("identity_merge_candidate_generation_complete", extra=summary)
        return summary

    def rescore_merge_candidates(self, *, apply: bool = False) -> dict[str, Any]:
        """Re-score pending candidates with the current match model; dry-run unless ``apply``.

        Candidates queued by an older scorer that the current one would not queue (relatives,
        first-name-only pairs) are retired as ``superseded`` with their history intact. See
        ``resolution.rescore_pending_candidates``.
        """
        conn = self._conn_or_raise()
        with conn:
            summary = resolution.rescore_pending_candidates(conn, self._get_now(), apply=apply)
        logger.info(
            "merge_candidates_rescored",
            extra={
                key: summary[key]
                for key in ("applied", "pending", "legacy", "kept", "retired", "skipped_policy")
            },
        )
        return summary

    def _generate_merge_candidates_or_raise(
        self,
        conn: sqlite3.Connection,
        now: str,
        deferred: resolution.DeferredSoftPairs | None = None,
    ) -> dict[str, int]:
        retired = storage.supersede_dead_candidates(conn)
        if retired:
            logger.info("merge_candidates_dead_retired", extra={"count": retired})
        try:
            return resolution.generate_name_collision_merge_candidates(
                conn, now, deferred=deferred
            )
        except Exception:
            logger.exception(
                "identity_merge_candidate_generation_failed",
                extra={
                    "step": "generate_merge_candidates",
                    "user_action": "Run `universal-contacts rescore` after fixing the people DB error.",
                    "fix_commands": ["universal-contacts rescore"],
                },
            )
            raise

    def _apply_owner_projection(
        self,
        conn: sqlite3.Connection,
        signal: IdentitySignal,
        canonical_id_str: str,
        now: str,
    ) -> str:
        """Preserve the existing owner-stamp semantics inside the projector."""
        if not signal.is_self:
            return canonical_id_str

        current_owner = storage.get_owner_id(conn)
        source_priority = _OWNER_SOURCE_PRIORITY.get(signal.source, 50)
        if current_owner is None:
            storage.set_owner(conn, canonical_id_str)
            logger.info(
                "owner_stamped",
                extra={
                    "canonical_id": canonical_id_str,
                    "source": signal.source,
                    "priority": source_priority,
                },
            )
            return canonical_id_str

        if current_owner == canonical_id_str:
            return canonical_id_str

        if storage.person_pair_blocked(conn, current_owner, canonical_id_str):
            # Vetoes survive re-ingest: the owner said this record is not them (or undid
            # this very fold), so a later self-signal neither folds it back in nor asks again.
            logger.info("owner_fold_blocked_veto", extra={"source": signal.source})
            return canonical_id_str

        # A provider's self-stamp is a claim, not proof. The record folds into the established
        # owner only on hard evidence: the stamp itself carries a hard identifier that the
        # owner — and nobody else — holds. A soft-only marker, or a record with its own
        # disjoint hard keys, is a question for the owner, whatever the source's trust.
        if self._self_stamp_carries_owner_key(conn, signal, current_owner):
            merge_ops.execute_merge(
                conn,
                survivor_id=current_owner,
                absorbed_id=canonical_id_str,
                reason=f"owner self-signal via {signal.source}",
                now=now,
                merge_type="owner_fold",
                source=f"import:{signal.source}",
                require_live=False,
                pair_candidate_status="superseded",
                fts_available=self._fts_available,
            )
            logger.info(
                "owner_identity_merged",
                extra={"absorbed": canonical_id_str, "owner": current_owner, "source": signal.source},
            )
            return current_owner

        logger.warning(
            "owner_stamp_held_for_review",
            extra={
                "candidate": canonical_id_str,
                "source": signal.source,
                "priority": source_priority,
            },
        )
        self._health_sink.report_issue(
            engine="people",
            issue_type=IssueType.owner_stamp_blocked,
            severity=IssueSeverity.warning,
            description=(
                f"Identity candidate {canonical_id_str} could not be confirmed as the owner "
                f"(source: {signal.source}, priority: {source_priority}). "
                "Does this account belong to you?"
            ),
            source=signal.source,
            entity_canonical_id=canonical_id_str,
            auto_fixable=False,
        )
        # Catch-it-early (owner-crm-mutations, Decision 1b): the held conflict ALSO parks as
        # an owner-paired merge candidate so it rides the existing affirm/deny queue at
        # first-run — BEFORE briefs and durable perception accumulate. Idempotent on the pair
        # key (a rejection sticks); the LLM adjudication drain SKIPS owner pairs — whether an
        # address is the owner's is the owner's decision alone, never a model's.
        storage.insert_merge_candidate(
            conn,
            candidate_id=str(uuid.uuid4()),
            a_canonical_id=current_owner,
            b_canonical_id=canonical_id_str,
            score=0.5,
            reasons={"owner_stamp_blocked": signal.source, "priority": source_priority},
            now=now,
        )
        return canonical_id_str

    @staticmethod
    def _held_self_claim(conn: sqlite3.Connection, signal: IdentitySignal) -> str | None:
        """Where this source's unproven self-stamp was parked before, if it was."""
        if not signal.is_self:
            return None
        owner_id = storage.get_owner_id(conn)
        return storage.held_self_claim(conn, owner_id, signal.source) if owner_id else None

    @staticmethod
    def _self_stamp_carries_owner_key(
        conn: sqlite3.Connection, signal: IdentitySignal, owner_id: str
    ) -> bool:
        """True when the stamp carries a hard identifier held by the owner and nobody else.

        Read as-of each identifier's own observation. A value with time-sliced ownership is
        attribution-grade only and proves nothing here; a malformed value is no key at all.
        """
        for ident in signal.identifiers:
            norm_val = normalize(ident)
            type_str = ident.identifier_type.value
            if (
                MERGE_TIER[ident.identifier_type] != "hard"
                or not is_usable_key(type_str, norm_val)
                or storage.value_has_sliced_ownership(conn, type_str, norm_val)
            ):
                continue
            holder = storage.lookup_identifier(
                conn, type_str, norm_val, as_of=iso_utc(ident.observed_at)
            )
            if holder == owner_id:
                return True
        return False

    def _append_owner_projection_seed(self, now: str) -> None:
        """Make an already-bootstrapped owner replayable before a destructive identity reproject."""
        conn = self._conn_or_raise()
        owner_id = storage.get_owner_id(conn)
        if owner_id is None:
            return
        rows = storage.get_identifiers_for_canonical(conn, owner_id)
        identifiers: list[RawIdentifier] = []
        for row in rows:
            try:
                observed_raw = row.get("observed_at") or now
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType(row["identifier_type"]),
                        value=str(row["value"]),
                        source=str(row["source"] or "owner_bootstrap"),
                        observed_at=datetime.fromisoformat(str(observed_raw)),
                    )
                )
            except Exception as exc:
                logger.debug(
                    "owner_seed_identifier_skipped",
                    extra={
                        "identifier_type": str(row["identifier_type"]),
                        "error_type": type(exc).__name__,
                    },
                )
        if not identifiers:
            return
        signal = IdentitySignal(
            identifiers=identifiers,
            co_occurrence_context="owner bootstrap projection seed",
            source="owner_bootstrap",
            observed_at=datetime.fromisoformat(now),
            is_self=True,
        )
        with conn:
            storage.append_identity_candidate_finding(conn, signal, now)

    def get_owner_id(self) -> CanonicalID | None:
        """Return the canonical ID of the owner (is_owner=1 in people.db), or None."""
        conn = self._conn_or_raise()
        cid_str = storage.get_owner_id(conn)
        if cid_str is None:
            return None
        return CanonicalID(value=_uuid_from_str(cid_str))

    def set_owner(self, canonical_id: CanonicalID) -> None:
        """Stamp a canonical ID as an *inferred* owner. Clears any prior owner.

        This does NOT make the row count as the owner for the owner-scoped gate —
        only ``confirm_owner`` writes ``user_confirmed`` provenance. Retained for the
        provider self-stamp path and legacy callers.
        """
        conn = self._conn_or_raise()
        with conn:
            storage.set_owner(conn, str(canonical_id), source="inferred")

    def clear_owner(self) -> None:
        """Un-confirm the owner (onboarding "start over") — no confirmed owner remains.

        Activation returns to ``needs_owner`` and the confirm step re-presents the detected identity
        cards. Merged identifiers are kept (a re-confirm re-links them); nothing is deleted.
        """
        conn = self._conn_or_raise()
        with conn:
            storage.clear_owner(conn)
        logger.info("owner_cleared")

    def record_provider_sync(
        self, source: str, now: datetime, watermark: str | None = None
    ) -> None:
        """Record a ``sync_state`` last-sync heartbeat for a people-domain provider.

        Archetype-B providers (e.g. Apple Contacts) emit identities through the write-only
        ``IdentitySink`` and hold no DB handle, so the engine records their heartbeat here.
        ``watermark`` stays ``None`` for full-sync providers (no incremental cursor);
        ``last_sync_at`` is always set so freshness surfaces (dashboard, ``/admin/sync/status``,
        preflight, stats) report the real last-sync instead of "never". Delegates to the canonical
        ``BaseDB.set_sync_state`` (no duplicated upsert — RZI-014).
        """
        conn = self._conn_or_raise()
        with conn:
            storage.PeopleDB(self._db_path).set_sync_state(conn, source, watermark, now)

    def source_sync_status(self, sources: Collection[str]) -> dict[str, datetime | None]:
        """Per-source ``last_sync_at`` from the sync_state heartbeat (real accessor, F5).

        The ONE typed read for "when did this people provider last sync" — consumed by
        ``universal-contacts health`` and any freshness surface. Raises (never coerces to None) when the
        engine is uninitialized or the read genuinely fails: a null heartbeat must mean
        "never synced", not "the reader crashed" (Second-Order fail-fast;
        calendar-contacts-bellwether-closure F5 — the prior CLI reached a nonexistent private
        attribute inside a bare ``except Exception`` and reported null forever).
        """
        conn = self._conn_or_raise()
        db = storage.PeopleDB(self._db_path)
        return {source: db.get_last_sync_at(conn, source) for source in sources}

    # ── Owner confirmation (explicit-owner-self-identification) ───────────────

    def get_owner_candidates(self) -> list[OwnerCandidate]:
        """Return the ranked owner candidates detected at bootstrap (highest first).

        These pre-fill the confirmation choice surfaced by ``universal-contacts set-owner <id> --confirm`` / the admin
        owner panel. They NEVER establish the owner — only ``confirm_owner`` does.
        Empty when bootstrap has not run (engine not initialized) or no signals exist.
        """
        bootstrap = getattr(self, "_bootstrap", None)
        if bootstrap is None:
            return []
        return cast("list[OwnerCandidate]", bootstrap.get_owner_candidates())

    def get_held_owner_signals(self) -> list[HeldOwnerSignal]:
        """Permission-denied owner-signal reads from bootstrap (typed HeldOwnerSignal rows).

        Empty when bootstrap has not run. Aggregates only — sources + remediations, no PII.
        (Direct typed access per the type-honesty hard rule — review finding 10; the adjacent
        get_owner_candidates getattr is pre-existing local precedent left to its own change.)
        """
        if self._bootstrap is None:
            return []
        return list(self._bootstrap.get_held_signals())

    def has_confirmed_owner(self) -> bool:
        """True iff a user-confirmed owner exists (is_owner=1 AND user_confirmed)."""
        return storage.has_confirmed_owner(self._conn_or_raise())

    def get_confirmed_owner(self) -> CanonicalID | None:
        """Return the user-confirmed owner's canonical ID, or None if unconfirmed."""
        cid = storage.get_confirmed_owner_id(self._conn_or_raise())
        return CanonicalID(value=_uuid_from_str(cid)) if cid is not None else None

    def get_owner_source(self) -> str | None:
        """Return the owner row's provenance ('user_confirmed' / 'inferred' /
        'inferred_legacy'), or None if no owner row exists."""
        return storage.get_owner_source(self._conn_or_raise())

    def require_confirmed_owner(self) -> CanonicalID:
        """Return the confirmed owner, or raise ``OwnerNotConfirmedError`` (fail-closed).

        The single gate every owner-scoped run consults. An inferred/unconfirmed owner
        row does NOT satisfy it — the owner is the root identity and must be explicitly
        confirmed by the user (RZI-003).
        """
        owner = self.get_confirmed_owner()
        if owner is None:
            raise OwnerNotConfirmedError(
                "No user-confirmed owner — owner-scoped work cannot run until you "
                "confirm who you are.",
                details={
                    "step": "owner_confirmation",
                    "user_action": (
                        "Confirm your identity with `universal-contacts set-owner <id> --confirm`."
                    ),
                    "fix_commands": ["universal-contacts set-owner <id> --confirm"],
                },
            )
        return owner

    def confirm_owner(
        self,
        target: CanonicalID | OwnerCandidate,
        now: datetime | None = None,
    ) -> CanonicalID:
        """Stamp the user-confirmed owner — the ONLY path to becoming *the* owner.

        Resolves ``target`` to a canonical person (creating one from a candidate's email
        when none exists yet), then stamps exactly one ``is_owner = 1`` row with
        ``owner_source = 'user_confirmed'``. Reuses the single-owner-projection invariant:
        ``set_owner`` clears any prior owner first, so confirming a different identity than
        a previously inferred owner replaces it (no two owners). Idempotent.
        """
        conn = self._conn_or_raise()
        now_str = (now or self._get_now_dt()).isoformat()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            cid_str = self._resolve_owner_target(conn, target, now_str)
            storage.refresh_fts_for_person(conn, cid_str, self._fts_available)
            storage.set_owner(conn, cid_str, source="user_confirmed", confirmed_at=now_str)
        logger.info("owner_confirmed", extra={"canonical_id_prefix": cid_str[:8]})
        return CanonicalID(value=_uuid_from_str(cid_str))

    def _resolve_owner_target(
        self,
        conn: sqlite3.Connection,
        target: CanonicalID | OwnerCandidate,
        now_str: str,
    ) -> str:
        """Resolve a confirmation target to an existing/created canonical id."""
        if isinstance(target, CanonicalID):
            cid_str = str(target)
            if not storage.is_live_person(conn, cid_str):
                raise OwnerNotConfirmedError(
                    f"Cannot confirm owner: no person {cid_str[:8]} exists in people.db.",
                    details={
                        "user_action": (
                            "List detected candidates with `universal-contacts whoami`, then "
                            "confirm one via `universal-contacts set-owner <id> --confirm`."
                        ),
                        "fix_commands": ["universal-contacts whoami", "universal-contacts set-owner <id> --confirm"],
                    },
                )
            return cid_str

        # OwnerCandidate: prefer an already-resolved canonical, else resolve/create by email.
        if target.canonical_id and storage.is_live_person(conn, target.canonical_id):
            return target.canonical_id
        if target.email:
            norm_email = normalize_email(target.email)
            existing = storage.lookup_identifier(conn, "email", norm_email, as_of=now_str)
            if existing is not None and storage.is_live_person(conn, existing):
                return existing
            new_id = str(uuid.uuid4())
            storage.create_person(conn, new_id, target.display_name or target.email, now_str)
            storage.insert_identifier(
                conn, new_id, "email", target.email, norm_email, "user_confirmed", now_str
            )
            return new_id
        raise OwnerNotConfirmedError(
            "Cannot confirm owner: candidate has neither a known person nor an email.",
            details={
                "user_action": (
                    "Confirm an explicit identity: `universal-contacts set-owner <id> --confirm`."
                ),
                "fix_commands": ["universal-contacts set-owner <id> --confirm"],
            },
        )

    # ── PersonResolver protocol ───────────────────────────────────────────────

    @log_boundary
    def resolve(self, identifier: RawIdentifier) -> CanonicalID | None:
        """Exact typed-identifier lookup. Returns None if no match found.

        A forgotten holder is no match: public resolution never exposes a tombstoned person
        or their id. ``is_forgotten_identifier`` is the tombstone-aware suppression check.
        """
        conn = self._conn_or_raise()
        norm_val = normalize(identifier)
        # As-of the observation's own moment (time-sliced-identifier-ownership): a meeting from
        # before a recorded transfer resolves to the prior holder; a present-tense question
        # constructs its RawIdentifier with an explicit now.
        cid = storage.lookup_identifier(
            conn, identifier.identifier_type.value, norm_val, as_of=iso_utc(identifier.observed_at)
        )
        if cid is None or storage.is_person_forgotten(conn, cid):
            return None
        return CanonicalID(value=_uuid_from_str(cid))

    def get_canonical_id_for_identifier(
        self,
        identifier_type: IdentifierType,
        value: str,
    ) -> CanonicalID | None:
        """Look up canonical ID by identifier type + raw value. Returns None if not found."""
        from universal_contacts.schemas.identity import RawIdentifier as _RI

        ident = _RI(
            identifier_type=identifier_type,
            value=value,
            source="lookup",
            observed_at=self._get_now_dt(),
        )
        return self.resolve(ident)

    @log_boundary
    def resolve_batch(self, identifiers: list[RawIdentifier]) -> dict[str, CanonicalID]:
        """Batch exact lookup. Returns map of normalized_value -> CanonicalID for matches."""
        conn = self._conn_or_raise()
        result: dict[str, CanonicalID] = {}
        for ident in identifiers:
            norm_val = normalize(ident)
            cid = storage.lookup_identifier(
                conn, ident.identifier_type.value, norm_val, as_of=iso_utc(ident.observed_at)
            )
            if cid and not storage.is_person_forgotten(conn, cid):
                result[norm_val] = CanonicalID(value=_uuid_from_str(cid))
        return result

    @log_boundary
    def resolve_value(self, value: str, identifier_type: IdentifierType) -> CanonicalID | None:
        """Resolve an input identifier using the configured region for local phone numbers."""
        if identifier_type == IdentifierType.phone_e164:
            phone = normalize_phone_e164(value, default_region=self.default_phone_region)
            if phone is None:
                return None
            value = phone
        return self.resolve(RawIdentifier(
            identifier_type=identifier_type, value=value, source="lookup",
            observed_at=self._get_now_dt(),
        ))

    def find_person(self, reference: str) -> PersonSummary | None:
        """Look up an active person by email, phone, or an unambiguous UUID prefix."""
        reference = reference.strip()
        if not reference:
            return None
        if "@" in reference:
            canonical = self.resolve_value(reference, IdentifierType.email)
            if canonical is None:
                canonical = self.resolve_value(reference, IdentifierType.calendar_email)
        else:
            match = storage.find_live_person_id(self._conn_or_raise(), reference)
            canonical = CanonicalID(value=_uuid_from_str(match)) if match else None
            if canonical is None:
                canonical = self.resolve_value(reference, IdentifierType.phone_e164)
        if canonical is None or self.is_forgotten(canonical):
            return None
        return self.get_active_person(canonical)

    def require_person_id(self, reference: str) -> str:
        return str(self.resolve_reference(reference).canonical_id)

    def lookup_person(
        self, reference: str
    ) -> tuple[PersonSummary | None, list[dict[str, str]]]:
        """Return one person, or up to five candidates when a whois lookup is ambiguous."""
        reference = reference.strip()
        if not reference:
            return None, []
        conn = self._conn_or_raise()
        if canonical_id := storage.find_live_person_id(conn, reference):
            return self.get_active_person(CanonicalID(value=_uuid_from_str(canonical_id))), []

        keys = {
            kind.value: normalize_identifier_value(kind, reference)
            for kind in IdentifierType
            if kind != IdentifierType.phone_e164
        }
        if phone := normalize_phone_e164(reference, default_region=self.default_phone_region):
            keys[IdentifierType.phone_e164.value] = phone
        matches = storage.find_live_people_by_lookup_identifier(
            conn, keys, as_of=iso_utc(self._get_now_dt()), limit=5
        )
        if not matches:
            matches = storage.find_live_people_by_lookup_name(conn, reference, limit=5)
        if len(matches) == 1:
            canonical_id, _ = matches[0]
            return self.get_active_person(CanonicalID(value=_uuid_from_str(canonical_id))), []
        return None, [
            {"canonical_id": canonical_id, "preferred_name": name}
            for canonical_id, name in matches
        ]

    def get_lookup_details(self, canonical_id: str) -> dict[str, Any]:
        """Read the stored identifier keys and both kinds of alternate names for whois."""
        conn = self._conn_or_raise()
        facts = self.get_owner_facts(canonical_id)
        return {
            "identifiers": storage.get_identifiers_for_canonical(conn, canonical_id),
            "name_variants": storage.get_name_variants(conn, canonical_id),
            "nicknames": list(dict.fromkeys(f["value"] for f in facts if f["kind"] == "alias")),
            "owner_facts": facts,
        }

    def resolve_reference(self, reference: str) -> PersonSummary:
        """Resolve how a person or agent names someone to exactly one live person.

        Tries a canonical ID (or a prefix of at least one full block), an email, or a phone first,
        then an exact (case-insensitive) preferred name, observed name variant, or owner alias.
        Never guesses: zero matches raises ``PersonNotFoundError``; several raise
        ``AmbiguousReferenceError`` listing the candidates so the caller can pick one.
        """
        person = self.find_person(reference)
        if person is not None:
            return person
        conn = self._conn_or_raise()
        # An email or phone that matched nobody is a miss, never a name to guess with.
        identifier_shaped = "@" in reference or sum(c.isdigit() for c in reference) >= 5
        ids = [] if identifier_shaped else storage.find_live_ids_by_exact_name(conn, reference)
        matches = self._summaries_for_ids(conn, ids)
        forgotten = storage.get_forgotten_ids(conn)
        matches = [m for m in matches if str(m.canonical_id.value) not in forgotten]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise PersonNotFoundError(
                "No active person matches this reference.",
                details={
                    "step": "person_lookup",
                    "user_action": "Search for the person, then use their canonical ID, email, "
                    "or phone.",
                },
            )
        raise AmbiguousReferenceError(
            f"{len(matches)} people match this name.",
            details={
                "step": "person_lookup",
                "user_action": "Pick one of the candidates by canonical ID.",
                "candidates": [
                    {
                        "canonical_id": str(m.canonical_id),
                        "preferred_name": m.preferred_name,
                        "identifiers": [i.value for i in m.identifiers][:5],
                    }
                    for m in matches
                ],
            },
        )

    #: Similar-name pass threshold (0-100 normalized Indel similarity, rapidfuzz ``fuzz.ratio``).
    SIMILAR_NAME_CUTOFF = 85.0

    def find_duplicate_groups(self, *, fuzzy: bool = False) -> list[dict[str, Any]]:
        """Group live people that look like duplicates, strongest evidence first.

        HIGH: a shared email or phone across two canonical people. MEDIUM: an identical
        preferred name. LOW (``fuzzy`` only): similar names. Read-only: merging is the owner's
        decision (see ``same_person.preview_merge``).
        """
        conn = self._conn_or_raise()

        def member(cid: str, name: str) -> dict[str, Any]:
            idents = storage.get_identifiers_for_canonical(conn, cid)
            return {
                "canonical_id": cid,
                "preferred_name": name,
                "emails": [
                    {"value": i["value"], "source": i["source"]}
                    for i in idents
                    if "email" in i["identifier_type"]
                ],
                "phones": [
                    {"value": i["value"], "source": i["source"]}
                    for i in idents
                    if i["identifier_type"] == "phone_e164"
                ],
                "sources": sorted({i["source"] for i in idents}),
            }

        groups: list[dict[str, Any]] = []

        def all_vetoed(ids: list[str]) -> bool:
            """True when the owner already said every pair in the group is different people."""
            pairs = [(x, y) for n, x in enumerate(ids) for y in ids[n + 1 :]]
            return bool(pairs) and all(storage.person_pair_blocked(conn, x, y) for x, y in pairs)

        for facet, finder in (
            ("email_collision", storage.find_email_collisions),
            ("phone_collision", storage.find_phone_collisions),
        ):
            for hit in finder(conn):
                groups.append(
                    {
                        "facet": facet,
                        "confidence": "HIGH",
                        "match_value": hit["value"],
                        "members": [
                            member(cid, name)
                            for cid, name in zip(
                                hit["canonical_ids"], hit["preferred_names"], strict=False
                            )
                        ],
                    }
                )
        names = {p["id"]: p["preferred_name"] for p in storage.get_all_persons(conn)}
        for hit in storage.find_exact_name_dupes(conn):
            groups.append(
                {
                    "facet": "exact_name",
                    "confidence": "MEDIUM",
                    "match_value": hit["preferred_name"],
                    "members": [member(cid, names.get(cid, cid)) for cid in hit["canonical_ids"]],
                }
            )
        if fuzzy:
            from rapidfuzz import fuzz, process

            ids = list(names)
            keys = [names[cid].lower() for cid in ids]
            for i, key in enumerate(keys):
                for _match, score, offset in process.extract(
                    key,
                    keys[i + 1 :],
                    scorer=fuzz.ratio,
                    score_cutoff=self.SIMILAR_NAME_CUTOFF,
                    limit=None,
                ):
                    j = i + 1 + offset
                    if keys[j] == key:
                        continue  # identical names are already the exact_name facet
                    groups.append(
                        {
                            "facet": "name_similarity",
                            "confidence": "LOW",
                            "match_value": f"{score / 100:.2f} similarity",
                            "members": [
                                member(ids[i], names[ids[i]]),
                                member(ids[j], names[ids[j]]),
                            ],
                        }
                    )
        return [
            group
            for group in groups
            if not all_vetoed([member["canonical_id"] for member in group["members"]])
        ]

    def explain_match(self, candidate_id: str) -> dict[str, Any]:
        """Read a stored merge candidate's score, status, reasons and evidence."""
        conn = self._conn_or_raise()
        candidate = storage.get_merge_candidate(conn, candidate_id)
        forgotten = storage.get_forgotten_ids(conn)
        if candidate is not None and {
            str(candidate["a_canonical_id"]),
            str(candidate["b_canonical_id"]),
        } & forgotten:
            candidate = None
        if candidate is None:
            raise CandidateNotFoundError(
                "No merge candidate matches this ID.",
                details={"step": "explain_match", "user_action": "List merge candidates."},
            )
        return candidate

    def assert_fact(
        self, kind: str, person_id: str, *, value: str = "", other_person_id: str | None = None,
        reason: str = "Explicit owner assertion", source: str = "owner",
    ) -> str:
        """Record an owner alias, relationship, or distinct-person assertion."""
        value = value.strip()
        if kind not in ("alias", "relationship", "not_same"):
            raise PeopleError("Choose alias, relationship, or not_same.")
        if kind == "alias" and (not value or other_person_id is not None):
            raise PeopleError("An alias requires a value and one person.")
        if kind == "relationship" and not value:
            raise PeopleError("A relationship requires a label.")
        if kind == "not_same" and (other_person_id is None or value):
            raise PeopleError("A distinct-person assertion requires two people.")
        conn = self._conn_or_raise()
        now = self._get_now()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if kind == "relationship" and other_person_id is None:
                other_person_id = str(self.require_confirmed_owner())
            for key in (person_id, other_person_id):
                if key is not None and not storage.is_live_person(conn, key):
                    raise PersonNotFoundError("Owner facts require active people.")
            if person_id == other_person_id:
                raise PeopleError("An assertion between people requires two distinct IDs.")
            if kind == "not_same":
                storage.record_person_veto(conn, person_id, cast(str, other_person_id), reason, now)
            return storage.write_correction(
                conn, correction_type="owner_fact", entity_canonical_id=person_id,
                entity_b_canonical_id=other_person_id, field=kind, new_value=value or None,
                reason=reason, source=source, now=now,
            )

    def get_owner_facts(self, person_id: str) -> list[dict[str, Any]]:
        """Return owner assertions involving this canonical person."""
        return storage.read_owner_facts(self._conn_or_raise(), person_id)

    def get_person(self, canonical_id: CanonicalID) -> PersonSummary | None:
        """Look up a person by their canonical ID."""
        conn = self._conn_or_raise()
        person = storage.get_person(conn, str(canonical_id.value))
        if person is None:
            return None
        identifiers = self._load_identifiers(conn, person["id"])
        return PersonSummary(
            canonical_id=canonical_id,
            preferred_name=person["preferred_name"],
            identifiers=identifiers,
            entity_kind=EntityKind(person.get("entity_kind") or "person"),
        )

    @log_boundary
    def get_active_person(self, canonical_id: CanonicalID) -> PersonSummary | None:
        """Look up a person only if their row exists AND is active (not merged-away).

        The person-only gate for owner-facing surfaces: an orphaned or merged-away
        canonical id returns None here and must be counted as an aggregate diagnostic,
        never rendered as a raw id.
        """
        conn = self._conn_or_raise()
        person = storage.get_person(conn, str(canonical_id.value))
        if person is None or not storage.is_live_person(conn, str(canonical_id.value)):
            return None
        identifiers = self._load_identifiers(conn, person["id"])
        return PersonSummary(
            canonical_id=canonical_id,
            preferred_name=person["preferred_name"],
            identifiers=identifiers,
            entity_kind=EntityKind(person.get("entity_kind") or "person"),
        )

    @log_boundary
    def get_all_known(self) -> list[PersonSummary]:
        """Return all known resolved persons."""
        conn = self._conn_or_raise()
        persons = storage.get_all_persons(conn)
        summaries: list[PersonSummary] = []
        for person in persons:
            canonical_id = CanonicalID(value=_uuid_from_str(person["id"]))
            identifiers = self._load_identifiers(conn, person["id"])
            summaries.append(
                PersonSummary(
                    canonical_id=canonical_id,
                    preferred_name=person["preferred_name"],
                    identifiers=identifiers,
                    entity_kind=EntityKind(person.get("entity_kind") or "person"),
                )
            )
        return summaries

    @log_boundary
    def search(self, query: str, limit: int = 10) -> list[PersonSummary]:
        """Fuzzy name/text search — returns ranked candidates, best match first."""
        conn = self._conn_or_raise()
        results = (
            self._search_fts(conn, query, limit)
            if self._fts_available
            else self._search_like(conn, query, limit)
        )
        # A prior/corrected name is stored as an observed NAME VARIANT, never as the person's
        # current ``preferred_name`` — and neither search path looked there (FTS indexes
        # preferred_name + identifier_values; the LIKE fallback joins identifiers only). Searching
        # the name Alex last knew someone by therefore returned NOTHING while that exact variant
        # was rendered on the person's own profile: a stranded signal (behavioral UI-003). Variants
        # are a first-class search key; primary matches keep their rank, variants extend the tail.
        results = self._extend_with_name_variant_matches(conn, query, limit, results)
        # Forgotten people never surface through search (RZI-022 read choke-point) so a forgotten
        # name cannot be re-resolved into a card/receipt. resolve() stays pure (below).
        forgotten = storage.get_forgotten_ids(conn)
        if not forgotten:
            return results
        return [s for s in results if str(s.canonical_id.value) not in forgotten]

    # ── person-forget predicate + sink (RZI-022) ──────────────────────────────
    # The ONE forgotten reader (RZI-012), consumed by every derivation channel + read choke-point.
    # resolve()/resolve_batch() stay PURE (they still return the canonical for joins/provenance) —
    # suppression is these separate explicit predicates, never masquerading as unresolved.

    @log_boundary
    def is_forgotten(self, canonical_id: CanonicalID) -> bool:
        """True when the owner has forgotten this canonical identity (tombstone present)."""
        conn = self._conn_or_raise()
        return storage.is_person_forgotten(conn, str(canonical_id.value))

    @log_boundary
    def forgotten_ids(self) -> frozenset[CanonicalID]:
        """The materialize-once exclusion set of every forgotten canonical id."""
        conn = self._conn_or_raise()
        return frozenset(
            CanonicalID(value=_uuid_from_str(cid)) for cid in storage.get_forgotten_ids(conn)
        )

    def forget_epoch(self) -> str:
        """A MONOTONIC stamp of forget/unforget history (never reverts, unlike the set).

        Every forget AND unforget appends a corrections audit row, so the (count, latest stamp)
        pair strictly advances per owner action. Digest consumers need this: the forgotten-SET
        reverts on unforget, so a set-based fingerprint returns to its pre-forget value and
        coalescing/backoff legitimately refuses the regeneration that must rebuild the purged
        derived state (RZI-010/022 — behavioral erase003).
        """
        conn = self._conn_or_raise()
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(applied_at), '') FROM corrections "
            "WHERE correction_type IN ('forget', 'unforget')"
        ).fetchone()
        return f"{int(row[0])}:{row[1]}"

    @log_boundary
    def is_forgotten_identifier(self, identifier: RawIdentifier) -> bool:
        """True when a raw identifier resolves to a forgotten canonical identity.

        Consulted pre-resolution so a re-sync that re-observes a known handle/email/phone under a
        forgotten person cannot resurrect them. Reuses the pure resolve + is_forgotten predicate
        (the identifiers table is itself the suppression set).
        """
        conn = self._conn_or_raise()
        holder = storage.lookup_identifier(
            conn,
            identifier.identifier_type.value,
            normalize(identifier),
            as_of=iso_utc(identifier.observed_at),
        )
        return holder is not None and storage.is_person_forgotten(conn, holder)

    @log_boundary
    def get_forgotten(self) -> list[ForgetRecord]:
        """The shared forget/list read-model — one ForgetRecord per forgotten person."""
        conn = self._conn_or_raise()
        records: list[ForgetRecord] = []
        for row in storage.get_forgotten_persons(conn):
            records.append(
                ForgetRecord(
                    canonical_id=CanonicalID(value=_uuid_from_str(row["id"])),
                    label=self._display_safe_label(conn, row["id"], row["preferred_name"]),
                    forgotten_at=datetime.fromisoformat(row["forgotten_at"]),
                    reason=row["forgotten_reason"],
                    scope=ForgetScope(row["forgotten_scope"] or "whole_person"),
                )
            )
        return records

    def _display_safe_label(self, conn: sqlite3.Connection, person_id: str, name: str) -> str:
        """A display-safe label: the preferred name if human, else an opaque domain-scoped label."""
        clean = (name or "").strip()
        opaque_prefix = clean.lower().startswith(("u0", "someone"))
        raw_identifier = "@" in clean or is_opaque_identity_name(clean)
        if clean and not raw_identifier and not opaque_prefix:
            return clean
        # Fall back to an opaque domain-scoped label — never a raw identifier.
        rows = conn.execute(
            "SELECT value FROM identifiers WHERE canonical_id = ? "
            "AND identifier_type IN ('email', 'slack_email') LIMIT 1",
            (person_id,),
        ).fetchone()
        if rows and "@" in str(rows[0]):
            return f"Someone from {str(rows[0]).split('@', 1)[1]}"
        return "Someone you asked me to forget"

    @log_boundary
    def forget_person(
        self,
        canonical_id: CanonicalID,
        *,
        reason: str | None,
        scope: ForgetScope,
        now: datetime,
    ) -> ForgetRecord:
        """Tombstone a person (ForgetSink). Owner → fail-closed; idempotent (RZI-010/RZI-022)."""
        conn = self._conn_or_raise()
        person_id = str(canonical_id.value)
        owner_id = self.get_owner_id()
        if owner_id is not None and str(owner_id.value) == person_id:
            raise OwnerCannotBeForgottenError(
                "The owner identity can never be forgotten.",
                details={
                    "canonical_id": person_id,
                    "user_action": "Pick a non-owner person to forget.",
                },
            )
        person = storage.get_person(conn, person_id)
        if person is None:
            raise PersonNotFoundError(
                f"Person not found: {person_id}",
                details={"canonical_id": person_id},
            )
        now_iso = now.astimezone(UTC).isoformat()
        with conn:
            storage.set_person_forgotten(
                conn,
                person_id,
                forgotten_at=now_iso,
                reason=reason,
                scope=scope.value,
                now=now_iso,
            )
            storage.write_correction(
                conn,
                correction_type="forget",
                entity_canonical_id=person_id,
                reason=reason or "owner forgot this person",
                source="forget",
                now=now_iso,
                new_value=scope.value,
            )
        logger.info("person_forgotten", extra={"canonical_id": person_id, "scope": scope.value})
        return ForgetRecord(
            canonical_id=canonical_id,
            label=self._display_safe_label(conn, person_id, person["preferred_name"]),
            forgotten_at=now,
            reason=reason,
            scope=scope,
        )

    @log_boundary
    def unforget_person(self, canonical_id: CanonicalID, *, now: datetime) -> None:
        """Clear the tombstone (ForgetSink). Not-forgotten → typed error; idempotent otherwise."""
        conn = self._conn_or_raise()
        person_id = str(canonical_id.value)
        if not storage.is_person_forgotten(conn, person_id):
            raise NotForgottenError(
                f"Person is not currently forgotten: {person_id}",
                details={"canonical_id": person_id},
            )
        now_iso = now.astimezone(UTC).isoformat()
        with conn:
            storage.clear_person_forgotten(conn, person_id, now=now_iso)
            storage.write_correction(
                conn,
                correction_type="unforget",
                entity_canonical_id=person_id,
                reason="owner undid a person forget",
                source="forget",
                now=now_iso,
            )
        logger.info("person_unforgotten", extra={"canonical_id": person_id})

    # ── Merge history and split ───────────────────────────────────────────────

    def get_merge_history(self, contact_id: str) -> list[dict[str, Any]]:
        """Return all merge_log rows where contact_id appears in source_identifiers_snapshot."""
        conn = self._conn_or_raise()
        all_rows = storage.get_all_merge_log_rows(conn)
        results: list[dict[str, Any]] = []
        for row in all_rows:
            snapshot = row["source_identifiers_snapshot"]
            if snapshot and contact_id in snapshot:
                results.append(row)
        return results

    def merges_since(self, min_seq: int) -> list[dict[str, Any]]:
        """The downstream merge feed: typed events with ``seq > min_seq``, oldest first.

        Downstream stores (relationships, perception) keep a watermark — the last ``seq`` they
        applied — and repoint their own rows as people merge. Every event has ``seq`` and
        ``event``:

        - ``merge``: ``merged_from`` became ``merged_into``.
        - ``undo``: the merge ``undoes_seq`` was reversed; ``restored`` is a person again,
          separate from ``survivor``. Sent only to a consumer whose watermark is at or past
          that merge; a consumer that never read the merge is not shown it at all, so an
          incremental consumer and one starting from zero end in the same state. Reverse what
          that merge event caused (rows attributed to it), not everything on the survivor.
        - ``rebuild``: the store was rebuilt and every canonical ID re-minted; discard what
          was derived from earlier events. Earlier events are no longer sent.
        """
        return storage.merge_feed_since(self._conn_or_raise(), int(min_seq))

    def split_person(self, canonical_id: str, contact_ids_to_split_off: list[str]) -> str:
        """Re-point a subset of contact IDs to a new canonical person.

        Returns the new canonical ID string.

        Raises:
            PersonNotFoundError: canonical_id does not exist.
            InvalidSplitError: contact_ids_to_split_off is empty or would empty the original.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        with conn:
            new_id = merge_ops.split_person(conn, canonical_id, contact_ids_to_split_off, now)
            storage.refresh_fts_for_person(conn, canonical_id, self._fts_available)
            storage.refresh_fts_for_person(conn, new_id, self._fts_available)
            return new_id

    # ── Merge review API ──────────────────────────────────────────────────────

    def accept_merge(
        self,
        candidate_id: str,
        *,
        source: str = "owner",
        confirmation_token: str | None = None,
        precondition: Callable[[], None] | None = None,
    ) -> CanonicalID:
        """Accept a pending merge candidate, execute the merge, and return the winner.

        ``source`` (``cli``, ``mcp``, …) and the confirmation token, if the caller previewed
        the merge, are recorded on the merge event. ``precondition`` runs under the write
        lock before anything is read or written (a caller re-validates its token there); if
        it raises, nothing is merged.

        Raises:
            CandidateNotFoundError: candidate_id does not exist.
            InvalidCandidateStateError: candidate is not in 'pending' status.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if precondition is not None:
                precondition()
            winner_id = merge_ops.accept_merge(
                conn,
                candidate_id,
                "accept_merge",
                now,
                self._fts_available,
                source=source,
                confirmation_token=confirmation_token,
            )
        return CanonicalID(value=_uuid_from_str(winner_id))

    def reject_merge(self, candidate_id: str) -> None:
        """Reject a pending merge candidate and insert veto pairs.

        Raises:
            CandidateNotFoundError: candidate_id does not exist.
            InvalidCandidateStateError: candidate is not in 'pending' status.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            merge_ops.reject_merge(conn, candidate_id, now)

    def get_pending_candidates(self) -> list[dict[str, Any]]:
        """Return all pending merge candidates ordered by score DESC."""
        conn = self._conn_or_raise()
        return storage.get_pending_candidates(conn)

    def get_deferred_candidates(self) -> list[dict[str, Any]]:
        """Open candidates the owner skipped (status ``asked``), in review order."""
        return storage.get_pending_candidates(self._conn_or_raise(), status="asked")

    def defer_candidate(self, candidate_id: str) -> None:
        """Park an open candidate as ``asked``: still answerable, reviewed after pending ones.

        Raises:
            CandidateNotFoundError: candidate_id does not exist.
            InvalidCandidateStateError: the candidate was already decided.

        """
        candidate = self.explain_match(candidate_id)
        if candidate["status"] not in ("pending", "asked"):
            raise InvalidCandidateStateError(
                f"This suggestion was already decided (status: {candidate['status']}).",
                details={"step": "defer_candidate", "user_action": "List the open suggestions."},
            )
        conn = self._conn_or_raise()
        with conn:
            storage.update_candidate_status(conn, candidate_id, "asked")

    def get_name_variants(self, canonical_id: str) -> list[dict[str, Any]]:
        """Return all observed name variants for a canonical, ordered by observed_count DESC.

        Raises:
            PersonNotFoundError: canonical_id does not exist.

        """
        conn = self._conn_or_raise()
        person = storage.get_person(conn, canonical_id)
        if person is None:
            raise PersonNotFoundError(
                f"Canonical ID not found: {canonical_id}",
                details={"canonical_id": canonical_id},
            )
        return storage.get_name_variants(conn, canonical_id)

    # ── Corrections write API ─────────────────────────────────────────────────

    def correct_person(
        self,
        person_id: str,
        field: str,
        value: str,
        reason: str,
        source: str,
    ) -> str:
        """Update a correctable field on a person. Returns correction_id.

        Allowed fields: 'preferred_name'.
        For sphere corrections use the relationship engine.

        Raises:
            PersonNotFoundError: person_id not found or inactive.
            PeopleError: field not in allowed set.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        person = storage.get_person(conn, person_id)
        if person is None or not person.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {person_id}",
                details={"canonical_id": person_id, "user_action": "Check the canonical_id."},
            )
        old_value = str(person.get(field, ""))
        with conn:
            storage.update_person_field(conn, person_id, field, value, now)
            storage.refresh_fts_for_person(conn, person_id, self._fts_available)
            correction_id = storage.write_correction(
                conn,
                correction_type="identity",
                entity_canonical_id=person_id,
                reason=reason,
                source=source,
                now=now,
                field=field,
                old_value=old_value,
                new_value=value,
            )
        logger.info(
            "person_corrected",
            extra={"canonical_id": person_id, "field": field, "correction_id": correction_id},
        )
        return correction_id

    def assert_entity_kind(
        self,
        person_id: str,
        entity_kind: str,
        reason: str,
        source: str,
    ) -> str:
        """Owner reclassification person↔organization↔service. Returns correction_id.

        Durable through recompute and reset-reproject: the assertion is written to the
        ``entity_kind_assertions`` ledger (which ``reset_identity_projection`` never
        clears) and re-applied by every reclassify pass, so the classifier can never
        overrule the owner.

        Raises:
            PersonNotFoundError: person_id not found or inactive.
            PeopleError: entity_kind not a valid EntityKind value.

        """
        try:
            kind = EntityKind(entity_kind)
        except ValueError as exc:
            from universal_contacts.errors import PeopleError

            raise PeopleError(
                f"Invalid entity_kind: {entity_kind!r}",
                details={
                    "entity_kind": entity_kind,
                    "allowed": [k.value for k in EntityKind],
                    "user_action": "Use one of: person, organization, service.",
                },
            ) from exc
        conn = self._conn_or_raise()
        now = self._get_now()
        person = storage.get_person(conn, person_id)
        if person is None or not person.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {person_id}",
                details={"canonical_id": person_id, "user_action": "Check the canonical_id."},
            )
        old_value = str(person.get("entity_kind") or "person")
        with conn:
            storage.upsert_entity_kind_assertion(conn, person_id, kind.value, now)
            storage.set_person_entity_kind(conn, person_id, kind.value, "owner", now)
            correction_id = storage.write_correction(
                conn,
                correction_type="entity_kind",
                entity_canonical_id=person_id,
                reason=reason,
                source=source,
                now=now,
                field="entity_kind",
                old_value=old_value,
                new_value=kind.value,
            )
        logger.info(
            "entity_kind_asserted",
            extra={
                "canonical_id": person_id,
                "entity_kind": kind.value,
                "correction_id": correction_id,
            },
        )
        return correction_id

    @log_boundary
    def reclassify_entity_kinds(self, now: datetime | None = None) -> dict[str, int]:
        """Stamp the entity-kind facet on every active person (classifier + owner ledger).

        Owner assertions always win; the classifier only ever writes rows it owns
        (``entity_kind_source`` is NULL or 'classifier'). Runs after every projection
        beat, so a reset rebuild re-applies both classifier results and owner assertions.
        """
        conn = self._conn_or_raise()
        now_str = (now or self._get_now_dt()).isoformat()
        counts = {
            "scanned": 0, "owner_asserted": 0, "organization": 0, "service": 0,
            "held_for_review": 0,
        }
        with conn:
            counts["held_for_review"] = self._apply_inherited_owner_assertions(conn, now_str)
            # An assertion made on a person since merged away counts for the survivor.
            assertions, _held = storage.effective_entity_kind_assertions(conn)
            for person in storage.list_persons_for_classification(conn):
                counts["scanned"] += 1
                person_id = str(person["id"])
                asserted, inherited = assertions.get(person_id, (None, False))
                if asserted is not None:
                    stamp = "owner_lineage" if inherited else "owner"
                    if person["entity_kind"] != asserted or person["entity_kind_source"] != stamp:
                        storage.set_person_entity_kind(conn, person_id, asserted, stamp, now_str)
                    counts["owner_asserted"] += 1
                    continue
                if person["entity_kind_source"] == "owner":
                    # An owner stamp without a ledger row cannot happen via assert_entity_kind;
                    # treat the column as authoritative rather than letting the classifier
                    # overrule what the owner said.
                    counts["owner_asserted"] += 1
                    continue
                identifiers = self._load_identifiers(conn, person_id)
                kind = classify_entity_kind(str(person["preferred_name"]), identifiers)
                if kind is not EntityKind.person:
                    counts[kind.value] += 1
                if person["entity_kind"] != kind.value:
                    storage.set_person_entity_kind(
                        conn, person_id, kind.value, "classifier", now_str
                    )
        logger.info("entity_kinds_reclassified", extra=dict(counts))
        return counts

    def _apply_inherited_owner_assertions(self, conn: sqlite3.Connection, now: str) -> int:
        """Make the owner's assertions on absorbed people count for their survivor.

        A preferred-name correction or entity-kind assertion stays attached to the id it was
        made on. The survivor takes an unopposed one; a disagreement inside the lineage is
        held (nothing is applied, and what an earlier pass applied is withdrawn); when the
        lineage stops asserting — an undo — the survivor gets back exactly what it had.
        Every change is an audit row, which is also the record of the value to restore.
        Returns how many people have assertions held for review.
        """
        held_people: set[str] = set()
        for person_id in storage.inherited_name_targets(conn):
            name, inherited, held = storage.effective_owner_preferred_name(conn, person_id)
            if held:
                held_people.add(person_id)
            if not storage.is_live_person(conn, person_id):
                continue
            current = str((storage.get_person(conn, person_id) or {})["preferred_name"])
            standing = storage.standing_inherited(conn, person_id, "inherited_name")
            if inherited and name is not None and name != current:
                self._record_inherited(conn, person_id, "inherited_name", current, name, now)
                storage.update_preferred_name(conn, person_id, name)
            elif name is None and standing is not None and current == standing[1]:
                self._record_inherited(
                    conn, person_id, "inherited_name_withdrawn", current, standing[0], now
                )
                storage.update_preferred_name(conn, person_id, standing[0])
            else:
                continue
            storage.refresh_fts_for_person(conn, person_id, self._fts_available)

        applied, held_kinds = storage.effective_entity_kind_assertions(conn)
        held_people |= held_kinds
        for person_id, (kind, inherited) in applied.items():
            stamp = storage.entity_kind_stamp(conn, person_id)
            if (
                inherited
                and storage.is_live_person(conn, person_id)
                and stamp != (kind, "owner_lineage")
            ):
                self._record_inherited(
                    conn, person_id, "inherited_entity_kind", json.dumps(stamp), kind, now
                )
                storage.set_person_entity_kind(conn, person_id, kind, "owner_lineage", now)
        for person_id in storage.persons_with_entity_kind_source(conn, "owner_lineage"):
            if applied.get(person_id, ("", False))[1]:
                continue
            # The lineage no longer asserts it: the row gets back the stamp it had before.
            stamp_now = storage.entity_kind_stamp(conn, person_id)
            before = storage.standing_inherited(conn, person_id, "inherited_entity_kind")
            kind_before, source_before = json.loads((before or ('["person", null]', ""))[0])
            self._record_inherited(
                conn, person_id, "inherited_entity_kind_withdrawn", stamp_now[0], kind_before, now
            )
            storage.restore_entity_kind_stamp(conn, person_id, kind_before, source_before)
        if held_people:
            logger.warning("owner_assertions_held_for_review", extra={"people": len(held_people)})
        return len(held_people)

    @staticmethod
    def _record_inherited(
        conn: sqlite3.Connection, person_id: str, kind: str, old: str, new: str, now: str
    ) -> None:
        storage.write_correction(
            conn,
            correction_type=kind,
            entity_canonical_id=person_id,
            reason="owner assertion read through merge lineage",
            source="merge_lineage",
            now=now,
            field="entity_kind" if "entity_kind" in kind else "preferred_name",
            old_value=old,
            new_value=new,
            corrected_by="system",
        )

    def classification_watermark(self) -> str:
        """Entity-kind state watermark — changes whenever any reclassification lands."""
        return storage.classification_watermark(self._conn_or_raise())

    @log_boundary
    def list_identifier_rows(self, canonical_id: str) -> list[dict[str, str]]:
        """List a person's identifiers with their opaque row id (``{id, identifier_type, value}``).

        The row id is the correction handle the product dossier needs so remove/split can target a
        specific identifier row (both keyed on ``identifiers.seq``). It is an opaque action handle,
        not PII — used only as a correction target, never displayed (RZI-008-safe).
        """
        return storage.get_identifier_rows_with_id(self._conn_or_raise(), canonical_id)

    def add_identifier(
        self,
        person_id: str,
        identifier_type: str,
        identifier_value: str,
        reason: str,
        source: str,
    ) -> str:
        """Add an identifier to a person. Returns correction_id.

        Raises:
            PersonNotFoundError: person_id not found or inactive.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        person = storage.get_person(conn, person_id)
        if person is None or not person.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {person_id}",
                details={"canonical_id": person_id},
            )
        if identifier_type == IdentifierType.phone_e164:
            parsed = normalize_phone_e164(identifier_value, default_region=self.default_phone_region)
            if parsed is None:
                raise PeopleError("Enter a phone number in the store's region or in E.164 format.")
            identifier_value = parsed
        raw_ident = RawIdentifier(
            identifier_type=IdentifierType(identifier_type),
            value=identifier_value,
            source=source,
            observed_at=self._get_now_dt(),
        )
        norm_val = normalize(raw_ident)
        if not is_usable_key(str(identifier_type), norm_val):
            raise PeopleError(
                "That value is not a usable identifier of this type. Nothing was changed.",
                details={
                    "step": "add_identifier",
                    "identifier_type": str(identifier_type),
                    "user_action": "Check the value for typos (an email needs a full "
                    "address such as name@example.com) and try again.",
                },
            )
        holder = storage.open_identifier_holder(conn, identifier_type, norm_val)
        if holder is not None and storage.is_person_forgotten(conn, holder):
            # The value stays bound to the tombstone; the forgotten person is never named.
            raise IdentifierConflictError(
                "This identifier belongs to someone you asked to forget. Nothing was changed.",
                details={
                    "step": "add_identifier",
                    "user_action": "To use it again, unforget that person first (list the "
                    "forgotten people, then unforget); otherwise leave it off this person.",
                },
            )
        if holder is not None and holder != person_id:
            raise IdentifierConflictError(
                "Another person already has this identifier. Nothing was changed.",
                details={
                    "step": "add_identifier",
                    "holder_canonical_id": holder,
                    "user_action": "If they are the same person, merge them (propose_merge, "
                    "then merge_people). Otherwise remove it from the other person first.",
                },
            )
        with conn:
            storage.insert_identifier(
                conn,
                person_id,
                identifier_type,
                identifier_value,
                norm_val,
                source,
                now,
            )
            storage.refresh_fts_for_person(conn, person_id, self._fts_available)
            # NORMALIZED value in the audit row (see remove_identifier): an explicit add
            # supersedes any standing removal of the same identity key, latest-wins.
            correction_id = storage.write_correction(
                conn,
                correction_type="identifier_add",
                entity_canonical_id=person_id,
                reason=reason,
                source=source,
                now=now,
                field=identifier_type,
                new_value=norm_val,
            )
        logger.info(
            "identifier_added",
            extra={
                "canonical_id": person_id,
                "type": identifier_type,
                "correction_id": correction_id,
            },
        )
        return correction_id

    @log_boundary
    def retract_absent_source_records(
        self,
        identifier_type: IdentifierType,
        seen_values: Collection[str],
        now: datetime,
    ) -> int:
        """Drop ``identifier_type`` rows absent from a COMPLETE source read (IdentitySink).

        A deleted Contacts card used to live on forever as an ``apple_contact_id`` identifier, so
        the product kept presenting a source record that no longer exists (caught by the ERASE-005
        behavioral scenario, 2026-08-27). This retracts the stale source-record pointer ONLY —
        derived identity (names, emails, phones) and calendar-derived history are untouched, since
        those were genuinely observed and the calendar is a different authorized source.

        Source truth, not an owner correction: no ``identifier_remove`` row is written, so the
        standing-removal guard is untouched and a re-created card re-links normally (RZI-023 is
        about OWNER decisions; this is the provider's own state). Idempotent — a second call with
        the same complete read removes zero.
        """
        del now  # retraction is set-difference over a complete read, not time-scoped
        conn = self._conn_or_raise()
        seen = {str(v) for v in seen_values}
        rows = conn.execute(
            "SELECT seq, canonical_id, value FROM identifiers WHERE identifier_type = ?",
            (identifier_type.value,),
        ).fetchall()
        stale = [(int(r[0]), str(r[1])) for r in rows if str(r[2]) not in seen]
        if not stale:
            return 0
        with conn:
            conn.executemany(
                "DELETE FROM identifiers WHERE seq = ?", [(seq,) for seq, _cid in stale]
            )
            # The identifier set is what the resolver decides on — invalidate the replay cache for
            # every touched canonical so the next assertion re-resolves honestly.
            storage.invalidate_identity_projections_for_canonicals(
                conn, sorted({cid for _seq, cid in stale})
            )
        logger.info(
            "source_records_retracted",
            extra={
                "identifier_type": identifier_type.value,
                "removed": len(stale),
                "seen_records": len(seen),
            },
        )
        return len(stale)

    def set_preferred_name(self, person_id: str, name: str) -> None:
        """Set a person's preferred (display) name — what the owner asked to be called.

        Raises ``PersonNotFoundError`` if the person is missing/inactive.
        """
        conn = self._conn_or_raise()
        person = storage.get_person(conn, person_id)
        if person is None or not person.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {person_id}",
                details={"canonical_id": person_id},
            )
        with conn:
            storage.update_preferred_name(conn, person_id, name)
            storage.refresh_fts_for_person(conn, person_id, self._fts_available)
        logger.info("preferred_name_set", extra={"canonical_id_prefix": person_id[:8]})

    def _activate_directory_matches(
        self, missed_signals: list[IdentitySignal], now: datetime
    ) -> int:
        """Activate directory cards matching newly-missed identifiers (any-source pull)."""
        conn = self._conn_or_raise()
        seen: set[tuple[str, str]] = set()
        activated = 0
        self._in_directory_activation = True
        try:
            for signal in missed_signals:
                for ident in signal.identifiers:
                    key = (ident.identifier_type.value, ident.value)
                    if key in seen or ident.identifier_type == IdentifierType.apple_contact_id:
                        continue
                    seen.add(key)
                    normalized = resolution.normalize_identifier(ident)
                    for card in storage.find_directory_cards_by_identifier(
                        conn, ident.identifier_type.value, normalized
                    ):
                        if card["activated_canonical_id"] is None and self._activate_card(
                            card["source"], card["card_id"], "interaction", now
                        ):
                            activated += 1
        finally:
            self._in_directory_activation = False
        return activated

    # ── Raw directory index + activation (first-run-critical-path D1/D2) ────────────

    def upsert_directory_cards(self, cards: list[Any], now: datetime) -> Any:
        """Upsert one complete read's cards into the raw index — data, never People.

        Chunked commits (D7 grain), digest-gated per card, then the interaction-activation
        join: any unactivated card whose identifiers intersect ALREADY-KNOWN person
        identifiers activates immediately (the certified healing path — a temp calendar
        person's card arriving links + heals through normal resolution).
        """
        from universal_contacts.schemas.directory import DirectoryUpsertSummary
        from universal_contacts.schemas.identity import RawIdentifier

        conn = self._conn_or_raise()
        stamp = iso_utc(now)
        changed = 0
        changed_activated: list[tuple[str, str]] = []
        for start in range(0, len(cards), PROJECTION_COMMIT_BATCH):
            chunk = cards[start : start + PROJECTION_COMMIT_BATCH]
            with conn:
                for card in chunk:
                    normalized: list[tuple[str, str, str]] = []
                    for ident in card.identifiers:
                        raw = RawIdentifier(
                            identifier_type=ident.identifier_type,
                            value=ident.value,
                            source=card.source,
                            observed_at=now,
                        )
                        normalized.append(
                            (
                                ident.identifier_type.value,
                                ident.value,
                                resolution.normalize_identifier(raw),
                            )
                        )
                    row_before = storage.directory_card_row(conn, card.source, card.card_id)
                    if storage.upsert_directory_card(conn, card, normalized, stamp):
                        changed += 1
                        if row_before is not None and row_before["activated_canonical_id"]:
                            changed_activated.append((card.source, card.card_id))
        # A CHANGED card that is already activated re-asserts so the edit reaches the canonical
        # (new phone/email lands; the shared-key dispute/candidate machinery runs) — card edits
        # propagate to People; dormant edits stay index-only.
        for source, card_id in changed_activated:
            self._reassert_activated_card(source, card_id, now)
        activated, activation_remaining = self.activate_interaction_matching_cards(now)
        summary = DirectoryUpsertSummary(
            cards=len(cards), changed=changed, removed=0, activated_by_interaction=activated
        )
        logger.info(
            "directory_upsert_complete",
            extra={
                "cards": summary.cards,
                "changed": summary.changed,
                "activated_by_interaction": activated,
                "activation_remaining": activation_remaining,
            },
        )
        return summary

    def retract_absent_directory_cards(
        self, source: str, seen_card_ids: set[str], now: datetime
    ) -> int:
        """Deletion truth for ONE source's index rows (source-scoped, audit finding 5)."""
        conn = self._conn_or_raise()
        with conn:
            removed = storage.remove_absent_directory_cards(conn, source, seen_card_ids)
        if removed:
            logger.info("directory_cards_removed", extra={"removed": removed})
        return removed

    def activate_interaction_matching_cards(
        self, now: datetime, limit: int = 500, max_batches: int = 4
    ) -> tuple[int, int]:
        """Activate unactivated cards matching known people — BOUNDED PER CALL (D2, finding 3).

        Starts with the stamp-repair pass: a split/merge/forget can strand a card's activation
        stamp on the wrong canonical — clearing stale stamps lets this join re-activate the
        card so the restored person re-earns its identifiers and observed name (FIX-003).

        Returns ``(activated, remaining)``. One call processes at most ``max_batches x limit``
        cards, then reports the honest remaining count over the SAME eligible join — never one
        unbounded synchronous drain (RZI-037 clause 3). Continuation is durable structurally:
        activation removes a card from the eligible join, so the join IS the durable cursor —
        any later pass (next sync, next first-run loop, a restart) resumes exactly. A full
        batch yielding zero activations stops loudly (never an infinite loop).
        """
        conn = self._conn_or_raise()
        with conn:
            cleared = storage.clear_stale_activation_stamps(conn, as_of=iso_utc(now))
        if cleared:
            logger.info("directory_activation_stamps_repaired", extra={"cleared": cleared})
        total = 0
        for _ in range(max(1, max_batches)):
            card_keys = storage.unactivated_cards_matching_known_identifiers(conn, limit)
            if not card_keys:
                break
            batch_activated = 0
            for source, card_id in card_keys:
                if self._activate_card(source, card_id, "interaction", now) is not None:
                    batch_activated += 1
            total += batch_activated
            logger.info(
                "directory_interaction_activation_batch",
                extra={"batch": len(card_keys), "activated": batch_activated},
            )
            if batch_activated == 0:
                logger.warning(
                    "directory_interaction_activation_stalled",
                    extra={"remaining_matches": len(card_keys)},
                )
                break
            if len(card_keys) < limit:
                break
        remaining = storage.count_unactivated_cards_matching_known_identifiers(conn)
        if remaining:
            logger.info(
                "directory_interaction_activation_remaining",
                extra={"activated": total, "remaining": remaining},
            )
        return total, remaining

    def activate_relation_web(self, now: datetime) -> int:
        """Activate the cards the Me card's relations NAME (the relation-web seed, D1).

        Bounded and deliberate: only the owner's own card's relation names participate —
        family with no digital trail still exists for special dates, nobody else does.
        UNIQUE-MATCH ONLY (first-run-integrity-hardening, audit finding 4): a display name is
        not an identity — a relation name matching exactly ONE dormant card auto-activates;
        two or more matches park as confirmable family suggestions (sticky per card+name) and
        NONE auto-activate.
        """
        import hashlib
        import sqlite3 as _sqlite3

        conn = self._conn_or_raise()
        me_rows = conn.execute(
            "SELECT card_id, relation_labels, relation_names FROM directory_cards WHERE is_me = 1"
        ).fetchall()
        # name (casefolded) -> the me-card's relation LABEL for it (first label wins).
        relation_by_name: dict[str, str] = {}
        for row in me_rows:
            try:
                pairs = storage.relation_pairs(
                    {"relation_labels": row[1], "relation_names": row[2]}
                )
            except (TypeError, ValueError):
                continue
            for label, name in pairs:
                key = name.strip().casefold()
                if key:
                    relation_by_name.setdefault(key, label or "related")
        if not relation_by_name:
            return 0
        card_rows = conn.execute(
            """SELECT source, card_id, display_name FROM directory_cards
               WHERE activated_canonical_id IS NULL AND is_me = 0
               ORDER BY source, card_id"""
        ).fetchall()
        matches: dict[str, list[tuple[str, str, str]]] = {}
        for source, card_id, display_name in card_rows:
            key = (display_name or "").strip().casefold()
            if key in relation_by_name:
                matches.setdefault(key, []).append((source, card_id, display_name or ""))
        activated = 0
        parked = 0
        for key, candidates in matches.items():
            label = relation_by_name[key]
            if len(candidates) == 1:
                self._activate_card(candidates[0][0], candidates[0][1], "relation_seed", now)
                activated += 1
                continue
            for source, card_id, display_name in candidates:
                digest = hashlib.sha256(
                    f"relation_seed_ambiguous:{key}:{card_id}".encode()
                ).hexdigest()
                try:
                    if storage.upsert_family_candidate(
                        conn,
                        card_id=card_id,
                        source=source,
                        display_name=display_name,
                        suggested_relation=label,
                        score=0.5,
                        evidence={
                            "provenance": "relation_seed_ambiguous",
                            "relation_name": key,
                            "candidate_count": len(candidates),
                        },
                        evidence_digest=digest,
                        now=now.isoformat(),
                    ):
                        parked += 1
                except _sqlite3.IntegrityError:
                    continue  # concurrent duplicate digest — already parked
        conn.commit()
        logger.info(
            "relation_web_seeded", extra={"activated": activated, "parked_ambiguous": parked}
        )
        return activated

    def _signal_from_card_row(self, row: dict[str, Any], now: datetime) -> Any | None:
        """A faithful IdentitySignal rebuilt from an index card row (activation/re-assert)."""
        from universal_contacts.schemas.evidence import IdentitySignal
        from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

        conn = self._conn_or_raise()
        idents = storage.directory_card_identifiers(conn, row["source"], row["card_id"])
        raw_identifiers = [
            RawIdentifier(
                identifier_type=IdentifierType(i["identifier_type"]),
                value=i["value"],
                source=row["source"],
                observed_at=now,
            )
            for i in idents
        ]
        if not raw_identifiers:
            return None
        display = (row["display_name"] or "").strip()
        return IdentitySignal(
            source=row["source"],
            is_self=bool(row["is_me"]),
            identifiers=raw_identifiers,
            co_occurrence_context="directory card activation",
            display_name=(
                IdentityName(value=display, source=row["source"], confidence=0.95)
                if display
                else None
            ),
            observed_at=now,
        )

    def _reassert_activated_card(self, source: str, card_id: str, now: datetime) -> None:
        """Re-assert a changed, already-activated card so its edits reach the canonical."""
        conn = self._conn_or_raise()
        row = storage.directory_card_row(conn, source, card_id)
        if row is None:
            return
        signal = self._signal_from_card_row(row, now)
        if signal is not None:
            self.assert_identities([signal])

    def _activate_card(
        self, source: str, card_id: str, provenance: str, now: datetime
    ) -> str | None:
        """Mint/link the canonical person for ONE directory card via normal resolution."""

        conn = self._conn_or_raise()
        row = storage.directory_card_row(conn, source, card_id)
        if row is None or row["activated_canonical_id"] is not None:
            return row["activated_canonical_id"] if row else None
        display = (row["display_name"] or "").strip()
        signal = self._signal_from_card_row(row, now)
        if signal is None:
            return None
        # The card's OWN activation assert must not re-enter the pull hook: the stamp lands
        # after resolution, so the hook would see this same card as unactivated and activate
        # it twice (a double name-variant observation — caught by GOLD-022).
        was_activating = self._in_directory_activation
        self._in_directory_activation = True
        try:
            resolved = self.assert_identities([signal])
        finally:
            self._in_directory_activation = was_activating
        # assert_identities returns exactly one canonical per signal (or raises).
        canonical = str(resolved[0])
        with conn:
            # A previously-demoted person re-entering the owner's life revives (D12) —
            # forget stays tombstoned (revive refuses forgotten rows).
            storage.revive_person_row(conn, canonical, iso_utc(now))
            storage.mark_directory_card_activated(
                conn, source, card_id, canonical, provenance, iso_utc(now)
            )
            # The activation beat runs the near-duplicate name review the bulk path used
            # to produce at assert time (Cathy/Kathy) — candidates only, never a merge.
            if display:
                resolution.queue_activation_name_review(conn, canonical, display, iso_utc(now))
        logger.info(
            "directory_card_activated",
            extra={"provenance": provenance, "card_id_prefix": card_id[:8]},
        )
        return canonical

    def find_or_activate_person(
        self, identifier_type: Any, value: str, now: datetime
    ) -> dict[str, Any]:
        """THE pull-driven activation primitive (D2): identifier → person | directory | none.

        Deterministic and inline-fast: (1) an already-known identifier resolves to its
        canonical; (2) a directory hit activates the card(s) through normal resolution
        (a shared hard key merges split cards by construction); (3) no hit returns
        ``matched="none"`` — the caller proceeds with its existing canonical-from-interaction
        or typed-held behavior. Never blocks, never calls a model.
        """
        from universal_contacts.schemas.identity import RawIdentifier

        conn = self._conn_or_raise()
        raw = RawIdentifier(
            identifier_type=identifier_type, value=value, source="lookup", observed_at=now
        )
        normalized = resolution.normalize_identifier(raw)
        type_str = (
            identifier_type.value if hasattr(identifier_type, "value") else str(identifier_type)
        )
        canonical = storage.lookup_identifier(conn, type_str, normalized, as_of=iso_utc(now))
        if canonical is not None and storage.is_person_forgotten(conn, canonical):
            # A forgotten holder is no match, and their value activates nothing.
            return {"canonical_id": None, "matched": "none", "activated_card_ids": []}
        if canonical is not None:
            with conn:
                # A demoted person re-appearing revives (D12); forgotten rows stay suppressed.
                if storage.revive_person_row(conn, canonical, iso_utc(now)):
                    storage.restamp_cards_for_canonical(conn, canonical)
            return {"canonical_id": canonical, "matched": "canonical", "activated_card_ids": []}
        cards = storage.find_directory_cards_by_identifier(conn, type_str, normalized)
        activated_ids: list[str] = []
        result_canonical: str | None = None
        for card in cards:
            # Never None here: the card row exists (it was just joined), carries at least the
            # identifier it was found by, and activation returns a canonical per signal.
            got = self._activate_card(card["source"], card["card_id"], "interaction", now)
            activated_ids.append(card["card_id"])
            result_canonical = result_canonical or got
        if result_canonical is not None:
            return {
                "canonical_id": result_canonical,
                "matched": "directory",
                "activated_card_ids": activated_ids,
            }
        return {"canonical_id": None, "matched": "none", "activated_card_ids": []}

    @log_boundary
    def record_identifier_release(
        self,
        identifier_type: IdentifierType,
        value: str,
        boundary_at: datetime,
        now: datetime,
        reason: str = "owner-recorded release",
        source: str = "owner",
    ) -> dict[str, Any]:
        """End a REAL tenure: close the value's open interval at ``boundary_at``, keep history.

        The complement of ``record_identifier_transfer`` with no successor — the address
        simply stops being held. Settled attributions are untouched; the closed interval
        keeps historical as-of resolution working (OWN-004: history is never pulled away).
        Distinct from the ``identifier_remove`` CORRECTION, which retracts a wrong claim and
        deletes the row. Idempotent; audited as ``identifier_release``.
        """
        from universal_contacts.schemas.identifier_ownership import iso_instant
        from universal_contacts.schemas.identity import RawIdentifier as _RI

        conn = self._conn_or_raise()
        probe = _RI(identifier_type=identifier_type, value=value, source=source, observed_at=now)
        normalized = normalize(probe)
        boundary = iso_instant(boundary_at)
        with conn:
            from universal_contacts.schemas.name_inference import EMAIL_FAMILY_IDENTIFIER_TYPES

            if identifier_type.value in EMAIL_FAMILY_IDENTIFIER_TYPES:
                placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
                open_rows = conn.execute(
                    f"SELECT seq, canonical_id, valid_from FROM identifiers "
                    f"WHERE identifier_type IN ({placeholders}) AND normalized_value = ? "
                    "AND valid_until IS NULL",
                    (*EMAIL_FAMILY_IDENTIFIER_TYPES, normalized),
                ).fetchall()
            else:
                open_rows = conn.execute(
                    "SELECT seq, canonical_id, valid_from FROM identifiers "
                    "WHERE identifier_type = ? AND normalized_value = ? AND valid_until IS NULL",
                    (identifier_type.value, normalized),
                ).fetchall()
            if not open_rows:
                return {"status": "not_held", "closed": 0}
            row = open_rows[0]
            stamp = iso_utc(now)
            for row_seq in [r[0] for r in open_rows]:
                cur = conn.execute(
                    "UPDATE identifiers SET valid_until = ?, updated_at = ? WHERE seq = ?",
                    (boundary, stamp, row_seq),
                )
                if cur.rowcount != 1:
                    from universal_contacts.schemas.errors import StorageError

                    raise StorageError(
                        "Identifier release touched an unexpected number of rows.",
                        details={"step": "identifier_release", "rowcount": cur.rowcount},
                    )
            storage.write_correction(
                conn,
                "identifier_release",
                str(row[1]),
                reason,
                source,
                stamp,
                field=identifier_type.value,
                old_value=normalized,
                new_value=boundary,
            )
            # Same replay-cache contract as a transfer: the closed tenure changes what a
            # cached resolution may answer, so the holder's stored outcomes re-resolve.
            storage.invalidate_identity_projections_for_canonicals(conn, [str(row[1])])
        logger.info(
            "identifier_release_recorded",
            extra={"identifier_type": identifier_type.value, "boundary": boundary},
        )
        return {"status": "released", "closed": len(open_rows)}

    @log_boundary
    def record_identifier_transfer(
        self,
        identifier_type: IdentifierType,
        value: str,
        to_canonical_id: str,
        boundary_at: datetime,
        now: datetime,
        reason: str = "owner-recorded ownership transfer",
        source: str = "owner",
    ) -> dict[str, Any]:
        """Record an identifier-ownership boundary (time-sliced-identifier-ownership).

        Closes the prior holder's interval at ``boundary_at`` and opens the successor's — an
        explicitly recorded act, never inferred. Settled attributions are untouched: nothing
        walks backward and re-points rows attributed under the prior interval. Re-recording
        the same boundary is an idempotent no-op; a different date for the same succession is
        a CORRECTION that closes/reopens the intervals and records itself.
        """
        from universal_contacts.schemas.identifier_ownership import iso_instant
        from universal_contacts.schemas.identity import RawIdentifier as _RI

        conn = self._conn_or_raise()
        if storage.get_person(conn, to_canonical_id) is None:
            from universal_contacts.schemas.errors import ResolutionError

            raise ResolutionError(
                "Cannot transfer an identifier to an unknown person.",
                details={
                    "step": "identifier_transfer",
                    "user_action": "Pick an existing person as the new holder.",
                },
            )
        probe = _RI(identifier_type=identifier_type, value=value, source=source, observed_at=now)
        normalized = normalize(probe)
        prior_holder = storage.lookup_identifier(
            conn, identifier_type.value, normalized, as_of=iso_utc(now)
        )
        with conn:
            result = storage.record_identifier_transfer(
                conn,
                identifier_type.value,
                value,
                normalized,
                to_canonical_id,
                iso_instant(boundary_at),
                iso_utc(now),
                source,
                reason,
            )
            # Interval change invalidates stored replay outcomes for BOTH parties: a cached
            # "this value -> prior holder" resolution must never answer for an observation
            # from the successor's tenure (the replay-cache-on-interval-change corner).
            touched = [c for c in (prior_holder, to_canonical_id) if c]
            storage.invalidate_identity_projections_for_canonicals(conn, touched)
        logger.info(
            "identifier_transfer_recorded",
            extra={
                "identifier_type": identifier_type.value,
                "status": result["status"],
                "closed": result["closed"],
                "opened": result["opened"],
            },
        )
        return result

    def activate_card_by_owner_pick(self, card_id: str, now: datetime) -> str | None:
        """Owner search-and-pick activation (D11): deliberate entry, owner provenance.

        Wire-stable: the UI sends the bare card id; the engine resolves its source. Exactly
        one source proceeds; several is a typed ambiguity (fail loud, never guess).
        """
        source = self._resolve_card_source(card_id)
        return self._activate_card(source, card_id, "owner_pick", now)

    def _resolve_card_source(self, card_id: str) -> str:
        conn = self._conn_or_raise()
        sources = storage.directory_card_sources(conn, card_id)
        if len(sources) == 1:
            return sources[0]
        from universal_contacts.errors import PeopleError

        raise PeopleError(
            f"Directory card id resolves to {len(sources)} sources — cannot activate "
            "without a provider qualifier.",
            details={
                "step": "directory_activate",
                "card_sources": sources,
                "user_action": "Pick the person again from search (the entry names its source).",
                "fix_commands": [],
            },
        )

    def demote_person(self, canonical_id: str, now: datetime) -> dict[str, Any]:
        """Return an activated person to the address book (D12): light, reversible, honest.

        Distinct from forget (no tombstone; RZI-022 unchanged): the person leaves every
        owner-facing active read, their directory card's activation stamp clears (so a later
        interaction or owner pick re-activates them cleanly), and raw identifiers/evidence
        remain rebuildable truth. The owner is undemotable.
        """
        conn = self._conn_or_raise()
        owner = self.get_owner_id()
        if owner is not None and str(owner) == canonical_id:
            raise PersonNotFoundError(
                "The owner cannot be demoted.",
                details={
                    "step": "demote_person",
                    "user_action": "The owner identity always remains active.",
                },
            )
        with conn:
            demoted = storage.demote_person_row(conn, canonical_id, iso_utc(now))
            cards_cleared = storage.clear_activation_stamps_for_canonical(conn, canonical_id)
        if demoted == 0:
            raise PersonNotFoundError(
                f"Person not found or already inactive: {canonical_id}",
                details={"canonical_id": canonical_id},
            )
        logger.info(
            "person_demoted",
            extra={"canonical_id_prefix": canonical_id[:8], "cards_cleared": cards_cleared},
        )
        return {"demoted": True, "cards_cleared": cards_cleared}

    # ── Family-candidate suggestions (first-run-critical-path D10) ─────────────────

    #: Suggestion score floor + signal weights (deterministic; correlated evidence collapses
    #: to its strongest single signal, never a naive sum of repeats).
    FAMILY_CANDIDATE_MIN_SCORE = 0.6
    _FAMILY_RELATION_LABEL_WEIGHT = 0.75
    _FAMILY_SHARED_RARE_SURNAME_WEIGHT = 0.6
    _FAMILY_SURNAME_RARITY_MAX = 3  # a surname on ≤N cards counts as rare in the owner's graph

    def compute_family_candidates(self, now: datetime) -> int:
        """Deterministic owner-family suggestion pass over the directory (D10).

        Signals (owner's own graph only — never a hardcoded list, Zero-Order):
        - a DORMANT card whose relation names include the owner's display name (the card says
          "spouse: <owner>"), weighted strongest;
        - a dormant card sharing the owner's RARE surname (rarity counted within the owner's
          own directory).
        Suggestions only: nothing activates, nothing asserts; the owner confirms or rejects,
        and a rejected evidence digest never resurfaces.
        """
        conn = self._conn_or_raise()
        owner = self.get_owner_id()
        if owner is None:
            return 0
        owner_person = storage.get_person(conn, str(owner))
        owner_name = (owner_person["preferred_name"] if owner_person else "").strip()
        if not owner_name:
            return 0
        owner_surname = owner_name.split()[-1].casefold() if len(owner_name.split()) > 1 else ""

        rows = conn.execute(
            """SELECT card_id, display_name, relation_labels, relation_names
               FROM directory_cards
               WHERE activated_canonical_id IS NULL AND is_me = 0"""
        ).fetchall()
        surname_counts: dict[str, int] = {}
        for _cid, display, _labels, _names in rows:
            parts = (display or "").split()
            if len(parts) > 1:
                key = parts[-1].casefold()
                surname_counts[key] = surname_counts.get(key, 0) + 1

        created = 0
        owner_key = owner_name.strip().casefold()
        with conn:
            for card_id, display, labels_json, names_json in rows:
                display = (display or "").strip()
                if not display:
                    continue
                try:
                    labels = json.loads(labels_json or "[]")
                    names = [str(n).strip().casefold() for n in json.loads(names_json or "[]")]
                except (TypeError, ValueError):
                    labels, names = [], []
                score = 0.0
                evidence: dict[str, Any] = {}
                relation = "family"
                if owner_key and owner_key in names:
                    idx = names.index(owner_key)
                    relation = str(labels[idx]) if idx < len(labels) else "family"
                    score = max(score, self._FAMILY_RELATION_LABEL_WEIGHT)
                    evidence["relation_label_names_owner"] = relation
                parts = display.split()
                if (
                    owner_surname
                    and len(parts) > 1
                    and parts[-1].casefold() == owner_surname
                    and surname_counts.get(owner_surname, 0) <= self._FAMILY_SURNAME_RARITY_MAX
                ):
                    score = max(score, self._FAMILY_SHARED_RARE_SURNAME_WEIGHT)
                    evidence["shared_rare_surname"] = True
                if score < self.FAMILY_CANDIDATE_MIN_SCORE:
                    continue
                digest = hashlib.sha256(
                    f"{card_id}|{relation}|{sorted(evidence)}".encode()
                ).hexdigest()
                if storage.upsert_family_candidate(
                    conn,
                    card_id=card_id,
                    display_name=display,
                    suggested_relation=relation,
                    score=score,
                    evidence=evidence,
                    evidence_digest=digest,
                    now=iso_utc(now),
                ):
                    created += 1
        if created:
            logger.info("family_candidates_computed", extra={"suggestions_created": created})
        return created

    def list_family_candidates(
        self, status: str = "pending", limit: int = 20
    ) -> list[dict[str, Any]]:
        conn = self._conn_or_raise()
        return storage.list_family_candidates(conn, status, limit)

    def resolve_family_candidate(
        self, suggestion_id: str, *, accept: bool, now: datetime
    ) -> dict[str, Any] | None:
        """Confirm (activate with relation provenance) or reject (sticky) one suggestion."""
        conn = self._conn_or_raise()
        status = "confirmed" if accept else "rejected"
        with conn:
            outcome = storage.resolve_family_candidate(conn, suggestion_id, status, iso_utc(now))
        if outcome is None or not outcome.get("changed"):
            return outcome
        if accept:
            canonical = self._activate_card(
                outcome.get("source", "apple_contacts"), outcome["card_id"], "relation_seed", now
            )
            outcome["canonical_id"] = canonical
        logger.info(
            "family_candidate_resolved",
            extra={"status": status, "card_id_prefix": str(outcome["card_id"])[:8]},
        )
        return outcome

    def directory_status(self) -> dict[str, int]:
        """Aggregate index counts (PII-free) for status surfaces."""
        conn = self._conn_or_raise()
        return storage.directory_counts(conn)

    def search_directory(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Address-book-only search results (labeled by the caller; activation on pick)."""
        conn = self._conn_or_raise()
        return storage.search_directory_cards(conn, query, limit)

    # ── Adjudication drain seam (first-run-critical-path D3) ───────────────────────

    def list_pending_merge_candidates(
        self,
        limit: int = 200,
        *,
        exclude_owner_paired: bool = False,
        only_adjudication_eligible: bool = False,
    ) -> list[dict[str, Any]]:
        """Pending merge candidates in drain order (rotation cursor; see storage).

        ``exclude_owner_paired=True`` (the adjudication drain) excludes owner-paired
        candidates IN the scan — they wait for the owner's affirm/deny queue and must never
        fill the drain's bounded scan window (starvation), let alone reach a model.
        """
        conn = self._conn_or_raise()
        exclude = None
        if exclude_owner_paired:
            owner = self.get_owner_id()
            exclude = str(owner) if owner is not None else None
        return storage.list_pending_merge_candidates(
            conn,
            limit,
            exclude_canonical_id=exclude,
            only_adjudication_eligible=only_adjudication_eligible,
        )

    def run_merge_adjudication(self, candidate_id: str, now: datetime) -> str:
        """Adjudicate ONE parked merge candidate through the gated deep-dive (drain-side).

        This is the only seam where a model may be consulted about identity — evidence, never
        the decision (merge requires allowed AND corroborated). Deliberately NOT wrapped in an
        enclosing transaction: the deep-dive's model call happens between its reads and its
        writes, so the write transaction only opens AFTER the network wait (the no-network-in-
        an-open-People-write-transaction rule); the explicit commit lands the outcome.
        """
        conn = self._conn_or_raise()
        outcome = resolution.run_deep_dive(
            conn,
            candidate_id,
            now.isoformat(),
            reader=self._relationship_context_reader,
            llm=self._llm,
            fts_available=self._fts_available,
        )
        # Durable continuation cursor (RZI-037 clause 3): EVERY attempt stamps, including one
        # that leaves the candidate pending-as-ambiguous — that is exactly the case that used
        # to monopolize the head of every batch and starve the tail.
        conn.execute(
            "UPDATE merge_candidates SET attempted_at = ? WHERE id = ?",
            (now.isoformat(), candidate_id),
        )
        conn.commit()
        logger.info(
            "merge_adjudication_outcome",
            extra={"candidate_id_prefix": candidate_id[:8], "outcome": outcome},
        )
        return outcome

    # ── Name-candidate batch pass (lightweight-name-inference-batches) ─────────────

    def infer_name_candidates(
        self,
        llm: Any,
        now: datetime,
        *,
        limit: int = 200,
        batch_size: int | None = None,
        dry_run: bool = False,
        run_id: str | None = None,
    ) -> NameCandidateBatchSummary:
        """Run one bounded, candidate-only name-inference batch. Returns aggregate PII-free counts.

        Perception only: candidates are stored as pending review evidence; no canonical
        ``preferred_name`` is written by this pass. Deterministic projection or an owner
        correction is the sole promotion path.
        """
        conn = self._conn_or_raise()
        return name_batch.run_name_inference_pass(
            conn,
            llm,
            now.isoformat(),
            limit=limit,
            batch_size=batch_size,
            dry_run=dry_run,
            run_id=run_id,
        )

    def list_name_candidates(
        self,
        *,
        status: str | None = None,
        person_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """List name-candidate rows for the review surface (aggregate-safe fields only)."""
        conn = self._conn_or_raise()
        return storage.list_name_candidates(
            conn, status=status, canonical_id=person_id, limit=limit
        )

    def name_candidate_counts(self) -> dict[str, int]:
        """Aggregate name-candidate counts keyed by lifecycle status."""
        conn = self._conn_or_raise()
        return storage.count_name_candidates_by_status(conn)

    def accept_name_candidate(
        self,
        candidate_id: str,
        value: str,
        *,
        source: str = "admin",
    ) -> str:
        """Accept/correct a pending name candidate via the person identity correction path.

        Updates the canonical ``preferred_name`` through :meth:`correct_person` (owner correction
        provenance), then marks the candidate row accepted. The LLM candidate itself remains
        candidate evidence — the canonical write is the owner correction, not the candidate table.
        Returns the correction id.
        """
        conn = self._conn_or_raise()
        candidate = storage.get_name_candidate(conn, candidate_id)
        if candidate is None:
            raise PersonNotFoundError(
                f"Name candidate not found: {candidate_id}",
                details={"candidate_id": candidate_id},
            )
        person_id = str(candidate["canonical_id"])
        correction_id = self.correct_person(
            person_id,
            "preferred_name",
            value,
            reason="owner accepted name candidate",
            source=source,
        )
        with conn:
            storage.mark_name_candidate_status(conn, candidate_id, "accepted", self._get_now())
        logger.info(
            "name_candidate_accepted",
            extra={"canonical_id_prefix": person_id[:8], "correction_id": correction_id},
        )
        return correction_id

    def remove_identifier(
        self,
        person_id: str,
        identifier_id: str,
        reason: str,
        source: str,
    ) -> str:
        """Remove an identifier from a person by its integer row id. Returns correction_id.

        Raises:
            PersonNotFoundError: person_id not found or inactive.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        person = storage.get_person(conn, person_id)
        if person is None or not person.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {person_id}",
                details={"canonical_id": person_id},
            )
        row = conn.execute(
            "SELECT identifier_type, normalized_value, valid_until FROM identifiers "
            "WHERE seq = ? AND canonical_id = ?",
            (identifier_id, person_id),
        ).fetchone()
        if row is None:
            raise PersonNotFoundError(
                f"Identifier {identifier_id} not found for person {person_id}",
                details={"person_id": person_id, "identifier_id": identifier_id},
            )
        # The audit row records the NORMALIZED value — the identity key itself — so the
        # standing-removal guard (storage.standing_identifier_removals) can match replayed
        # provider signals without re-normalizing, and the removal survives projection replay.
        old_type, old_value = row[0], row[1]
        with conn:
            # RETRACTION semantics: an owner identifier_remove says "this was never really
            # theirs — I am correcting the record", so the row (open or closed) is deleted and
            # a rebuild with corrected rules reproduces a world where the mapping never held
            # (FIX-010: rebuild ≡ clean-corrected). Ending a REAL tenure is a different act —
            # ``record_identifier_release`` — which CLOSES the interval and keeps history.
            conn.execute("DELETE FROM identifiers WHERE seq = ?", (identifier_id,))
            storage.refresh_fts_for_person(conn, person_id, self._fts_available)
            # Removing an identifier rebinds what the resolver would decide for signals carrying
            # it — invalidate stored replay outcomes for this canonical so the next assertion
            # re-resolves (identity-projection-replay-contract).
            storage.invalidate_identity_projections_for_canonicals(conn, [person_id])
            correction_id = storage.write_correction(
                conn,
                correction_type="identifier_remove",
                entity_canonical_id=person_id,
                reason=reason,
                source=source,
                now=now,
                field=old_type,
                old_value=old_value,
            )
        logger.info(
            "identifier_removed",
            extra={
                "canonical_id": person_id,
                "identifier_id": identifier_id,
                "correction_id": correction_id,
            },
        )
        return correction_id

    def note_person(
        self,
        person_id: str,
        text: str,
        source: str,
    ) -> str:
        """Append a freeform observation note to a person. Returns correction_id.

        Raises:
            PersonNotFoundError: person_id not found or inactive.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        person = storage.get_person(conn, person_id)
        if person is None or not person.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {person_id}",
                details={"canonical_id": person_id},
            )
        with conn:
            correction_id = storage.write_correction(
                conn,
                correction_type="note",
                entity_canonical_id=person_id,
                reason=text,
                source=source,
                now=now,
                new_value=text,
            )
        logger.info(
            "person_noted",
            extra={"canonical_id": person_id, "correction_id": correction_id},
        )
        return correction_id

    def merge_persons(
        self,
        person_id_a: str,
        person_id_b: str,
        reason: str,
        source: str,
        *,
        precondition: Callable[[], None] | None = None,
        confirmation_token: str | None = None,
        override_veto: bool = False,
    ) -> str:
        """Merge canonical B into canonical A. A is kept; B is soft-deleted. Returns correction_id.

        The merge runs through the one merge primitive (``merge.execute_merge``) under a write
        lock: B's identifier rows move to A, B is soft-deleted, and exactly one ``merge_log``
        event with a pre-merge snapshot is appended, so the merge can be undone
        (:meth:`preview_undo` / :meth:`undo_merge`). ``override_veto`` lets the owner merge a
        pair an earlier veto blocks; the override is recorded as a ``veto_override`` correction.
        The ``merge`` correction's ``new_value`` is the merge event ID.

        Raises:
            PersonNotFoundError: either ID not found or inactive.
            MergeError: A==B, B is the owner, or a veto blocks the pair.

        """
        if person_id_a == person_id_b:
            raise MergeError(
                "Cannot merge a person into themselves.",
                details={
                    "person_id_a": person_id_a,
                    "user_action": "Pick a different person to merge with.",
                },
            )
        conn = self._conn_or_raise()
        now = self._get_now()

        for label, person_id in (("A", person_id_a), ("B", person_id_b)):
            person = storage.get_person(conn, person_id)
            if person is None or not person.get("is_active", 1):
                raise PersonNotFoundError(
                    f"Person {label} not found or is already merged-away: {person_id}",
                    details={"canonical_id": person_id, "user_action": _MERGE_GONE_ACTION},
                )

        with conn:
            conn.execute("BEGIN IMMEDIATE")
            # Checked under the write lock, so nothing can change between check and merge.
            if precondition is not None:
                precondition()
            overridden = (
                storage.pair_veto_reasons(conn, person_id_a, person_id_b) if override_veto else []
            )
            # The merge_log is the DURABLE EVENT STREAM downstream stores consume (the
            # backplane's identity-merge healing walks it by watermark to repoint relationship
            # evidence, dyad metrics and perception atoms off the absorbed canonical). Exactly
            # ONE row per merge: a duplicated event is a lie about what happened.
            event = merge_ops.execute_merge(
                conn,
                survivor_id=person_id_a,
                absorbed_id=person_id_b,
                reason=reason,
                now=now,
                merge_type="owner_correction",
                source=source,
                confidence=1.0,
                confirmation_token=confirmation_token,
                override_veto=override_veto,
                # The owner just answered this pair's own review question through another door.
                pair_candidate_status="merged",
                fts_available=self._fts_available,
            )
            correction_id = storage.write_correction(
                conn,
                correction_type="merge",
                entity_canonical_id=person_id_a,
                reason=reason,
                source=source,
                now=now,
                entity_b_canonical_id=person_id_b,
                new_value=event.event_id,
            )
            if overridden:
                storage.write_correction(
                    conn,
                    correction_type="veto_override",
                    entity_canonical_id=person_id_a,
                    reason=reason,
                    source=source,
                    now=now,
                    entity_b_canonical_id=person_id_b,
                    old_value="; ".join(overridden),
                    new_value=event.event_id,
                )

        with conn:
            self._apply_inherited_owner_assertions(conn, now)
        logger.info(
            "persons_merged",
            extra={
                "winner": person_id_a,
                "absorbed": person_id_b,
                "correction_id": correction_id,
                "veto_overridden": bool(overridden),
            },
        )
        return correction_id

    # ── Merge provenance and undo ─────────────────────────────────────────────

    def list_merges(self, reference: str | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
        """Recent merge events, newest first — for the whole store or one person's lineage.

        ``reference`` is anything :meth:`resolve_reference` accepts. Each event says who was
        merged into whom, how, by what, and whether it can be undone.
        """
        canonical_id = self.require_person_id(reference) if reference else None
        return merge_undo.list_merges(
            self._conn_or_raise(), canonical_id, max(1, min(int(limit), 500))
        )

    def get_person_merge_provenance(self, canonical_id: str) -> list[dict[str, Any]]:
        """The merges this person was party to, newest first, each with a one-line summary."""
        return merge_undo.person_merge_provenance(self._conn_or_raise(), canonical_id)

    def get_merge_history_for_person(self, canonical_id: str) -> list[dict[str, Any]]:
        """Every ``merge_log`` row naming this person, newest first — merges, splits and undos.

        Works for a person who was merged away too (their history is the point). Each row
        carries its ``event_id``, ``source``, ``identifiers_moved``, ``undone_by_event_id`` and
        ``can_undo``.
        """
        return merge_undo.history_rows(self._conn_or_raise(), canonical_id)

    def preview_undo(self, merge_event_id: str) -> dict[str, Any]:
        """Describe what undoing one merge would restore, without writing anything.

        Returns the conflicts that block the undo (``blocked``/``conflicts``), or a
        ``confirmation_token`` bound to the current state of everything the undo touches.

        Raises:
            MergeEventNotFoundError: no merge event has this ID.

        """
        conn = self._conn_or_raise()
        if conn.in_transaction:  # the caller's transaction already gives one consistent view
            return merge_undo.preview_undo(conn, merge_event_id)
        # One read transaction: every read below sees the same state even while another
        # connection writes, so the token describes exactly what the preview shows.
        conn.execute("BEGIN")
        try:
            return merge_undo.preview_undo(conn, merge_event_id)
        finally:
            conn.rollback()

    def undo_merge(
        self,
        merge_event_id: str,
        confirmation_token: str,
        *,
        source: str,
        reason: str = "Owner undid merge",
    ) -> dict[str, Any]:
        """Undo one recorded merge exactly, after the caller confirmed :meth:`preview_undo`.

        The conflict check, the token comparison and every write run in one ``BEGIN
        IMMEDIATE`` transaction; any failure leaves the store untouched. The pair is vetoed
        afterwards, so a later import does not merge them again.

        Raises:
            MergeEventNotFoundError: no merge event has this ID.
            UndoConflictError: the merge cannot be undone as recorded (``details["conflicts"]``).
            MergeConfirmationError: the token does not match the current state.

        """
        conn = self._conn_or_raise()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            result = merge_undo.undo_merge(
                conn,
                merge_event_id,
                confirmation_token,
                source=source,
                reason=reason,
                now=self._get_now(),
                fts_available=self._fts_available,
            )
            self._apply_inherited_owner_assertions(conn, self._get_now())
        logger.info(
            "merge_undone",
            extra={
                "source": source,
                "identifiers_restored": result["identifiers_restored"],
                "candidates_reopened": result["candidates_reopened"],
            },
        )
        return result

    def merge_persons_split_person(
        self,
        canonical_id: str,
        identifiers_to_move: list[str],
        reason: str,
        source: str,
        *,
        strict: bool = False,
    ) -> tuple[str, int]:
        """Split a person: create new canonical C, move specified identifier row IDs to C.

        Returns ``(new_canonical_id, moved_count)`` — ``moved_count`` is the number of identifier
        rows actually re-pointed to C. A caller MUST treat ``moved_count == 0`` as a failed split
        (nothing was moved — the ids were wrong or already elsewhere), never as success
        (forget-erasure-read-closure: rowcount-verified mutations).

        Raises:
            PersonNotFoundError: canonical_id not found or inactive.

        """
        conn = self._conn_or_raise()
        now = self._get_now()
        person_a = storage.get_person(conn, canonical_id)
        if person_a is None or not person_a.get("is_active", 1):
            raise PersonNotFoundError(
                f"Person not found or inactive: {canonical_id}",
                details={"canonical_id": canonical_id},
            )
        import uuid as _uuid

        new_id = str(_uuid.uuid4())
        moved = 0
        # The carved-out record must NOT inherit the name of the record it was split OUT OF: that
        # displays one person under another person's name (after splitting Erik back out of Dana,
        # People showed TWO "Dana Delgado" — caught by the FIX-003 behavioral scenario,
        # 2026-08-27). It has no asserted name of its own yet, so it is seeded with one of its own
        # contact points — an OPAQUE stub name by `is_opaque_identity_name`, which the existing
        # accretion upgrade replaces with the FIRST real display name observed for it (the moved
        # card's own name on the next Contacts refresh). Falls back to the original name only when
        # no moved identifier carries a usable value.
        seed_name = _split_seed_name(conn, canonical_id, identifiers_to_move) or str(
            person_a["preferred_name"]
        )
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if storage.get_owner_id(conn) == canonical_id:
                raise InvalidSplitError("The owner cannot be split.")
            if not storage.is_live_person(conn, canonical_id):
                raise PersonNotFoundError("Only an active person can be split.")
            current_ids = {row["id"] for row in self.list_identifier_rows(canonical_id)}
            requested = set(identifiers_to_move)
            if strict and (not requested or not requested < current_ids):
                raise InvalidSplitError("Select existing identifier rows and keep at least one.")
            if not requested.intersection(current_ids):
                return new_id, 0
            storage.create_person(conn, new_id, seed_name, now)
            for identifier_id in identifiers_to_move:
                cur = conn.execute(
                    "UPDATE identifiers SET canonical_id = ? WHERE seq = ? AND canonical_id = ?",
                    (new_id, identifier_id, canonical_id),
                )
                moved += int(cur.rowcount)
            storage.record_person_veto(conn, canonical_id, new_id, reason, now)
            storage.refresh_fts_for_person(conn, canonical_id, self._fts_available)
            storage.refresh_fts_for_person(conn, new_id, self._fts_available)
            storage.insert_merge_log_row(
                conn, canonical_id, new_id, reason, now, "split", 1.0,
                storage.get_apple_contact_ids(conn, new_id),
            )
            # Split rebinds identifiers — invalidate stored replay outcomes for the original
            # canonical so the next assertion re-resolves (identity-projection-replay-contract).
            storage.invalidate_identity_projections_for_canonicals(conn, [canonical_id])
            correction_id = storage.write_correction(
                conn,
                correction_type="split",
                entity_canonical_id=canonical_id,
                reason=reason,
                source=source,
                now=now,
                new_value=new_id,
            )
        logger.info(
            "person_split",
            extra={
                "original": canonical_id,
                "new_canonical": new_id,
                "correction_id": correction_id,
                "moved_identifiers": moved,
            },
        )
        return new_id, moved

    def read_corrections(
        self,
        entity_canonical_id: str | None = None,
        correction_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return corrections rows from people.db, optionally filtered."""
        conn = self._conn_or_raise()
        return storage.read_corrections(
            conn,
            entity_canonical_id=entity_canonical_id,
            correction_type=correction_type,
            limit=limit,
            offset=offset,
        )

    def count_corrections(
        self,
        entity_canonical_id: str | None = None,
        correction_type: str | None = None,
    ) -> int:
        """Return the total number of corrections rows in people.db matching the filter."""
        conn = self._conn_or_raise()
        return storage.count_corrections(
            conn,
            entity_canonical_id=entity_canonical_id,
            correction_type=correction_type,
        )

    def get_correction_idempotency(self, key: str) -> str | None:
        """Cached response JSON for a correction idempotency key, or None on first use (RZI-022)."""
        return storage.get_correction_idempotency(self._conn_or_raise(), key)

    def put_correction_idempotency(self, key: str, endpoint: str, response_json: str) -> None:
        """Persist a correction response under its idempotency key (first write wins)."""
        conn = self._conn_or_raise()
        with conn:
            storage.put_correction_idempotency(conn, key, endpoint, response_json, self._get_now())

    # ── Owner context helpers ─────────────────────────────────────────────────

    def get_owner_work_domains(self, owner_id: CanonicalID) -> frozenset[str]:
        """Return non-consumer email domains from the owner's synced identifiers.

        Reads all email and calendar_email identifiers for owner_id, extracts
        their domains, and excludes known consumer webmail providers.
        Returns frozenset() when owner has no work-domain emails.
        """
        conn = self._conn_or_raise()
        rows = storage.get_identifiers_for_canonical(conn, str(owner_id.value))
        domains: set[str] = set()
        for row in rows:
            if row["identifier_type"] in ("email", "calendar_email"):
                value = row["value"] or row.get("normalized_value", "")
                if "@" in value:
                    domain = value.split("@")[-1].lower()
                    if domain not in _CONSUMER_EMAIL_DOMAINS:
                        domains.add(domain)
        return frozenset(domains)

    def get_owner_surnames(self, owner_id: CanonicalID) -> frozenset[str]:
        """Return the owner's surname(s) extracted from their preferred_name.

        Takes the last word of preferred_name as the primary surname. If it
        contains hyphens, all hyphen-split parts are included alongside the
        full hyphenated form. All values are lowercased.
        Returns frozenset() when preferred_name is None or has no surname.
        """
        conn = self._conn_or_raise()
        person = storage.get_person(conn, str(owner_id.value))
        if person is None:
            return frozenset()
        preferred_name = person.get("preferred_name") or ""
        parts = preferred_name.strip().split()
        if not parts:
            return frozenset()
        last = parts[-1].lower()
        surnames: set[str] = {last}
        if "-" in last:
            surnames.update(last.split("-"))
        return frozenset(surnames)

    # ── Phone enrichment cache ────────────────────────────────────────────────

    def get_enrichment(self, number: str, now: datetime) -> EnrichmentResult | None:
        """Return the cached EnrichmentResult for ``number`` (marks stale if old)."""
        conn = self._conn_or_raise()
        with conn:
            return storage.get_enrichment(conn, number, now)

    def save_enrichment(self, result: EnrichmentResult) -> None:
        """Persist an EnrichmentResult into the cache (insert or replace)."""
        conn = self._conn_or_raise()
        with conn:
            storage.save_enrichment(conn, result)

    def override_enrichment(
        self,
        number: str,
        entity_type: str,
        category: str,
        display_name: str | None,
        confidence: float,
        now: datetime,
    ) -> None:
        """Apply a manual override (providers_used=['manual_override'], stale=0)."""
        conn = self._conn_or_raise()
        with conn:
            storage.override_enrichment(
                conn, number, entity_type, category, display_name, confidence, now
            )

    def get_unenriched_numbers(self, limit: int) -> list[str]:
        """Return phone_e164 identifier values not yet in the enrichment cache."""
        conn = self._conn_or_raise()
        return storage.get_unenriched_numbers(conn, limit)

    def list_phone_numbers(self, *, limit: int) -> list[str]:
        """Return active phone_e164 identifier values for re-enrichment."""
        conn = self._conn_or_raise()
        return storage.list_phone_numbers(conn, limit=limit)

    def list_enrichments(
        self, *, filter_kind: str = "all", limit: int = 50, offset: int = 0
    ) -> list[EnrichmentResult]:
        """Return cached enrichments for the admin browser (optionally filtered)."""
        conn = self._conn_or_raise()
        return storage.list_enrichments(conn, filter_kind=filter_kind, limit=limit, offset=offset)

    def enrichment_stats(self) -> dict[str, Any]:
        """Return aggregate enrichment counts for the admin stats endpoint."""
        conn = self._conn_or_raise()
        return storage.enrichment_stats(conn)

    def identity_coverage(self, *, worklist_limit: int = 50) -> storage.IdentityCoverageReport:
        """Return aggregate identity label coverage and unresolved worklist."""
        conn = self._conn_or_raise()
        return storage.identity_coverage(conn, worklist_limit=worklist_limit)

    # ── Bootstrap output helpers ──────────────────────────────────────────────

    def get_bootstrap_family_stubs(self) -> list[Any]:
        """Return family stubs created at bootstrap time. Call after initialize().

        The backplane uses this to submit RelationshipEvidence for each stub
        after both PeopleEngine and RelationshipEngine are initialized.
        Returns empty list if bootstrap has not run or found no family members.
        """
        if self._bootstrap is None:
            return []
        return cast(list[Any], self._bootstrap.get_family_stubs())

    def get_bootstrap_work_domains(self) -> frozenset[str]:
        """Return candidate work domains derived from Accounts4.sqlite at bootstrap time.

        The backplane uses this to seed OwnerSphereContext.work_domains before
        any mail or calendar sync has run.
        Returns empty frozenset if bootstrap has not run or found no work accounts.
        """
        if self._bootstrap is None:
            return frozenset()
        return self._bootstrap.get_work_domains()

    def get_pending_decision_items(self) -> list[Any]:
        """Return pending merge candidates as DecisionItems for the aggregator.

        Queries merge_candidates where status='pending'. Excludes rejected candidates
        (which already have status='rejected' from reject_merge()).
        Returns list[DecisionItem] from universal_contacts.schemas.decisions.
        """
        from universal_contacts.schemas.decisions import (
            DecisionItem,
            DecisionRef,
            DecisionRefKind,
            DecisionType,
        )

        conn = self._conn_or_raise()
        candidates = storage.get_pending_candidates(conn)
        items: list[Any] = []
        for c in candidates:
            cand_id = c["id"]
            name_a = self._get_preferred_name(conn, c["a_canonical_id"])
            name_b = self._get_preferred_name(conn, c["b_canonical_id"])
            reasons = c.get("reasons") or {}
            if isinstance(reasons, str):
                try:
                    import json as _json

                    reasons = _json.loads(reasons)
                except (ValueError, TypeError):
                    reasons = {}
            reason_parts: list[str] = []
            if isinstance(reasons, dict):
                for key, value in reasons.items():
                    if isinstance(value, float):
                        reason_parts.append(f"{key}={value:.2f}")
                    elif isinstance(value, bool | int) or (
                        isinstance(value, str) and value and len(value) <= 40
                    ):
                        reason_parts.append(f"{key}={value}")
            score = float(c.get("score", 0.0))
            items.append(
                DecisionItem(
                    decision_type=DecisionType.merge_candidate,
                    source_engine="universal-contacts",
                    source_id=cand_id,
                    # The candidate is the source/action target; the SUBJECTS are the two
                    # people in the pair — the candidate id is never a person subject.
                    source_kind=DecisionRefKind.merge_candidate,
                    subject_refs=[
                        DecisionRef(kind=DecisionRefKind.person, id=str(c["a_canonical_id"])),
                        DecisionRef(kind=DecisionRefKind.person, id=str(c["b_canonical_id"])),
                    ],
                    subject_description=f"{name_a} / {name_b}",
                    engine_belief="I think these are the same person",
                    engine_confidence=min(1.0, max(0.0, score)),
                    evidence_summary=", ".join(reason_parts) if reason_parts else "Scored match",
                    available_actions=["confirm", "reject", "defer"],
                    priority=60,
                )
            )
        return items

    def report_stuck_merge_candidates(self, now: datetime) -> int:
        """Report merge candidates pending more than 7 days to the health ledger.

        Returns the number of stuck candidates reported (0 in naive mode too — the
        ``NullHealthSink`` swallows the issues but the count is still honest). Called by the
        backplane's post-full-sync hook (reconnect-orphaned-spec-surfaces); ``now`` is injected.
        """
        from datetime import timedelta

        cutoff = (now - timedelta(days=7)).isoformat()
        conn = self._conn_or_raise()
        rows = conn.execute(
            "SELECT id, a_canonical_id FROM merge_candidates "
            "WHERE status = 'pending' AND created_at < ?",
            (cutoff,),
        ).fetchall()
        for row in rows:
            cand_id = str(row[0])
            entity_canonical_id = str(row[1])
            self._health_sink.report_issue(
                engine="people",
                issue_type=IssueType.merge_candidate_stuck,
                severity=IssueSeverity.warning,
                description=(
                    f"Merge candidate {cand_id} has been pending for over 7 days. "
                    "Review and confirm or reject this merge suggestion."
                ),
                entity_canonical_id=entity_canonical_id,
                auto_fixable=False,
            )
        return len(rows)

    def _get_preferred_name(self, conn: sqlite3.Connection, canonical_id: str) -> str:
        """Return the preferred_name for a canonical ID, or a short UUID fallback."""
        row = conn.execute(
            "SELECT preferred_name FROM persons WHERE id = ?", (canonical_id,)
        ).fetchone()
        if row and row[0]:
            return str(row[0])
        return canonical_id[:8]

    # ── Backward-compat delegation wrappers (private helpers moved to submodules) ─

    @staticmethod
    def _is_excluded_from_name_merge(name: str) -> bool:
        """Delegation wrapper — logic lives in resolution._is_excluded_from_name_merge."""
        return resolution._is_excluded_from_name_merge(name)

    # ── Search helpers ────────────────────────────────────────────────────────

    def _search_fts(self, conn: sqlite3.Connection, query: str, limit: int) -> list[PersonSummary]:
        """FTS5-backed search. Returns candidates ranked by match quality.

        The owner's text is passed as a QUOTED prefix phrase (``"dan@example.com"*``): raw text
        with ``@``/``.``/``'``/``-`` is FTS5 *syntax* and raised a syntax error on every email
        lookup, silently degrading each one to LIKE (seen at every packaged boot, 2026-10-02).
        """
        phrase = '"' + query.replace('"', '""') + '"*'
        try:
            rows = conn.execute(
                """SELECT DISTINCT f.canonical_id, f.rank FROM persons_fts f
                   JOIN persons p ON p.id = f.canonical_id
                   WHERE persons_fts MATCH ?
                     AND COALESCE(p.is_active, 1) = 1 AND p.forgotten_at IS NULL
                   ORDER BY rank
                   LIMIT ?""",
                (phrase, limit),
            ).fetchall()
            return self._summaries_for_ids(conn, [row[0] for row in rows])
        except sqlite3.OperationalError as exc:
            # Still a degradation worth seeing (RZI-007) — carry WHY, never a bare event name.
            logger.warning(
                "FTS5 search failed, falling back to LIKE",
                extra={"error_type": type(exc).__name__},
            )
            return self._search_like(conn, query, limit)

    def _search_like(self, conn: sqlite3.Connection, query: str, limit: int) -> list[PersonSummary]:
        """LIKE-based fallback search (case-insensitive)."""
        pattern = f"%{query.lower()}%"
        rows = conn.execute(
            """SELECT DISTINCT p.id FROM persons p
               LEFT JOIN identifiers i ON i.canonical_id = p.id
               WHERE LOWER(p.preferred_name) LIKE ?
                  OR LOWER(i.normalized_value) LIKE ?
               LIMIT ?""",
            (pattern, pattern, limit),
        ).fetchall()
        return self._summaries_for_ids(conn, [row[0] for row in rows])

    def _extend_with_name_variant_matches(
        self,
        conn: sqlite3.Connection,
        query: str,
        limit: int,
        results: list[PersonSummary],
    ) -> list[PersonSummary]:
        """Append people whose OBSERVED NAME VARIANTS match ``query`` (prior/alternate names).

        Deterministic and order-stable: primary (name/identifier) matches keep their rank, then
        variant-only matches ordered by how often the variant was observed. Never re-orders or
        drops a primary match, and never exceeds ``limit``.
        """
        text = query.strip()
        if not text:
            return results
        known = {str(summary.canonical_id.value) for summary in results}
        if len(results) >= limit:
            return results
        rows = storage.find_live_ids_by_name_variant(conn, text, exact=False, limit=limit)
        extra = [cid for cid in rows if cid not in known]
        if not extra:
            return results
        return [*results, *self._summaries_for_ids(conn, extra)][:limit]

    def _summaries_for_ids(
        self, conn: sqlite3.Connection, person_ids: list[str]
    ) -> list[PersonSummary]:
        """Build PersonSummary list for a list of person IDs.

        Merged-away (``is_active = 0``) rows are DROPPED: search is an owner-facing read, and a
        person the owner merged away no longer exists to be found — surfacing them let a stale
        duplicate keep answering searches by its own address after the correction (caught by the
        surface-agreement behavioral journey, SURF-003). Provenance/history readers use
        ``get_person``/the correction log, which still see the soft-deleted row.
        """
        summaries: list[PersonSummary] = []
        for person_id in person_ids:
            person = storage.get_person(conn, person_id)
            if person and person.get("is_active", 1):
                canonical_id = CanonicalID(value=_uuid_from_str(person["id"]))
                identifiers = self._load_identifiers(conn, person["id"])
                summaries.append(
                    PersonSummary(
                        canonical_id=canonical_id,
                        preferred_name=person["preferred_name"],
                        identifiers=identifiers,
                    )
                )
        return summaries

    def _load_identifiers(self, conn: sqlite3.Connection, person_id: str) -> list[RawIdentifier]:
        """Load all identifiers for a person from the DB."""
        rows = storage.get_identifiers_for_canonical(conn, person_id)
        result: list[RawIdentifier] = []
        for row in rows:
            try:
                result.append(
                    RawIdentifier(
                        identifier_type=IdentifierType(row["identifier_type"]),
                        value=row["value"],
                        source=row["source"],
                        observed_at=datetime.fromisoformat(row["observed_at"]),
                    )
                )
            except Exception as exc:
                logger.debug(
                    "identifier_row_skipped",
                    extra={
                        "identifier_type": str(row["identifier_type"]),
                        "error_type": type(exc).__name__,
                    },
                )
        return result


# ── Helpers ───────────────────────────────────────────────────────────────────


def _split_seed_name(
    conn: sqlite3.Connection, canonical_id: str, identifier_ids: list[str]
) -> str | None:
    """The opaque stub name for a split-out record: one of ITS OWN contact points.

    Prefers a value ``is_opaque_identity_name`` recognises (an email/phone), so the identity
    accretion path upgrades it to the first real display name observed for the record. Returns
    ``None`` when none of the named identifier rows belong to ``canonical_id``.
    """
    if not identifier_ids:
        return None
    values: list[str] = []
    for chunk in storage.in_chunks(identifier_ids):
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            "SELECT seq, value FROM identifiers "
            f"WHERE canonical_id = ? AND seq IN ({marks}) ORDER BY seq",
            (canonical_id, *chunk),
        ).fetchall()
        values.extend(str(r[1]) for r in rows if r[1])
    if not values:
        return None
    opaque = [v for v in values if is_opaque_identity_name(v)]
    return (opaque or values)[0]


def _uuid_from_str(s: str) -> Any:
    """Convert a string UUID to a UUID object."""
    from uuid import UUID

    return UUID(s)
