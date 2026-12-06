"""Bounded background-work contract (RZI-037): the typed vocabulary for the ONE work-ledger seam.

Every recurring/background job in the daemon starts ONLY through the durable work-ledger seam
(``roselyn.perception.work_ledger.WorkLedger.decide_and_enqueue``). This module is the single
schema home (RZI-013/RZI-014) for that seam's typed vocabulary:

- :class:`WorkDecisionStatus` — the closed per-enqueue decision set. Never a bare bool (RZI-025
  shape): a caller always learns *why* work did or did not start.
- :class:`WorkDecision` — the typed decision record (Tier-1), logged on every enqueue attempt
  with ``work_kind``/``cost_class``/``scope_key``/``data_digest`` — aggregates only, no PII.
- :class:`WorkCostClass` + :data:`SOURCE_REFRESH_POLICIES` — the ONE source-refresh-policy
  registry. Cheap local classes update only the raw/cache layer and NEVER directly trigger
  expensive generation (``may_trigger_generation=False``); generation is a SEPARATE
  digest-triggered ledger decision under the ``llm_generation`` class.

Gate **E079** (``roz dev check-boundaries``) enforces the single seam + this single home.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: The ONE owner-day perception work identity (RZI-037: single vocabulary home). Every trigger
#: path — first-run, sync tail, read-observed-stale, prewarm, weekly catch-up, retry — claims
#: under THIS kind; it is also the LLM boundary's work_kind for the day-pass call, so the two
#: seams can never drift apart on the identity string.
WORK_KIND_PERCEPTION_DAYPASS = "perception_daypass"

#: The ONE durable work identity for identity-merge adjudication (first-run-critical-path D3):
#: the ledgered drain that consults a model over PARKED merge candidates — the synchronous
#: resolve path never does. Batched, budget-capped (llm_generation), digest-triggered on the
#: pending-candidate set.
WORK_KIND_IDENTITY_MERGE_ADJUDICATION = "identity_merge_adjudication"

#: The ONE durable work identity for the bounded first-value run itself (first-run-critical-path
#: D4): Start claims it and returns typed status in under a second; the run executes in the
#: daemon's background worker; a completed claim serves its terminal result from durable facts
#: without provider reprocessing.
WORK_KIND_FIRST_RUN_BOUNDED = "first_run_bounded"

#: The ONE durable work identity for the post-claim-owner settle (crm-transition-durability R1):
#: a confirmed "this is me" fold owes a four-phase recount (heal → evidence rebuild →
#: structural backfill → recompute). The route enqueues + runs it inline; a failure leaves the
#: durable row failed-with-backoff and the background drain retries the idempotent phases until
#: the graph converges — never reliant on the owner happening to sync (RZI-032/037).
WORK_KIND_CLAIM_OWNER_SETTLE = "claim_owner_settle"


def compute_semantic_input_digest(payload: dict[str, Any] | list[Any]) -> str:
    """The SINGLE home for the RZI-037 semantic-input digest (RZI-014 single ownership).

    A stable sha256 over the canonical JSON of the caller's *semantic* input payload — stable
    source item ids + output-determining content ONLY. Callers MUST NOT include volatile values
    (a last-sync timestamp, an ingest-run id, a checked/observed-at stamp): identical semantic
    inputs must yield a byte-identical digest across runs, or digest-triggered work re-fires
    forever (the exact failure RZI-037 clause 1 forbids).

    ``payload`` must already be JSON-ready (e.g. ``model.model_dump(mode="json")`` with volatile
    fields removed) — a non-serializable value raises loudly rather than being coerced, so a
    volatile ``datetime`` can never silently leak into the digest as ``str(dt)``.

    Do NOT re-implement this hash elsewhere — import it. Adopters: the identity projection
    replay boundary (``roz-people``), dirty-dyad marking (``roz-relationships``), and the
    work-ledger ``data_digest`` producers.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WorkDecisionStatus(StrEnum):
    """The closed typed per-enqueue decision set (RZI-037 clause 6).

    - ``queued`` — a new durable ledger row was created; the job may start.
    - ``running`` — a job for this scope is already queued/running (durable dedup); joined, not
      duplicated.
    - ``skipped_fresh`` — the semantic input digest is unchanged from a completed job (or the
      digest could not be computed — a NULL/unknown digest fails CLOSED to "do not enqueue",
      never "always run"); nothing enqueued.
    - ``skipped_cooldown`` — a job for this scope completed successfully inside its durable
      cooldown window; nothing enqueued.
    - ``skipped_backoff`` — a job for this scope failed and is inside its durable exponential
      backoff window; nothing enqueued.
    - ``blocked_budget`` — the spend cap is exhausted; nothing enqueued (an explicit owner
      action bypasses cooldown but NEVER this).
    - ``skipped_no_model`` — the work REQUIRES a model and none is configured/available; the unit
      was never admitted. Classified BEFORE admission (never by calling a typed LLM seam with
      ``None`` and catching the explosion), and it is never reportable as a completed run: a
      caller that sees this MUST NOT read the accompanying ``0`` as "nothing needed doing".
    - ``deferred_busy`` — the work is due but the runtime is not eligible right now
      (readiness not yet served, a sync in flight, a materializer job running); nothing
      enqueued, retried on the next tick. Used by idle-budget maintenance
      (boot-and-maintenance-work-budget) so "why didn't it run?" is always a typed answer.
    """

    queued = "queued"
    running = "running"
    skipped_fresh = "skipped_fresh"
    skipped_cooldown = "skipped_cooldown"
    skipped_backoff = "skipped_backoff"
    blocked_budget = "blocked_budget"
    deferred_busy = "deferred_busy"
    skipped_no_model = "skipped_no_model"


