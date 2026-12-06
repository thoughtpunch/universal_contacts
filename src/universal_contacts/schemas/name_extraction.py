"""Shared transport types for provider-agnostic name extraction."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from universal_contacts.schemas.identity import IdentityName

__all__ = [
    "NameCandidate",
    "NameCandidateSource",
    "NameExtractionInput",
    "NameExtractionResult",
    "NameExtractorProtocol",
]


@dataclass(frozen=True)
class NameExtractionInput:
    """Normalized grain consumed by every name extraction source."""

    text: str = ""
    from_owner: bool = False
    hard_keys: tuple[str, ...] = ()
    key_type: str | None = None
    channel: str = ""
    known_name: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class NameCandidate:
    """A proposed name plus provenance that does not fit on IdentityName."""

    name: IdentityName
    evidence_span: str | None = None
    detected_language: str | None = None


@dataclass(frozen=True)
class NameExtractionResult:
    candidates: tuple[NameCandidate, ...] = ()
    non_person: bool = False
    non_person_reason: str | None = None


@runtime_checkable
class NameCandidateSource(Protocol):
    source_name: str

    def extract(self, grain: NameExtractionInput) -> Iterable[NameCandidate]: ...


@runtime_checkable
class NameExtractorProtocol(Protocol):
    def extract(self, grain: NameExtractionInput) -> NameExtractionResult: ...
