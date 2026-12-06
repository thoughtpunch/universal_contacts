"""Provider-agnostic name extraction organ.

This module is the single home for turning partial identity signal into typed
name candidates. It proposes only; PeopleEngine remains responsible for
canonicalization and promotion.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from universal_contacts.schemas.identity import IdentityName, IdentityNameKind
from universal_contacts.schemas.name_extraction import (
    NameCandidate,
    NameCandidateSource,
    NameExtractionInput,
    NameExtractionResult,
)
from universal_contacts.schemas.name_utils import clean_display_name, is_role_address

__all__ = [
    "DeterministicCueSource",
    "EmailLocalPartSource",
    "LLMInferenceMetadataSource",
    "NameCandidate",
    "NameCandidateSource",
    "NameExtractionInput",
    "NameExtractionResult",
    "NameExtractor",
]

_FIRST_NAME_PATTERN = r"([A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ'-]{1,30})"
_NAME_STOPWORDS = frozenset(
    {
        "all",
        "everyone",
        "el",
        "ella",
        "la",
        "owner",
        "team",
        "thank",
        "thanks",
        "there",
        "todos",
        "todas",
        "un",
        "una",
    }
)
_EMAIL_LOCAL_SPLIT_RE = re.compile(r"[.\-_+]")


@dataclass(frozen=True)
class _CuePattern:
    regex: re.Pattern[str]
    language: str


_OWNER_TO_COUNTERPARTY_CUES: tuple[_CuePattern, ...] = (
    _CuePattern(
        re.compile(
            rf"^\s*(?:hi|hey|hello|thanks|thank you),?\s+{_FIRST_NAME_PATTERN}\b",
            re.IGNORECASE,
        ),
        "en",
    ),
    _CuePattern(
        re.compile(
            rf"^\s*(?:hola|gracias|buenos días|buenos dias|buenas tardes|buenas noches),?\s+"
            rf"{_FIRST_NAME_PATTERN}\b",
            re.IGNORECASE,
        ),
        "es",
    ),
)
_COUNTERPARTY_SELF_INTRO_CUES: tuple[_CuePattern, ...] = (
    _CuePattern(
        re.compile(
            rf"\b(?:it'?s|this is|i'?m|i am)\s+{_FIRST_NAME_PATTERN}\b",
            re.IGNORECASE,
        ),
        "en",
    ),
    _CuePattern(
        re.compile(
            rf"\b(?:soy|me llamo|mi nombre es|me dicen|este es|esta es)\s+"
            rf"{_FIRST_NAME_PATTERN}\b",
            re.IGNORECASE,
        ),
        "es",
    ),
)
_SIGNOFF_CUES: tuple[_CuePattern, ...] = (
    _CuePattern(
        re.compile(
            rf"(?:^|\n)\s*(?:--|-|thanks,?|best,?|cheers,?|regards,?)\s+"
            rf"{_FIRST_NAME_PATTERN}\s*$",
            re.IGNORECASE,
        ),
        "en",
    ),
    _CuePattern(
        re.compile(
            rf"(?:^|\n)\s*(?:gracias,?|saludos,?|un abrazo,?|abrazo,?)\s+"
            rf"{_FIRST_NAME_PATTERN}\s*$",
            re.IGNORECASE,
        ),
        "es",
    ),
)


class DeterministicCueSource:
    source_name = "inferred-from-greeting"

    def extract(self, grain: NameExtractionInput) -> Iterable[NameCandidate]:
        if grain.known_name:
            return ()
        text = grain.text.strip()
        if not text:
            return ()
        patterns = (
            _OWNER_TO_COUNTERPARTY_CUES
            if grain.from_owner
            else (*_COUNTERPARTY_SELF_INTRO_CUES, *_SIGNOFF_CUES)
        )
        for cue in patterns:
            match = cue.regex.search(text)
            if match is None:
                continue
            candidate = _clean_first_name(match.group(1))
            if candidate is None:
                continue
            return (
                NameCandidate(
                    name=IdentityName(
                        value=candidate,
                        source=self.source_name,
                        confidence=0.45,
                        kind=IdentityNameKind.candidate,
                    ),
                    evidence_span=match.group(0).strip(),
                    detected_language=cue.language,
                ),
            )
        return ()


class EmailLocalPartSource:
    source_name = "email_local_part"

    def extract(self, grain: NameExtractionInput) -> Iterable[NameCandidate]:
        if grain.metadata.get("allow_email_local_part") is False:
            return ()
        if grain.known_name:
            return ()
        for key in grain.hard_keys:
            if not _looks_like_email(key) or is_role_address(key):
                continue
            inferred = _fallback_email_local_label(key)
            cleaned = clean_display_name(inferred, key) if inferred else None
            if cleaned is None:
                continue
            return (
                NameCandidate(
                    name=IdentityName(
                        value=cleaned,
                        source=self.source_name,
                        confidence=0.35,
                        kind=IdentityNameKind.candidate,
                    ),
                    evidence_span=key,
                    detected_language=None,
                ),
            )
        return ()


class LLMInferenceMetadataSource:
    """Candidate source for LLM inferences piggybacked on a whole-day pass.

    This source intentionally does not call the model. The day-pass / recipe pass owns
    the single LLM call and passes a bounded candidate through the normalized grain.
    """

    source_name = "llm-name-inference"

    def extract(self, grain: NameExtractionInput) -> Iterable[NameCandidate]:
        if grain.known_name:
            return ()
        raw = grain.metadata.get("llm_name_candidate")
        if not isinstance(raw, str):
            return ()
        cleaned = _clean_llm_candidate(raw)
        if cleaned is None:
            return ()
        confidence = grain.metadata.get("llm_name_confidence")
        confidence_float = float(confidence) if isinstance(confidence, int | float) else 0.4
        confidence_float = max(0.1, min(confidence_float, 0.75))
        evidence = grain.metadata.get("llm_name_evidence")
        detected_language = grain.metadata.get("llm_detected_language")
        return (
            NameCandidate(
                name=IdentityName(
                    value=cleaned,
                    source=self.source_name,
                    confidence=confidence_float,
                    kind=IdentityNameKind.candidate,
                ),
                evidence_span=evidence if isinstance(evidence, str) and evidence.strip() else raw,
                detected_language=detected_language
                if isinstance(detected_language, str) and detected_language.strip()
                else None,
            ),
        )


class NameExtractor:
    """Ordered candidate-source registry for name-poor identity nodes."""

    def __init__(
        self,
        *,
        sources: Sequence[NameCandidateSource] | None = None,
        llm: object | None = None,
    ) -> None:
        self._sources = tuple(sources) if sources is not None else self.default_sources()
        self._llm = llm

    @staticmethod
    def default_sources() -> tuple[NameCandidateSource, ...]:
        return (DeterministicCueSource(), LLMInferenceMetadataSource(), EmailLocalPartSource())

    @property
    def llm(self) -> object | None:
        return self._llm

    def extract(self, grain: NameExtractionInput) -> NameExtractionResult:
        reason = _non_person_reason(grain)
        if reason is not None:
            return NameExtractionResult(non_person=True, non_person_reason=reason)
        if grain.known_name:
            return NameExtractionResult()

        candidates: list[NameCandidate] = []
        seen: set[tuple[str, str]] = set()
        for source in self._sources:
            for candidate in source.extract(grain):
                key = (candidate.name.value.casefold(), candidate.name.source)
                if key in seen:
                    continue
                candidates.append(candidate)
                seen.add(key)
        candidates.sort(key=lambda c: c.name.confidence, reverse=True)
        return NameExtractionResult(candidates=tuple(candidates))


def _non_person_reason(grain: NameExtractionInput) -> str | None:
    key_type = (grain.key_type or "").strip().lower()
    if key_type == "service_shortcode":
        return "service_shortcode"
    for key in grain.hard_keys:
        lowered = key.strip().lower()
        if not lowered:
            continue
        if lowered.endswith("@g.us"):
            return "container_jid"
        if lowered.isdigit() and 3 <= len(lowered) <= 6:
            return "service_shortcode"
        if _looks_like_email(lowered) and is_role_address(lowered):
            return "role_email"
    return None


def _looks_like_email(value: str) -> bool:
    return "@" in value and "." in value.rsplit("@", 1)[-1] and not value.endswith("@g.us")


def _fallback_email_local_label(email: str) -> str | None:
    local = email.rsplit("@", 1)[0].lower()
    tokens = [token for token in _EMAIL_LOCAL_SPLIT_RE.split(local) if token]
    if not tokens or len(tokens) > 3:
        return None
    if any(token in _NAME_STOPWORDS or is_role_address(token) for token in tokens):
        return None
    if any(not token.isalpha() or len(token) < 2 for token in tokens):
        return None
    return " ".join(token.title() for token in tokens)


def _clean_first_name(raw: str) -> str | None:
    token = raw.strip().split()[0].strip("'\".,:;!?()[]{}")
    if not token or not token.replace("'", "").isalpha():
        return None
    token = token[:1].upper() + token[1:].lower()
    if len(token) < 2 or token.lower() in _NAME_STOPWORDS:
        return None
    return token


def _clean_llm_candidate(raw: str) -> str | None:
    cleaned = clean_display_name(raw, "")
    if cleaned is None:
        return None
    tokens = cleaned.split()
    if not tokens or len(tokens) > 3:
        return None
    if any(token.lower() in _NAME_STOPWORDS or is_role_address(token) for token in tokens):
        return None
    if not any(token.replace("'", "").replace("-", "").isalpha() for token in tokens):
        return None
    return cleaned
