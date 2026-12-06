"""Produce-side completeness contracts (RZI-019 — no hollow writes).

A `CompletenessContract` declares, beside the schema it describes, which column must be REAL
(non-blank / non-default / non-NULL) and under which row-scoped condition. Contracts are
conditional by design — a blanket NOT NULL over a legitimately sparse column is a design error.
Every contract names its producer (engine.stage) and the exact remediation command, so a
regression is always attributed and actionable (E039 spirit), never a bare alarm.

Evaluation is aggregate-only SQL over read-only connections (`connect_readonly`, E032):
counts and shares — never row content, identifiers, or PII.

Engines export `completeness_contracts()` beside their `storage.py` (an explicit
empty-with-reason is allowed); the backplane aggregates them and the one evaluator backs
`completeness checks`, the verify testrail, the nightly pass, and the `data_completeness`
readiness gate.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from universal_contacts.schemas.db import connect_readonly

__all__ = [
    "CompletenessContract",
    "ContractResult",
    "TableClassification",
    "evaluate_contract",
    "evaluate_contracts",
]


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

    def classified_columns(self) -> frozenset[str]:
        """Every column this classification accounts for (the union of required and sparse)."""
        return frozenset(self.required) | frozenset(self.sparse.keys())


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


class ContractResult(BaseModel):
    """Aggregate evaluation of one contract — counts and shares only, never row content."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    contract: CompletenessContract
    rows_in_scope: int
    hollow_rows: int
    hollow_share: float
    passed: bool
    error: str | None = None


def evaluate_contract(conn: sqlite3.Connection, contract: CompletenessContract) -> ContractResult:
    """Evaluate one contract over an open (read-only) connection. Aggregates only."""
    where = f"WHERE {contract.condition_sql}" if contract.condition_sql else ""
    try:
        row = conn.execute(
            f"SELECT COUNT(*), "
            f"COALESCE(SUM(CASE WHEN NOT ({contract.predicate_sql}) THEN 1 ELSE 0 END), 0) "
            f"FROM {contract.table} {where}"
        ).fetchone()
    except sqlite3.Error as exc:
        # A missing table/column is itself a finding (the schema drifted from its contract).
        return ContractResult(
            contract=contract,
            rows_in_scope=0,
            hollow_rows=0,
            hollow_share=0.0,
            passed=False,
            error=str(exc),
        )
    in_scope, hollow = int(row[0]), int(row[1])
    share = (hollow / in_scope) if in_scope else 0.0
    return ContractResult(
        contract=contract,
        rows_in_scope=in_scope,
        hollow_rows=hollow,
        hollow_share=share,
        passed=share <= contract.threshold,
        error=None,
    )


def evaluate_contracts(
    store_paths: dict[str, Path | str], contracts: list[CompletenessContract]
) -> list[ContractResult]:
    """Evaluate contracts over registered stores via read-only connections (E032).

    A contract whose store is not in ``store_paths`` (or whose file does not exist yet — a
    fresh root) evaluates as passed-with-zero-scope: an empty store has no hollow rows.
    """
    results: list[ContractResult] = []
    for contract in contracts:
        path = store_paths.get(contract.store)
        if path is None or not Path(path).exists():
            results.append(
                ContractResult(
                    contract=contract,
                    rows_in_scope=0,
                    hollow_rows=0,
                    hollow_share=0.0,
                    passed=True,
                    error=None,
                )
            )
            continue
        with connect_readonly(str(path)) as conn:
            results.append(evaluate_contract(conn, contract))
    return results
