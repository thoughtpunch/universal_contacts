"""macOS Tier 0 owner identity signal readers.

Each reader is independent and returns None / empty on any failure — never raises.
Priority order (highest confidence first):
  200 — Apple ID (MobileMeAccounts plist): explicit account sign-in
  150 — macOS directory services (dscl): system user account
  130 — git global config: developer-configured identity
  100 — computer name (scutil --get ComputerName): "Alex's MacBook" → "Alex"
   80 — SSH public key comments: often user@host or email

Only the Apple ID reader yields an email address reliably. The others provide a
display name as a fallback for preferred_name when no email is available.
"""

from __future__ import annotations

import configparser
import logging
import plistlib
import re
import subprocess
from pathlib import Path

logger = logging.getLogger("universal_contacts.bootstrap.owner_signals")

_SOURCE = "owner_bootstrap"


def read_mobileme_accounts() -> tuple[str, str | None] | None:
    """Read Apple ID email + full name from MobileMeAccounts plist.

    Returns (email, full_name | None), or None if unavailable.
    """
    try:
        result = subprocess.run(
            ["defaults", "export", "MobileMeAccounts", "-"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0 or not result.stdout:
            return None
        data = plistlib.loads(result.stdout)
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
        return email, full_name
    except Exception:
        logger.warning("owner_signal_read_failed", extra={"source": "mobileme_accounts"})
        return None


def read_dscl_realname() -> str | None:
    """Read the system user's RealName from macOS directory services.

    Returns the full name string, or None if unavailable.
    """
    try:
        import os

        username = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        if not username:
            result = subprocess.run(
                ["whoami"], capture_output=True, timeout=3, text=True, check=False
            )
            username = result.stdout.strip() if result.returncode == 0 else ""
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
        # Output: "RealName:\n Gabe Rivera\n"
        lines = result.stdout.strip().splitlines()
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("RealName"):
                return stripped
        return None
    except Exception:
        logger.warning("owner_signal_read_failed", extra={"source": "dscl_realname"})
        return None


def read_git_config() -> tuple[str | None, str | None]:
    """Read user.name and user.email from ~/.gitconfig.

    Returns (name | None, email | None).
    """
    try:
        gitconfig = Path.home() / ".gitconfig"
        if not gitconfig.exists():
            return None, None
        parser = configparser.ConfigParser()
        parser.read(str(gitconfig))
        name = parser.get("user", "name", fallback=None)
        email = parser.get("user", "email", fallback=None)
        return name or None, email or None
    except Exception:
        logger.warning("owner_signal_read_failed", extra={"source": "git_config"})
        return None, None


def read_computer_name() -> str | None:
    """Extract owner's first name from macOS computer name.

    "Alex's MacBook Pro" → "Alex"
    "MacBook Pro" (no possessive) → None
    """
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
        name = result.stdout.strip()
        # Extract word before possessive marker
        match = re.match(r"^([A-Za-z][A-Za-z-]*)'s?\s", name)
        if match:
            candidate = match.group(1)
            # Exclude generic words that aren't names
            if candidate.lower() not in ("the", "my", "a", "an"):
                return candidate
        return None
    except Exception:
        logger.warning("owner_signal_read_failed", extra={"source": "computer_name"})
        return None


def read_ssh_key_comments() -> list[str]:
    """Extract email addresses or user@host strings from ~/.ssh/*.pub key comments.

    Returns a list of candidate identity strings (may be empty).
    """
    try:
        ssh_dir = Path.home() / ".ssh"
        if not ssh_dir.exists():
            return []
        candidates: list[str] = []
        for pub_key in ssh_dir.glob("*.pub"):
            try:
                text = pub_key.read_text(errors="ignore").strip()
                parts = text.split()
                if len(parts) >= 3:
                    comment = parts[2]
                    # Accept user@host (looks like an email or user@machine)
                    if "@" in comment and "." in comment.split("@")[-1]:
                        candidates.append(comment)
            except Exception:
                continue
        return candidates
    except Exception:
        logger.warning("owner_signal_read_failed", extra={"source": "ssh_key_comments"})
        return []
