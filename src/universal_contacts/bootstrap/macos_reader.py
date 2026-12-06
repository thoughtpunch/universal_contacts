"""MacOSSignalReader — concrete implementation of OwnerSignalReader.

Reads all seven macOS Tier 0/1 owner identity signal sources. Each method returns
None on any failure (never raises). Logs WARNING with owner_signal_read_failed
and source= field on error.
"""

from __future__ import annotations

import configparser
import logging
import os
import plistlib
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from universal_contacts.bootstrap.signals import HeldOwnerSignal, OwnerSignal
from universal_contacts.schemas.db import ReaderTrace, readonly_uri

logger = logging.getLogger("universal_contacts.bootstrap.macos_reader")

READER_TRACES: dict[str, ReaderTrace] = {
    "accounts_db_owner_signal": ReaderTrace(
        read_model_owner="owner-ground-truth bootstrap (owner identity candidates)",
        read_shape=(
            "active account usernames + account types from the owner's own "
            "Accounts4.sqlite — owner-identity signal only"
        ),
        inclusion_predicate=(
            "reads ONLY the logged-in owner's OS account store to propose the owner's own "
            "identities for explicit confirmation (RZI-003; no third-party rows exist here)"
        ),
        degraded_state=(
            "permission-denied is a typed HeldOwnerSignal ('N accounts hidden' + FDA "
            "remediation), source-absent is None — never a silent miss"
        ),
    ),
}

_CONSUMER_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "yahoo.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "protonmail.com",
        "proton.me",
    }
)

_APPLE_ID_TYPES = frozenset(
    {
        "com.apple.account.AppleAccount",
        "com.apple.account.AppleIDAuthentication",
        "com.apple.account.idms",
    }
)

_GOOGLE_TYPE = "com.apple.account.Google"

# git user.name values that look like handles rather than real names
_HANDLE_RE = re.compile(r"^[a-z0-9_-]+$")


_FDA_REMEDIATION = (
    "Grant Full Disk Access to Universal Contacts in System Settings → Privacy & Security → "
    "Full Disk Access, then re-check access."
)
_CONTACTS_REMEDIATION = (
    "Allow Universal Contacts to access Contacts in System Settings → Privacy & Security → Contacts, "
    "then re-check access."
)


