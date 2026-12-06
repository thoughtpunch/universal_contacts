"""Minimal end-to-end run: ingest identity signals, resolve, review, merge.

Uses an in-memory database, synthetic people, and null owner-bootstrap readers
(so nothing on this machine is scanned). Run with:

    uv run python examples/quickstart.py
"""

from __future__ import annotations

from datetime import UTC, datetime

from universal_contacts import PeopleEngine
from universal_contacts.bootstrap.contacts_me_proactive import MeCardData
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier
from universal_contacts.schemas.phone import normalize_phone_e164

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


class NullSignalReader:
    """Owner-bootstrap reader that reads nothing (the default one scans macOS)."""

    def read_accounts_db(self) -> None: ...
    def read_mobileme_accounts(self) -> None: ...
    def read_id_fullname(self) -> None: ...
    def read_git_config(self) -> None: ...
    def read_computer_name(self) -> None: ...
    def read_ssh_key_comments(self) -> None: ...
    def read_dscl_realname(self) -> None: ...
    def read_contacts_me(self, seed_emails: list[str]) -> None: ...
    def drain_held(self) -> list:
        return []


class NullFamilyReader:
    def read(self) -> list:
        return []


class NullMeReader:
    def read(self) -> MeCardData:
        return MeCardData()


def signal(source: str, name: str, *identifiers: tuple[IdentifierType, str]) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=kind, value=value, source=source, observed_at=NOW)
            for kind, value in identifiers
        ],
        display_name=IdentityName(value=name, source=source, confidence=0.9),
        source=source,
        co_occurrence_context="quickstart example",
        observed_at=NOW,
    )


def main() -> None:
    engine = PeopleEngine(
        db_path=":memory:",
        now=NOW,
        signal_reader=NullSignalReader(),
        family_reader=NullFamilyReader(),
        me_reader=NullMeReader(),
    )
    engine.initialize()

    ids = engine.assert_identities(
        [
            # Same phone from two sources → hard-identifier merge, no review needed.
            signal(
                "apple_contacts",
                "Marcus Chen",
                (IdentifierType.email, "marcus.chen@example.com"),
                (IdentifierType.phone_e164, "+14155550100"),
            ),
            signal("whatsapp", "Marcus", (IdentifierType.phone_e164, "+14155550100")),
            # Same rare name, no shared identifier → queued for review, never auto-merged.
            signal("gmail", "Zorvan Quillabrook", (IdentifierType.email, "zq@example.com")),
            signal("slack", "Zorvan Quillabrook", (IdentifierType.email, "zorvan@example.org")),
        ]
    )
    print("canonical ids:", [str(i.value)[:8] for i in ids])

    print("\npeople:")
    for person in engine.get_all_known():
        print(f"  {person.preferred_name!r}: {[i.value for i in person.identifiers]}")

    candidates = engine.get_pending_candidates()
    print(f"\nreview queue: {len(candidates)} candidate(s)")
    for cand in candidates:
        print("  ", cand["a_canonical_id"][:8], "<->", cand["b_canonical_id"][:8], cand["reasons"])

    # Lookups go through the same deterministic normalizer the ingest path uses.
    phone = normalize_phone_e164("(415) 555-0100", default_region="US")
    assert phone is not None
    resolved = engine.resolve(
        RawIdentifier(
            identifier_type=IdentifierType.phone_e164,
            value=phone,
            source="lookup",
            observed_at=NOW,
        )
    )
    print(f"\nresolve (415) 555-0100 -> {phone} ->", str(resolved.value)[:8] if resolved else None)


if __name__ == "__main__":
    main()
