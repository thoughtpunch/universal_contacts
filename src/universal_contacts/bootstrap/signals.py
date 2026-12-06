"""OwnerSignal dataclass and OwnerSignalReader Protocol.

OwnerSignalReader is injected into OwnerGroundTruthBootstrap. Production code uses
MacOSSignalReader (macos_reader.py). Tests inject a mock that returns deterministic
data without any subprocess or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class OwnerSignal:
    """A single owner identity signal from one OS-level source."""

    name: str | None
    emails: list[str]
    confidence: float
    source: str
    work_domains: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HeldOwnerSignal:
    """A permission-denied owner-signal read, held honestly (RZI-007/RZI-018).

    macos-permission-attribution: "source not present" returns None (nothing exists to read),
    but "permission denied" MUST NOT collapse into the same bare None — the source exists and
    the owner can fix access. The reader emits this typed record instead; the owner-candidate
    builder aggregates them so the confirm surface can say "N accounts hidden — grant Full
    Disk Access to Universal Contacts" with the exact remediation.
    """

    source: str
    reason: str  # e.g. "full_disk_access_denied", "contacts_unauthorized"
    remediation: str  # exact owner action, naming the real control/pane


@runtime_checkable
class OwnerSignalReader(Protocol):
    """Protocol for reading owner identity signals from OS-level sources.

    Each method returns an OwnerSignal or None if the source is unavailable.
    Implementations MUST NOT raise — return None / [] on any failure.
    """

    def read_accounts_db(self) -> OwnerSignal | None:
        """Priority 1: All email accounts from ~/Library/Accounts/Accounts4.sqlite."""
        ...

    def read_mobileme_accounts(self) -> OwnerSignal | None:
        """Priority 2: Apple ID from MobileMeAccounts.plist (direct file read)."""
        ...

    def read_id_fullname(self) -> OwnerSignal | None:
        """Priority 3: macOS display name via `id -F` — works on Apple ID accounts."""
        ...

    def read_git_config(self) -> OwnerSignal | None:
        """Priority 4: ~/.gitconfig user.email (user.name skipped if handle)."""
        ...

    def read_computer_name(self) -> OwnerSignal | None:
        """Priority 5: possessive-parsed computer name ("Alex's MacBook" → "Alex")."""
        ...

    def read_ssh_key_comments(self) -> OwnerSignal | None:
        """Priority 6: email-shaped comments from ~/.ssh/*.pub files."""
        ...

    def read_dscl_realname(self) -> OwnerSignal | None:
        """Priority 7: dscl RealName — broken on most modern Macs, confidence 0.30."""
        ...

    def read_contacts_me(self, seed_emails: list[str]) -> OwnerSignal | None:
        """Contacts Me card + co-membership expansion from known owner emails (confidence 0.90)."""
        ...

    def drain_held(self) -> list[HeldOwnerSignal]:
        """Permission-denied reads accumulated since the last drain (typed, never a bare None)."""
        ...


class NullOwnerSignalReader:
    """Represent an explicit absence of host identity sources."""

    def read_accounts_db(self) -> None:
        return None

    read_mobileme_accounts = read_accounts_db
    read_id_fullname = read_accounts_db
    read_git_config = read_accounts_db
    read_computer_name = read_accounts_db
    read_ssh_key_comments = read_accounts_db
    read_dscl_realname = read_accounts_db

    def read_contacts_me(self, seed_emails: list[str]) -> None:
        return None

    def drain_held(self) -> list[HeldOwnerSignal]:
        return []
