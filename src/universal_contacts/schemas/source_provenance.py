"""Source-provenance primitives — the forward contract for NEW source-backed writes.

``source_id`` is the provider's stable **source-config query grain** — the *same* vocabulary
provider discovery and :class:`~universal_contacts.schemas.source_config.OwnerSourceConfig` already use (see
``source_config.py``): a mailbox/account/folder (mail), an iMessage conversation (thread), a
WhatsApp chat JID (chat), a Slack channel, or an EventKit calendar. Every atomic source-backed row
newly written by a core-5 provider stamps it, and every source-backed relation answers the one
uniform predicate ``SELECT * FROM <relation> WHERE source_id = ?`` (indexed; ``(provider,
source_id)`` where a relation can mix providers).

This is DISTINCT from ``source_item_id`` (``source_identity.py``), the **citation grain** that
identifies the exact cited source item. A stage never substitutes one for the other: ``source_id``
answers "which source admitted this?"; ``source_item_id`` answers "which exact item is this?".

Scope: the typed primitives + the aggregate-coverage reporting shapes. The
:class:`SourceBackedRelation` *model* is defined here; each engine package DECLARES its own
source-backed relations in ``<pkg>/completeness_contracts.py::source_backed_relations()`` (kept
beside the store it describes, next to the E046 ``table_classifications()``), and the E045 gate
(``scripts/check_imports.py``) reads those declarations + crawls source DDL to fail any provider or
table that omits an indexed ``source_id`` (``post-launch-global-provenance``). ``source_id`` here is
always the source-CONFIG query grain.

NOT every column literally named ``source_id`` is a source-config grain: ``beliefs``/``assertions``
carry a belief-source LABEL and ``pending_inferences.source_id`` is an engine-local decision id.
Those are declared in the E045 gate's non-source-config exemption set, never in a
:class:`SourceBackedRelation`.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from universal_contacts.schemas.source_config import SourceKind


class SourceRelationCategory(StrEnum):
    """What kind of source-backed relation a row lives in.

    ``atomic_item`` rows are citeable and additionally carry a ``source_item_id`` (citation grain);
    ``state`` rows record provider/source state (a watermark, a channel-sync cursor) and carry only
    ``source_id``.
    """

    atomic_item = "atomic_item"
    state = "state"


class SourceBackedRelation(BaseModel):
    """Typed descriptor of one source-backed relation (the *model*, not a global registry).

    Declares how a relation answers ``WHERE source_id = ?``: the physical table or canonical
    source-query view name, the indexed source-id column, whether it can mix providers (then the
    indexed predicate is ``(provider, source_id)``), and its category. ``source_id`` is NOT NULL by
    construction, so there is no degraded/unattributed state to remediate. Populated for the core-5
    raw stores only in this slice.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    relation: str = Field(description="Physical table or canonical source-query view name.")
    provider: str = Field(description="Provider name whose new writes this relation carries.")
    source_id_column: str = Field(
        default="source_id",
        description="Indexed source-query-grain column (or the aliased grain a view exposes).",
    )
    source_kind: SourceKind | None = Field(
        default=None,
        description="The selectable-unit grain of this relation's source_id, when fixed.",
    )
    provider_mixed: bool = Field(
        default=False,
        description="True if the relation can hold rows from >1 provider; then (provider, "
        "source_id) is the indexed predicate.",
    )
    category: SourceRelationCategory = Field(default=SourceRelationCategory.atomic_item)
    is_view: bool = Field(
        default=False,
        description="True if `relation` is a CREATE VIEW that aliases a base table's grain to "
        "`source_id_column` (the E045 gate trusts a view + its parity test instead of expecting "
        "a physical column).",
    )
    source_item_id_required: bool = Field(
        default=False,
        description="`atomic_item` citation policy: True if every row of this relation MUST carry "
        "a `source_item_id` citation grain (E045 requires the citation column to exist). `state` "
        "relations carry only `source_id` and leave this False.",
    )
    source_item_id_column: str | None = Field(
        default=None,
        description="Physical citation-grain column when `source_item_id_required` — the column "
        "that answers 'which exact item is this?' (may be aliased in a view).",
    )


class SourceProvenanceCount(BaseModel):
    """Aggregate row count for one ``(provider, source_id)`` bucket. PII-safe: counts only.

    ``source_id`` is always present (NOT NULL) — there is no unattributed bucket. Never carries row
    content, only a count.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider: str
    source_id: str
    source_kind: SourceKind | None = None
    row_count: int = Field(ge=0)


class ProviderProvenanceCoverage(BaseModel):
    """Per-provider rollup: total rows + per-source counts. Aggregates only, no row content."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider: str
    total_rows: int = Field(ge=0)
    per_source: tuple[SourceProvenanceCount, ...] = ()
