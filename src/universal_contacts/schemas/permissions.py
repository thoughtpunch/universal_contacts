"""Typed OS-permission probe results (macos-permission-attribution).

A `PermissionProbe` reports whether Universal Contacts can ACTUALLY read a permission-gated source —
derived from a bounded real read, never an inferred status flag (RZI-018 fail-closed: the gate
is the read itself, so a false ✓ is impossible). `attributed_to` names the identity macOS will
attribute grants to (the signed bundle id under the packaged app; the honest "python-cli"
under a bare dev daemon — RZI-007 states this rather than pretending).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "FDA_MANUAL_ADD_REMEDIATION",
    "FDA_SETTINGS_DEEP_LINK",
    "PermissionProbe",
    "promptable_stale_grant_diagnostic",
]

#: macOS System Settings deep-link to the Full Disk Access pane (FDA cannot be prompted).
FDA_SETTINGS_DEEP_LINK = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFilesAccess"
)

#: Remediation for a NON-promptable (Full Disk Access) source. macOS never auto-lists an app in the
#: FDA pane and exposes no request API, so the user must add Universal Contacts by hand — "enable Universal Contacts" is
#: impossible copy for a list it is not yet in. Names the real "+" gesture (RZI-007 followable).
FDA_MANUAL_ADD_REMEDIATION = (
    "Open System Settings → Privacy & Security → Full Disk Access, click the + button, and add "
    "the app that launched the command — then re-check access."
)


def promptable_stale_grant_diagnostic(source: str, attributed_bundle: str) -> str:
    """Diagnostic for a promptable source that reads *granted* in the packaged daemon.

    A packaged daemon reads a promptable TCC status via `authorizationStatusForEntityType`, but
    TCC's responsible-process resolution can return "authorized" from an authorized ANCESTOR
    (a homebrew interpreter, the launching Terminal, or a stale retired bundle id) — the grant is
    NOT provably the signed bundle's own. This verdict is therefore non-authoritative for
    attribution; the signed foreground host's own-bundle status is the authority. If the reading is
    a stale/foreign grant, `tccutil reset` clears it so the signed app re-prompts (macos-permission-
    attribution; RZI-007 — surfaced, never silently relied upon).
    """
    entity = "Contacts" if source == "contacts" else "Calendar"
    return (
        f"{entity} reads granted, but a background daemon cannot prove the grant belongs to the "
        f"signed bundle ({attributed_bundle}) — TCC may be resolving an inherited or stale grant. "
        f"The signed app's own status is authoritative. If the prompt never appears under Universal Contacts, "
        f"clear a stale grant with `tccutil reset {entity} {attributed_bundle}` and relaunch."
    )


class PermissionProbe(BaseModel):
    """One probed permission-gated source: the real read outcome + the exact fix."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    source: str = Field(
        description="Probed source key (accounts_db | contacts | calendar | messages_db)."
    )
    label: str = Field(description="Owner-facing label for the source.")
    granted: bool = Field(description="The bounded real read succeeded.")
    has_request_api: bool = Field(
        default=False,
        description=(
            "STATIC fact (RZI-025): the OS exposes a request API that pops a native TCC prompt AND "
            "registers the app in its Privacy list (Contacts/Calendar/Reminders → True). Full Disk "
            "Access has no request API (manual-add only) → False. Independent of current state."
        ),
    )
    requestable_now: bool = Field(
        default=False,
        description=(
            "STATE-DEPENDENT fact (RZI-025): a prompt can be presented RIGHT NOW — True only when "
            "`has_request_api` AND the permission is not-determined (`*_not_determined`). A denied/"
            "restricted (`*_unauthorized`) or already-granted state is False: macOS presents a "
            "prompt only from not-determined, so offering 'Grant access' from denied is a no-op. "
            "Drives the first-run button: request action vs Settings deep-link vs manual-add copy."
        ),
    )
    attributed_to: str = Field(
        description="Identity macOS attributes this process's grants to (bundle id or python-cli)."
    )
    attribution_authoritative: bool = Field(
        default=True,
        description=(
            "Whether this verdict authoritatively reflects the SIGNED bundle's own grant "
            "(macos-permission-attribution). True for a self-proving read (a bounded FDA file read "
            "either works or does not). False for a promptable TCC status read by the background "
            "daemon: TCC's responsible-process resolution can return 'authorized' from an "
            "authorized ANCESTOR (interpreter/Terminal/stale bundle), so the daemon cannot prove "
            "the grant is the signed bundle's own — the foreground host's own-bundle status is the "
            "authority. No surface may treat a non-authoritative promptable granted as truth."
        ),
    )
    diagnostic: str | None = Field(
        default=None,
        description=(
            "Typed non-fatal diagnostic surfaced honestly (RZI-007) — e.g. a packaged promptable "
            "source reading granted from a possibly inherited/stale grant, carrying the exact "
            "`tccutil reset` remediation. Distinct from `remediation` (which is the fix for a NOT "
            "granted source)."
        ),
    )
    reason: str | None = Field(default=None, description="Typed denial reason when not granted.")
    remediation: str | None = Field(
        default=None, description="Exact owner action when not granted (names Universal Contacts)."
    )
    deep_link: str | None = Field(
        default=None, description="OS settings deep-link for the fix, when one exists."
    )
    providers: tuple[str, ...] = Field(
        default=(),
        description=(
            "Sync-provider names this probe gates (e.g. ('imessage',) for messages_db) — lets a "
            "failure surface pick the probe matching the provider that failed, without the UI "
            "guessing (first-run-sync-resilience D4)."
        ),
    )
