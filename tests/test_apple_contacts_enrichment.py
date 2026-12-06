"""Tests for AppleContactsProvider phone-only enrichment enqueueing."""

from datetime import UTC, datetime

import pytest

from universal_contacts.providers.apple_contacts import AppleContactsProvider
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier
from universal_contacts.testing.factories import make_identifier, make_identity_signal

NOW = datetime(2026, 6, 14, tzinfo=UTC)


class FakeEnrichmentSink:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str]] = []

    def enqueue_enrichment(self, number: str, context_messages: list[str], source: str) -> None:
        self.calls.append((number, context_messages, source))

    def is_enriched(self, number: str) -> bool:
        return False


class FakeIdentitySink:
    def assert_identities(self, signals: list[IdentitySignal]) -> list:  # type: ignore[type-arg]
        return []


def _signal(identifiers: list[RawIdentifier], is_self: bool = False) -> IdentitySignal:
    return make_identity_signal(
        identifiers,
        co_occurrence_context="apple_contacts: Someone",
        display_name=IdentityName(value="Someone", source="apple_contacts", confidence=0.8),
        source="apple_contacts",
        observed_at=NOW,
        is_self=is_self,
    )


def _phone(value: str) -> RawIdentifier:
    return make_identifier(
        value,
        identifier_type=IdentifierType.phone_e164,
        source="apple_contacts",
        observed_at=NOW,
    )


def _email(value: str) -> RawIdentifier:
    return make_identifier(
        value,
        identifier_type=IdentifierType.email,
        source="apple_contacts",
        observed_at=NOW,
    )


@pytest.mark.unit
def test_phone_only_contact_triggers_enqueue() -> None:
    sink = FakeEnrichmentSink()
    provider = AppleContactsProvider(
        identity_sink=FakeIdentitySink(), now=NOW, enrichment_sink=sink
    )
    provider._enqueue_phone_only_enrichment([_signal([_phone("+15555550100")])])
    assert sink.calls == [("+15555550100", [], "apple_contacts")]


@pytest.mark.unit
def test_contact_with_email_does_not_enqueue() -> None:
    sink = FakeEnrichmentSink()
    provider = AppleContactsProvider(
        identity_sink=FakeIdentitySink(), now=NOW, enrichment_sink=sink
    )
    provider._enqueue_phone_only_enrichment(
        [_signal([_phone("+15555550100"), _email("bob@example.org")])]
    )
    assert sink.calls == []


@pytest.mark.unit
def test_self_contact_not_enqueued() -> None:
    sink = FakeEnrichmentSink()
    provider = AppleContactsProvider(
        identity_sink=FakeIdentitySink(), now=NOW, enrichment_sink=sink
    )
    provider._enqueue_phone_only_enrichment([_signal([_phone("+15555550100")], is_self=True)])
    assert sink.calls == []


@pytest.mark.unit
def test_no_enrichment_sink_is_noop() -> None:
    # Provider with no enrichment_sink must not raise when sync path skips enqueue.
    provider = AppleContactsProvider(identity_sink=FakeIdentitySink(), now=NOW)
    assert provider._enrichment_sink is None
