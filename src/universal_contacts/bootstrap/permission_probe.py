"""Bounded real-read probes of the macOS permission-gated sources (RZI-018 probe-don't-infer).

Each probe attempts the smallest real read that exercises the actual grant: one sqlite row from
Accounts4.sqlite (FDA), the Contacts authorization status (TCC), the Calendar authorization status
and a bounded calendar-list read (TCC), and one sqlite row from the Messages chat.db (FDA).
Grant-access readiness derives from these outcomes — never a status flag — so the owner can never
see ✓ over a read that would fail (the OWNER_NOT_SET root cause). Aggregates only: no row content
leaves the probe.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from universal_contacts.schemas.db import ReaderTrace, connect_readonly
from universal_contacts.schemas.permissions import (
    FDA_MANUAL_ADD_REMEDIATION,
    FDA_SETTINGS_DEEP_LINK,
    PermissionProbe,
    promptable_stale_grant_diagnostic,
)

logger = logging.getLogger("universal_contacts.bootstrap.permission_probe")

READER_TRACES: dict[str, ReaderTrace] = {
    "permission_probe_bounded_read": ReaderTrace(
        read_model_owner="macos-permission-attribution grant-access probes",
        read_shape=(
            "one sqlite_master schema row per gated OS store (Accounts4.sqlite, Messages "
            "chat.db) plus bounded Contacts/Calendar probe reads — probe-only; no application "
            "rows, no content"
        ),
        inclusion_predicate=(
            "probes ONLY the owner's own OS stores to answer 'can Universal Contacts read this, as whom'; "
            "no row is surfaced, stored, or ingested (RZI-017 untouched)"
        ),
        degraded_state=(
            "a failed open is the honest degraded verdict itself (granted=false + typed reason "
            "+ remediation) — never retried into a fake grant"
        ),
    ),
}

__all__ = [
    "probes_attribution",
    "request_all_promptable",
    "request_permission",
    "run_permission_probes",
]

# Promptable sources have a macOS request API that BOTH pops the native TCC prompt AND registers the
# app in its Privacy list. Full Disk Access sources (accounts_db, messages_db) have neither — they
# are granted only by manually adding the app, so their remediation is the manual-add copy, never a
# request action (macos-permission-attribution; RZI-018 probe honesty).
_PROMPTABLE_SOURCES = frozenset({"contacts", "calendar"})

# macOS System Settings deep-links to the per-permission Privacy panes (RZI-025): the ONLY
# remediation for a DENIED promptable permission (macOS prompts only from not-determined).
_CONTACTS_SETTINGS_DEEP_LINK = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Contacts"
)
_CALENDAR_SETTINGS_DEEP_LINK = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars"
)

# For a promptable permission the user previously DENIED, the app IS already in the Privacy list, so
# "enable Universal Contacts there" is followable now (unlike the notDetermined case, which must prompt).
_CONTACTS_DENIED_REMEDIATION = (
    "Open System Settings → Privacy & Security → Contacts and enable Universal Contacts, then re-check access."
)
# notDetermined = never asked → the surface offers the request action (which pops the prompt).
_CONTACTS_REQUESTABLE_REMEDIATION = (
    "Grant Contacts access — Universal Contacts will show the macOS permission prompt."
)
_CALENDAR_DENIED_REMEDIATION = (
    "Open System Settings → Privacy & Security → Calendars and enable Universal Contacts, then "
    "re-check access."
)
_CALENDAR_REQUESTABLE_REMEDIATION = (
    "Grant Calendar access — Universal Contacts will show the macOS permission prompt."
)


def probes_attribution() -> str:
    """The identity macOS attributes this process's permission grants to.

    The daemon is always a separate child whose executable is the Python interpreter, so its own
    ``NSBundle.mainBundle()`` resolves to Python REGARDLESS of who spawned it (review finding 5) —
    self-inspection can never say "Universal Contacts". Instead the SPAWNING HOST asserts the responsible
    bundle: the Tauri shell sets ``UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE=<bundle id>`` on the child it supervises.
    Absent that assertion this is honestly "python-cli" (a bare dev CLI) — stated, never
    pretended (RZI-007). Note: TCC's responsible-process resolution is the authoritative
    mechanism; this field is the honest LABEL surfaced to the owner, and the real-mac signed-app
    verification of the mechanism itself is re-homed to mega-platform-shell-secure-distribution.
    """
    asserted = os.environ.get("UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE", "").strip()
    return asserted if asserted else "python-cli"


def _probe_sqlite_read(path: Path) -> tuple[bool, str | None]:
    """Bounded real read: open read-only + one schema row. (granted, reason)."""
    library = Path.home() / "Library"
    if not path.exists():
        if library.exists():
            # On macOS these paths exist for every user; invisibility is the FDA tell.
            return False, "full_disk_access_denied"
        return False, "source_absent"
    if not os.access(path, os.R_OK):
        return False, "full_disk_access_denied"
    try:
        with connect_readonly(path) as conn:
            conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return False, "full_disk_access_denied"
    return True, None


def _probe_contacts() -> tuple[bool, str | None]:
    """TCC authorization status for Contacts (3 = authorized)."""
    try:
        import Contacts  # pyobjc macOS-only
    except ImportError:
        return False, "source_absent"
    try:
        status = int(Contacts.CNContactStore.authorizationStatusForEntityType_(0))
    except Exception:  # noqa: E002 — a probe reports, never crashes readiness
        logger.warning("contacts_probe_failed")
        return False, "contacts_status_unreadable"
    if status == 3:
        # Consistency with the FDA probes (review finding 9): authorized is confirmed by a
        # bounded REAL read, not the status flag alone. meContactIdentifiers touches the store
        # without fetching any contact content.
        try:
            store = Contacts.CNContactStore.alloc().init()
            store.meContactIdentifiers_(None)
        except Exception:  # noqa: E002 — a failed real read is the degraded verdict, not a crash
            logger.warning("contacts_probe_read_failed")
            return False, "contacts_read_failed"
        return True, None
    if status == 0:
        return False, "contacts_not_determined"
    return False, "contacts_unauthorized"


def _probe_calendar() -> tuple[bool, str | None]:
    """TCC authorization + bounded calendar-list read for Calendar."""
    try:
        import EventKit  # pyobjc macOS-only
    except ImportError:
        return False, "source_absent"
    try:
        status = int(EventKit.EKEventStore.authorizationStatusForEntityType_(0))
    except Exception:  # noqa: E002 — a probe reports, never crashes readiness
        logger.warning("calendar_probe_failed")
        return False, "calendar_status_unreadable"
    if status in (3, 4):
        try:
            store = EventKit.EKEventStore.alloc().init()
            list(store.calendarsForEntityType_(0))
        except Exception:  # noqa: E002 — a failed real read is the degraded verdict
            logger.warning("calendar_probe_read_failed")
            return False, "calendar_read_failed"
        return True, None
    if status == 0:
        return False, "calendar_not_determined"
    return False, "calendar_unauthorized"


def _contacts_remediation(granted: bool, reason: str | None) -> str | None:
    """Remediation for Contacts by state: granted → none; never-asked → offer the prompt; denied →
    deep-link to the Contacts pane (the app is already listed there once it has been requested)."""
    if granted:
        return None
    if reason == "contacts_not_determined":
        return _CONTACTS_REQUESTABLE_REMEDIATION
    return _CONTACTS_DENIED_REMEDIATION


def _calendar_remediation(granted: bool, reason: str | None) -> str | None:
    """Remediation for Calendar by state: granted → none; never-asked → offer the prompt; denied →
    deep-link to the Calendars pane (the app is listed after a prompt attempt)."""
    if granted:
        return None
    if reason == "calendar_not_determined":
        return _CALENDAR_REQUESTABLE_REMEDIATION
    return _CALENDAR_DENIED_REMEDIATION


def _promptable_diagnostic(source: str, granted: bool, attributed: str) -> str | None:
    """Stale/inherited-grant diagnostic for a PACKAGED promptable source reading granted.

    Under a bare dev daemon (`attributed == "python-cli"`) an inherited grant IS the honest best
    effort and `attributed_to` already states it, so no diagnostic. Under the packaged app (an
    attributed bundle is asserted) a promptable `granted` cannot be proven to be the signed bundle's
    own — TCC may be resolving an inherited/stale ancestor grant — so surface it, never rely on it
    silently (RZI-007; macos-permission-attribution).
    """
    if not granted or attributed == "python-cli":
        return None
    return promptable_stale_grant_diagnostic(source, attributed)


def request_permission(source: str) -> PermissionProbe:
    """Status-only re-probe of a single source — the daemon NEVER calls a TCC ``requestAccess``.

    A macOS TCC prompt can only be presented by the FOREGROUND app host; a background process
    (this daemon) that calls ``requestAccess`` is auto-denied, and that denial is STICKY — it
    permanently blocks the foreground host's prompt (RZI-007; recurrence class
    ``background-daemon-tcc-poison``). So the sole requester is the Tauri host's Rust
    ``request_contacts_permission`` / ``request_calendar_permission``; this endpoint only RE-PROBES
    and returns the honest verdict. A not-determined source stays not-determined here (never
    poisoned), so the host prompt can still fire; a denied source is reported honestly with its
    remediation. Returns the fresh single-source verdict.
    """
    return _probe_one(source)


def request_all_promptable() -> list[PermissionProbe]:
    """Re-probe the full access state and return it (same shape as run_permission_probes).

    The daemon NEVER fires a TCC prompt — only the foreground host can (see request_permission).
    This is a pure status re-probe: it exists so a non-host caller (browser/cockpit) that cannot
    present a prompt anyway gets the honest current verdict rather than a false "prompting" claim
    (RZI-007). The foreground host owns the actual request path.
    """
    return run_permission_probes()


def _probe_one(source: str) -> PermissionProbe:
    """Re-probe a single source by name — used to return the fresh verdict after a request."""
    for probe in run_permission_probes():
        if probe.source == source:
            return probe
    raise KeyError(source)


def run_permission_probes() -> list[PermissionProbe]:
    """Probe every permission-gated owner source with a bounded real read."""
    attributed = probes_attribution()
    home = Path.home()
    probes: list[PermissionProbe] = []

    for source, label, path, providers in (
        (
            "accounts_db",
            "Mail & internet accounts",
            home / "Library/Accounts/Accounts4.sqlite",
            ("apple_mail",),
        ),
        ("messages_db", "Messages (iMessage)", home / "Library/Messages/chat.db", ("imessage",)),
    ):
        granted, reason = _probe_sqlite_read(path)
        probes.append(
            PermissionProbe(
                source=source,
                label=label,
                granted=granted,
                has_request_api=False,  # Full Disk Access has no request API — manual add only.
                requestable_now=False,  # never promptable; manual add via Settings deep-link.
                attributed_to=attributed,
                reason=reason,
                remediation=None if granted else FDA_MANUAL_ADD_REMEDIATION,
                deep_link=None if granted else FDA_SETTINGS_DEEP_LINK,
                providers=providers,
            )
        )

    granted, reason = _probe_contacts()
    probes.append(
        PermissionProbe(
            source="contacts",
            label="Contacts",
            granted=granted,
            has_request_api=True,  # STATIC: Contacts has a TCC request API.
            # A prompt can fire ONLY from not-determined; denied → Settings deep-link (RZI-025).
            requestable_now=(reason == "contacts_not_determined"),
            attributed_to=attributed,
            # A promptable status read by the background daemon is NOT signed-bundle-authoritative
            # (TCC resolves an authorized ancestor): the foreground host owns the authority.
            attribution_authoritative=False,
            diagnostic=_promptable_diagnostic("contacts", granted, attributed),
            reason=reason,
            remediation=_contacts_remediation(granted, reason),
            deep_link=(
                None
                if granted or reason == "contacts_not_determined"
                else _CONTACTS_SETTINGS_DEEP_LINK
            ),
            providers=("apple_contacts",),
        )
    )
    granted, reason = _probe_calendar()
    probes.append(
        PermissionProbe(
            source="calendar",
            label="Calendar",
            granted=granted,
            has_request_api=True,  # STATIC: Calendar has a TCC request API.
            requestable_now=(reason == "calendar_not_determined"),
            attributed_to=attributed,
            # Non-authoritative like Contacts: the host owns the signed-bundle verdict.
            attribution_authoritative=False,
            diagnostic=_promptable_diagnostic("calendar", granted, attributed),
            reason=reason,
            remediation=_calendar_remediation(granted, reason),
            deep_link=(
                None
                if granted or reason == "calendar_not_determined"
                else _CALENDAR_SETTINGS_DEEP_LINK
            ),
            providers=("apple_calendar",),
        )
    )
    logger.info(
        "permission_probes_run",
        extra={
            "attributed_to": attributed,
            "granted": [p.source for p in probes if p.granted],
            "denied": [p.source for p in probes if not p.granted],
        },
    )
    return probes
