"""Produce-side completeness contracts (RZI-019 — no hollow writes).

A `CompletenessContract` declares, beside the schema it describes, which column must be REAL
(non-blank / non-default / non-NULL) and under which row-scoped condition. Contracts are
conditional by design — a blanket NOT NULL over a legitimately sparse column is a design error.
Every contract names its producer (engine.stage) and the exact remediation command, so a
regression is always attributed and actionable (E039 spirit), never a bare alarm.

Engines export `completeness_contracts()` beside their `storage.py` (an explicit
empty-with-reason is allowed). The host's evaluator was not vendored; here the contracts
and table classifications are declarations validated at construction.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["CompletenessContract", "TableClassification"]


class TableClassification(BaseModel):
    """Total ``required | sparse`` classification of one engine-owned table's columns.

    Every column of an engine-owned table is exactly one of:

    - **required** — a column a valid row cannot omit: a canonical id / text PRIMARY KEY, a
      foreign key, a join key (``thread_id``/``chat_id``/``calendar_id``/``event_id``/
      ``message_id``/``day``), provenance (``source``/``source_id``/``source_item_id``), an
      owner/entity reference, or a required enum/value. The DB backstops it with ``NOT NULL``
      (and, for TEXT, an inline ``CHECK (<col> <> '')`` non-empty guard). Gate **E046** fails the
      build if a ``required`` column lacks that constraint.
    - **sparse** — every other column, each carrying a written one-line reason. A ``sparse``
      column is either *genuinely nullable* (legitimately absent under a stated condition) or
      *NOT NULL but not subject to the empty-string CHECK* (an audit/observation timestamp, a
      numeric score/flag, or free-text/serialized-JSON content — there is no empty-sentinel
      hazard, or the value is filled by a DB trigger / producer after insert).

    This is the schema-level companion to :class:`CompletenessContract` (row-content
    completeness): ``TableClassification`` declares *which columns must be structurally real*,
    the DDL enforces it, and E046 proves the two agree — so a new column can never slip in
    unclassified and a ``required`` column can never lose its constraint.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    store: str = Field(description="Registered store name (storage-path registry key).")
    table: str = Field(description="Table these column classifications describe.")
    required: tuple[str, ...] = Field(
        default=(),
        description="Columns a valid row cannot omit (NOT NULL + CHECK<>'' for text; E046).",
    )
    sparse: dict[str, str] = Field(
        default_factory=dict,
        description="Every other column mapped to its written one-line reason.",
    )

    @model_validator(mode="after")
    def _total_and_disjoint(self) -> TableClassification:
        overlap = set(self.required) & set(self.sparse)
        if overlap:
            raise ValueError(
                f"{self.store}.{self.table}: columns classified BOTH required and sparse: "
                f"{sorted(overlap)}"
            )
        if len(set(self.required)) != len(self.required):
            raise ValueError(f"{self.store}.{self.table}: duplicate column in required[]")
        for col, reason in self.sparse.items():
            if not (reason or "").strip():
                raise ValueError(
                    f"{self.store}.{self.table}.{col}: a sparse column requires a written reason"
                )
        return self


class CompletenessContract(BaseModel):
    """One conditional required-real declaration for a stored column."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    store: str = Field(description="Registered store name (storage-path registry key).")
    table: str = Field(description="Table the contract applies to.")
    column: str = Field(description="The column that must be real in scope.")
    predicate_sql: str = Field(
        description="SQL boolean expression meaning 'this row's column is REAL'."
    )
    condition_sql: str | None = Field(
        default=None,
        description="Row-scope condition; None = every row is in scope.",
    )
    threshold: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Max tolerated hollow share (0.0 = none).",
    )
    threshold_reason: str | None = Field(
        default=None, description="REQUIRED written reason when threshold > 0."
    )
    producer: str = Field(description="Owning producer, engine.stage form.")
    remediation: str = Field(description="Exact command that repairs/backfills the column.")
    enforce_at_write: bool = Field(
        default=False,
        description="Also asserted in the owning storage layer at write time.",
    )

    @model_validator(mode="after")
    def _nonzero_threshold_needs_reason(self) -> CompletenessContract:
        if self.threshold > 0 and not (self.threshold_reason or "").strip():
            raise ValueError("A nonzero completeness threshold requires a written reason.")
        return self