class MacOSSignalReader:
    """Reads owner identity signals from macOS Tier 0/1 sources.

    macos-permission-attribution: a permission-DENIED read never collapses into the same bare
    ``None`` as "source not present" — it accumulates a typed :class:`HeldOwnerSignal`
    (drained via :meth:`drain_held`) so the owner-confirm surface can render the honest
    "N accounts hidden" aggregate with the exact remediation (RZI-007/RZI-018).
    """

    def __init__(self) -> None:
        self._held: list[HeldOwnerSignal] = []

    def drain_held(self) -> list[HeldOwnerSignal]:
        """Return + clear the permission-denied reads accumulated since the last drain."""
        held, self._held = self._held, []
        return held

    def _hold(self, source: str, reason: str, remediation: str) -> None:
        self._held.append(HeldOwnerSignal(source=source, reason=reason, remediation=remediation))
        logger.warning(
            "owner_signal_held",
            extra={"source": source, "reason": reason, "user_action": remediation},
        )

    def read_accounts_db(self) -> OwnerSignal | None:
        """Priority 1: All configured email accounts from Accounts4.sqlite (confidence 0.97)."""
        try:
            db_path = Path.home() / "Library/Accounts/Accounts4.sqlite"
            # FDA gate: ~/Library/Accounts exists for EVERY macOS user, but a no-FDA process
            # sees it as absent/unreadable (TCC blocks the stat). So: ~/Library present but the
            # Accounts dir invisible or unreadable = permission-denied → held, never a silent
            # None (the 1-of-8-identities bug). No ~/Library at all = not a macOS home → absent.
            if not db_path.exists():
                library = db_path.parent.parent
                accounts_dir = db_path.parent
                if library.exists() and (
                    not accounts_dir.exists() or not os.access(accounts_dir, os.R_OK)
                ):
                    self._hold("accounts_db", "full_disk_access_denied", _FDA_REMEDIATION)
                return None
            if not os.access(db_path, os.R_OK):
                self._hold("accounts_db", "full_disk_access_denied", _FDA_REMEDIATION)
                return None
            try:
                conn = sqlite3.connect(readonly_uri(db_path), uri=True)
            except sqlite3.OperationalError:
                self._hold("accounts_db", "full_disk_access_denied", _FDA_REMEDIATION)
                return None
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT a.ZUSERNAME, t.ZIDENTIFIER as ZTYPE
                FROM ZACCOUNT a
                LEFT JOIN ZACCOUNTTYPE t ON a.ZACCOUNTTYPE = t.Z_PK
                WHERE a.ZACTIVE = 1 AND a.ZUSERNAME IS NOT NULL
                """,
            ).fetchall()
            conn.close()

            if not rows:
                return None

            apple_id_email: str | None = None
            all_emails: list[str] = []
            work_domains: list[str] = []

            for row in rows:
                username: str = row["ZUSERNAME"]
                ztype: str = row["ZTYPE"] or ""
                if not username or "@" not in username:
                    continue
                norm = username.lower()
                if norm in all_emails:
                    continue
                all_emails.append(norm)

                if ztype in _APPLE_ID_TYPES and apple_id_email is None:
                    apple_id_email = norm

                if ztype == _GOOGLE_TYPE:
                    domain = norm.split("@")[-1]
                    if domain not in _CONSUMER_DOMAINS and domain not in work_domains:
                        work_domains.append(domain)

            if not all_emails:
                return None

            confidence = 0.97 if apple_id_email else 0.90
            primary = apple_id_email or all_emails[0]
            # Put primary first, include all others
            ordered = [primary] + [e for e in all_emails if e != primary]

            return OwnerSignal(
                name=None,
                emails=ordered,
                confidence=confidence,
                source="accounts_db",
                work_domains=work_domains,
            )
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "accounts_db"})
            return None

    def read_mobileme_accounts(self) -> OwnerSignal | None:
        """Priority 2: Apple ID email + name from MobileMeAccounts.plist (confidence 0.95)."""
        try:
            plist_path = Path.home() / "Library/Preferences/MobileMeAccounts.plist"
            if not plist_path.exists():
                return None
            with open(plist_path, "rb") as f:
                data = plistlib.load(f)
            accounts = data.get("Accounts") or []
            if not accounts:
                return None
            account = accounts[0]
            email: str | None = account.get("AccountID") or None
            if not email:
                return None
            full_name: str | None = None
            for svc in account.get("Services") or []:
                if isinstance(svc, dict) and svc.get("FullUserName"):
                    full_name = str(svc["FullUserName"])
                    break
            return OwnerSignal(
                name=full_name,
                emails=[email],
                confidence=0.95,
                source="mobileme_accounts",
            )
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "mobileme_accounts"})
            return None

    def read_id_fullname(self) -> OwnerSignal | None:
        """Priority 3: the logged-in user's full name (confidence 0.75).

        ``NSFullUserName()`` first (no TCC gate — the always-available name seed even when every
        permission-gated reader is held), falling back to ``id -F``.
        """
        try:
            from Foundation import NSFullUserName  # pyobjc macOS-only

            name = str(NSFullUserName() or "").strip()
            if name:
                return OwnerSignal(name=name, emails=[], confidence=0.75, source="id_fullname")
        except ImportError:
            pass
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "ns_full_user_name"})
        try:
            result = subprocess.run(
                ["id", "-F"],
                capture_output=True,
                timeout=3,
                text=True,
                check=False,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            name = result.stdout.strip()
            return OwnerSignal(
                name=name,
                emails=[],
                confidence=0.75,
                source="id_fullname",
            )
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "id_fullname"})
            return None

    def read_git_config(self) -> OwnerSignal | None:
        """Priority 4: ~/.gitconfig user.email; user.name only if not a handle (confidence 0.75)."""
        try:
            gitconfig = Path.home() / ".gitconfig"
            if not gitconfig.exists():
                return None
            parser = configparser.ConfigParser()
            parser.read(str(gitconfig))
            raw_name = parser.get("user", "name", fallback=None) or None
            email = parser.get("user", "email", fallback=None) or None
            if not raw_name and not email:
                return None
            name = _valid_name(raw_name)
            return OwnerSignal(
                name=name,
                emails=[email] if email else [],
                confidence=0.75,
                source="git_config",
            )
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "git_config"})
            return None

    def read_computer_name(self) -> OwnerSignal | None:
        """Priority 5: extract first name from possessive computer name (confidence 0.50)."""
        try:
            result = subprocess.run(
                ["scutil", "--get", "ComputerName"],
                capture_output=True,
                timeout=5,
                text=True,
                check=False,
            )
            if result.returncode != 0 or not result.stdout:
                return None
            computer_name = result.stdout.strip()
            match = re.match(r"^([A-Za-z][A-Za-z-]*)'s?\s", computer_name)
            if not match:
                return None
            candidate = match.group(1)
            if candidate.lower() in ("the", "my", "a", "an"):
                return None
            return OwnerSignal(
                name=candidate,
                emails=[],
                confidence=0.50,
                source="computer_name",
            )
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "computer_name"})
            return None

    def read_ssh_key_comments(self) -> OwnerSignal | None:
        """Priority 6: email-shaped comments from ~/.ssh/*.pub files (confidence 0.40)."""
        try:
            ssh_dir = Path.home() / ".ssh"
            if not ssh_dir.exists():
                return None
            emails: list[str] = []
            for pub_key in sorted(ssh_dir.glob("*.pub")):
                try:
                    text = pub_key.read_text(errors="ignore").strip()
                    parts = text.split()
                    if len(parts) >= 3:
                        comment = parts[2]
                        if "@" in comment and "." in comment.split("@")[-1]:
                            emails.append(comment)
                except Exception:
                    continue
            if not emails:
                return None
            return OwnerSignal(
                name=None,
                emails=emails,
                confidence=0.40,
                source="ssh_key_comments",
            )
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "ssh_key_comments"})
            return None

    def read_dscl_realname(self) -> OwnerSignal | None:
        """Priority 7: dscl directory services RealName (confidence 0.30; broken on modern Macs)."""
        try:
            import os

            username = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
            if not username:
                r = subprocess.run(
                    ["whoami"], capture_output=True, timeout=3, text=True, check=False
                )
                username = r.stdout.strip() if r.returncode == 0 else ""
            if not username:
                return None
            result = subprocess.run(
                ["dscl", ".", "read", f"/Users/{username}", "RealName"],
                capture_output=True,
                timeout=5,
                text=True,
                check=False,
            )
            if result.returncode != 0 or not result.stdout:
                return None
            lines = result.stdout.strip().splitlines()
            for line in lines:
                stripped = line.strip()
                if stripped and not stripped.startswith("RealName"):
                    return OwnerSignal(
                        name=stripped,
                        emails=[],
                        confidence=0.30,
                        source="dscl_realname",
                    )
            return None
        except Exception:
            logger.warning("owner_signal_read_failed", extra={"source": "dscl_realname"})
            return None

    def read_contacts_me(self, seed_emails: list[str]) -> OwnerSignal | None:
        """Contacts-derived owner identities via the Me card + co-membership expansion.

        The macOS "Me" designation is often on a SPARSE card, while the owner's rich identity (all
        their emails) lives on same-person Contacts cards. Rather than guess by name (noisy), this
        expands from KNOWN owner emails (``seed_emails`` — configured accounts / Apple ID): any
        Contacts card that CONTAINS a known-you email means every email on that card is also you.
        Returns one high-confidence signal carrying the Me-card name + all co-located emails, so the
        onboarding confirm step can surface every disparate identity for one-shot merge/link.

        Needs Contacts authorization + pyobjc (universal-contacts[macos]); returns None otherwise (never
        raises). Aggregates only — no contact content is logged.
        """
        try:
            import Contacts  # pyobjc macOS-only
        except ImportError:
            return None
        try:
            _AUTHORIZED = 3
            if Contacts.CNContactStore.authorizationStatusForEntityType_(0) != _AUTHORIZED:
                # Unauthorized Contacts is a fixable permission state, not an absent source —
                # held with the exact remediation, never a silent skip.
                self._hold("contacts_me", "contacts_unauthorized", _CONTACTS_REMEDIATION)
                return None
            store = Contacts.CNContactStore.alloc().init()
            keys = [
                Contacts.CNContactGivenNameKey,
                Contacts.CNContactFamilyNameKey,
                Contacts.CNContactEmailAddressesKey,
            ]
            found_emails: set[str] = set()
            best_name: str | None = None

            def _absorb(contact: object) -> None:
                nonlocal best_name
                given = str(_call(contact, "givenName") or "").strip()
                family = str(_call(contact, "familyName") or "").strip()
                name = f"{given} {family}".strip()
                if name and (best_name is None or len(name) > len(best_name)):
                    best_name = name
                for lv in _call(contact, "emailAddresses") or []:
                    value = str(_call(lv, "value") or "").strip()
                    if value:
                        found_emails.add(value)

            # The Me card (its name is the owner's real name even when its emails are sparse).
            me_ids = list(store.meContactIdentifiers_(None) or [])
            if me_ids:
                pred = Contacts.CNContact.predicateForContactsWithIdentifiers_(me_ids)
                contacts, _err = store.unifiedContactsMatchingPredicate_keysToFetch_error_(
                    pred, keys, None
                )
                for contact in contacts or []:
                    _absorb(contact)

            # Co-membership: a card holding a known-you email is you → absorb ALL its emails.
            for seed in seed_emails:
                if not seed:
                    continue
                pred = Contacts.CNContact.predicateForContactsMatchingEmailAddress_(seed)
                contacts, _err = store.unifiedContactsMatchingPredicate_keysToFetch_error_(
                    pred, keys, None
                )
                for contact in contacts or []:
                    _absorb(contact)

            if not found_emails and not best_name:
                return None
            return OwnerSignal(
                name=best_name,
                emails=sorted(found_emails),
                confidence=0.90,
                source="contacts_me",
            )
        except Exception:
            logger.warning(
                "owner_signal_read_failed", extra={"source": "contacts_me"}, exc_info=True
            )
            return None


def _call(obj: object, name: str) -> Any:
    """Call a pyobjc accessor method (falls back to attribute) — None on absence.

    Returns ``Any``: the pyobjc dynamic boundary genuinely yields untyped Objective-C values
    (strings, label-value arrays); callers narrow at use.
    """
    try:
        return getattr(obj, name)()
    except (AttributeError, TypeError):
        try:
            return getattr(obj, name)
        except AttributeError:
            return None


def _valid_name(raw: str | None) -> str | None:
    """Return None if raw looks like a handle/username rather than a real name."""
    if not raw:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    # Single token that matches handle pattern — skip it
    if " " not in stripped and _HANDLE_RE.match(stripped):
        return None
    return stripped