class WorkCompletionStatus(StrEnum):
    """The closed typed outcome set for completing a claimed ledger row."""

    completed = "completed"
    released = "released"
    missing_claim = "missing_claim"
    stale_claim = "stale_claim"


class WorkCostClass(StrEnum):
    """Cost class of a background work kind / source refresh (RZI-037 clause 5).

    The four source classes match the source-refresh-policy registry contract
    (``local-eventkit | local-db | oauth-api | webhook-delta``); ``llm_generation`` is the
    expensive coalesced, budget-capped generation class (day-pass / brief synthesis).
    """

    local_eventkit = "local-eventkit"
    local_db = "local-db"
    oauth_api = "oauth-api"
    webhook_delta = "webhook-delta"
    llm_generation = "llm-generation"
    # Idle-budget maintenance (boot-and-maintenance-work-budget, RZI-037 adopter): backup,
    # retention/compaction, WAL checkpoint, VACUUM, and store reclaim. Runs only post-readiness
    # at idle through the ledger; NEVER an ambient boot/sync side effect (E079 serve-first +
    # idle cost-class arms). No LLM cost — but SQLite/file-heavy, so it is cooled down hard.
    maintenance_idle = "maintenance-idle"


class WorkDecision(BaseModel):
    """The typed result of ONE ``decide_and_enqueue`` call (Tier-1; logged, PII-free).

    ``next_eligible_at`` carries the durable cooldown/backoff horizon for the skip statuses so
    an operator (CLI / cockpit) can always see *when* the work becomes eligible again.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    status: WorkDecisionStatus
    work_kind: str = Field(min_length=1)
    scope_key: str = Field(min_length=1)
    cost_class: WorkCostClass
    next_eligible_at: datetime | None = None
    reason: str | None = None
    # Returned only to the caller that receives ``queued``. Status/admin surfaces do not expose it.
    claim_token: str | None = None


class WorkCompletion(BaseModel):
    """The typed result of one ``WorkLedger.complete`` attempt."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    status: WorkCompletionStatus
    work_kind: str = Field(min_length=1)
    scope_key: str = Field(min_length=1)
    cost_class: WorkCostClass
    ok: bool
    reason: str | None = None


class SourceRefreshPolicy(BaseModel):
    """Per-cost-class refresh policy (RZI-037 clause 5 — the cheap/expensive firewall).

    ``may_trigger_generation`` is False for every SOURCE class: a refresh updates only the
    raw/cache layer and bumps the input digest; expensive generation runs only through a
    separate digest-triggered ledger decision. Only the ``llm_generation`` class itself — the
    generation work, not a source refresh — carries True.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    cost_class: WorkCostClass
    # Minimum seconds between successful runs for the same (owner, kind, scope) — the durable
    # success cooldown (RZI-037 clause 4).
    debounce_seconds: int = Field(ge=0)
    # Base seconds for the durable exponential failure backoff: base * 2^attempt.
    backoff_base_seconds: int = Field(ge=1)
    may_trigger_generation: bool


#: The ONE source-refresh-policy registry (RZI-012/RZI-014 single ownership). A source's cost
#: class — not per-call ad-hoc numbers — decides its debounce/backoff, so "query sources on a
#: schedule" is uniform and quota-aware. Local classes NEVER directly trigger generation.
SOURCE_REFRESH_POLICIES: dict[WorkCostClass, SourceRefreshPolicy] = {
    WorkCostClass.local_eventkit: SourceRefreshPolicy(
        cost_class=WorkCostClass.local_eventkit,
        debounce_seconds=60,
        backoff_base_seconds=60,
        may_trigger_generation=False,
    ),
    WorkCostClass.local_db: SourceRefreshPolicy(
        cost_class=WorkCostClass.local_db,
        debounce_seconds=60,
        backoff_base_seconds=60,
        may_trigger_generation=False,
    ),
    WorkCostClass.oauth_api: SourceRefreshPolicy(
        cost_class=WorkCostClass.oauth_api,
        debounce_seconds=300,
        backoff_base_seconds=120,
        may_trigger_generation=False,
    ),
    WorkCostClass.webhook_delta: SourceRefreshPolicy(
        cost_class=WorkCostClass.webhook_delta,
        debounce_seconds=5,
        backoff_base_seconds=60,
        may_trigger_generation=False,
    ),
    # The expensive generation class itself: the 90s debounce is the durable successor of the
    # materializer's in-memory post-success auto-regen cooldown (RZI-033 churn spend cap) —
    # now durable, and applied to BOTH success (cooldown) and failure (backoff).
    WorkCostClass.llm_generation: SourceRefreshPolicy(
        cost_class=WorkCostClass.llm_generation,
        debounce_seconds=90,
        backoff_base_seconds=90,
        may_trigger_generation=True,
    ),
    # Maintenance is idle-budget work (boot-and-maintenance-work-budget): a 1h durable success
    # cooldown per (kind, scope) keeps SQLite/file-heavy passes off any hot path even under a
    # frequent tick; a failing pass backs off exponentially from 10 minutes. Maintenance NEVER
    # triggers generation — it only reclaims/preserves stores.
    WorkCostClass.maintenance_idle: SourceRefreshPolicy(
        cost_class=WorkCostClass.maintenance_idle,
        debounce_seconds=3600,
        backoff_base_seconds=600,
        may_trigger_generation=False,
    ),
}


def refresh_policy_for(cost_class: WorkCostClass) -> SourceRefreshPolicy:
    """The registry policy for ``cost_class`` — total over the enum (never a KeyError)."""
    return SOURCE_REFRESH_POLICIES[cost_class]
