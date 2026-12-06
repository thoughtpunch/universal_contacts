"""Provider health and manifest models."""

from __future__ import annotations

from datetime import datetime
from enum import Enum, StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ProviderType(StrEnum):
    contacts = "contacts"
    mail = "mail"
    calendar = "calendar"
    chat = "chat"
    documents = "documents"
    browsing = "browsing"
    reminders = "reminders"
    voice_memos = "voice_memos"
    location = "location"
    meetings = "meetings"
    tasks = "tasks"
    code = "code"
    unknown = "unknown"


class ProviderAccessTier(int, Enum):
    """Privacy Cascade: the minimum access tier required to read from a source.

    Universal Contacts always tries the lowest available tier first and escalates only when
    blocked. This is a trade-off scale, not a simple better/worse ranking:

    Lower tiers (0-2): more private, free, offline-capable — but potentially fragile.
        Data never leaves the device. Apple can close FDA access or encrypt a local DB
        in any OS update without notice. Unsanctioned access to private app databases.

    Higher tiers (3-6): more stable, officially sanctioned, often richer data — but
        data leaves the device. Network required. Credentials exposed. Rate limits apply.
        OAuth app registrations create operational overhead.

    The cascade prefers privacy: when lower and higher tiers deliver equivalent signal,
    choose the lower tier and handle brittleness through graceful degradation.

    Tier properties:
        offline_capable          — True for tiers 0-2
        requires_network         — True for tiers 3+
        requires_credentials     — True for tiers 3+
        requires_oauth_registration — True for tiers 4+
        self_serveable           — True for tiers 0-4
        admin_gated              — True for tiers 5-6
    """

    MACOS_FREE_RIDE = 0
    # EventKit / CNContactStore reads a source already synced to macOS Internet Accounts.
    # Zero credentials, zero network at sync time, zero additional setup.
    # Example: Google Calendar or Exchange calendar already in macOS Calendar.app.

    LOCAL_FILE = 1
    # Reads a local SQLite / plist / binary database owned by a macOS app.
    # Requires Full Disk Access (FDA) grant in System Settings → Privacy & Security.
    # No network, no credentials beyond the FDA grant.
    # Examples: iMessage chat.db, Apple Mail Envelope Index, Things3 SQLite.

    ONE_TIME_EXPORT = 2
    # User downloads their own data from the platform (GDPR export, Takeout, CSV).
    # No OAuth, no API keys, no ongoing network. Universal Contacts reads the file.
    # Not a live sync — must be re-exported manually for updates.
    # Examples: LinkedIn connections CSV, Google Takeout mbox, Apple Health export.

    SIMPLE_AUTH = 3
    # API key, personal access token, or IMAP App Password.
    # Online at sync time, but no OAuth app registration needed for Universal Contacts.
    # User generates a token in platform settings and pastes it into Universal Contacts.
    # Examples: Linear API key, Jira API token, Gmail IMAP + App Password, GitHub PAT.

    OAUTH_USER = 4
    # OAuth 2.0 PKCE flow, user-delegated scopes.
    # Online, requires Universal Contacts to have a registered client ID with the platform.
    # User approves scopes in a browser; no IT admin involvement for standard scopes.
    # Examples: Gmail API, Google Calendar API, Slack user token, Zoom OAuth.

    OAUTH_ADMIN = 5
    # OAuth scopes that require an IT admin to approve the app for the org/tenant.
    # User cannot self-serve — IT must consent before any user can authorize.
    # Examples: Azure AD User.Read.All (Exchange GAL), Google Workspace full directory.

    ADMIN_ROLE = 6
    # User must hold an admin or compliance role in the platform itself.
    # Not available to regular employees regardless of OAuth setup.
    # Examples: Workday RaaS, Teams Compliance Export, Google Admin SDK Reports.

    # --- derived properties ---

    @property
    def offline_capable(self) -> bool:
        """True if this tier does not require a sustained network connection."""
        return self <= ProviderAccessTier.ONE_TIME_EXPORT

    @property
    def requires_network(self) -> bool:
        """True if this tier requires internet access at sync time."""
        return self >= ProviderAccessTier.SIMPLE_AUTH

    @property
    def requires_credentials(self) -> bool:
        """True if this tier needs a password, token, or OAuth grant."""
        return self >= ProviderAccessTier.SIMPLE_AUTH

    @property
    def requires_oauth_registration(self) -> bool:
        """True if Universal Contacts must have a registered OAuth client ID for this platform."""
        return self >= ProviderAccessTier.OAUTH_USER

    @property
    def self_serveable(self) -> bool:
        """True if the user can configure this tier without IT admin involvement."""
        return self <= ProviderAccessTier.OAUTH_USER

    @property
    def admin_gated(self) -> bool:
        """True if IT admin or platform admin role is required."""
        return self >= ProviderAccessTier.OAUTH_ADMIN


class ProviderStatus(StrEnum):
    ready = "ready"
    degraded = "degraded"
    unavailable = "unavailable"
    unauthorized = "unauthorized"
    rate_limited = "rate_limited"
    not_configured = "not_configured"
    # NEUTRAL owner-authored state (owner-provider-controls): the owner turned this provider off.
    # NOT a failure — never alarmed (RZI-018 exempt), never a readiness block, never error-styled.
    disabled_by_owner = "disabled_by_owner"


class ProviderAuthGapReason(StrEnum):
    """Why a provider's auth is incomplete (RZI-018 completeness-or-halt).

    A typed reason so every surface (steward alarm, readiness, cockpit) renders the gap
    uniformly. NEVER carries a secret VALUE — only symbolic credential/scope NAMES.
    """

    missing_credential = "missing_credential"
    expired_token = "expired_token"
    missing_scopes = "missing_scopes"
    # A credential is present AND the granted scope set is KNOWN (recorded at connect), but a scope
    # this provider REQUIRES is proven absent from it — verified before sync from persisted fact,
    # never at a sync-time 403/refresh-reject. Distinct from ``missing_scopes`` (the runtime
    # "credentials present, provider rejected them" case): this is the persisted-grant comparison
    # that holds ingest with the exact reconnect remediation. (provider-connect-truthfulness.)
    insufficient_scopes = "insufficient_scopes"
    permission_denied = "permission_denied"
    # A cross-tenant/default-policy provider (Microsoft 365 after MC1163922) requires an
    # ADMIN to approve the app's delegated scopes — user consent alone is refused. Distinct from
    # a wrong/missing credential and from network failure: the fix is admin approval, not reconnect.
    # The consent callback maps the Microsoft AADSTS admin-consent error family to this reason.
    admin_consent_required = "admin_consent_required"


class ProviderAuthIncomplete(BaseModel):
    """Structured, PII-free description of an incomplete/broken provider auth gap.

    The completeness-or-halt contract (RZI-018): a broken/incomplete auth is a loud, blocking,
    remediation-bearing signal — never a silent flag. This model carries ONLY symbolic names
    (credential key names, OAuth scope names) and the exact remediation command, never a secret
    value or any PII.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    reason: ProviderAuthGapReason = Field(description="Typed kind of the auth gap.")
    missing_credentials: list[str] = Field(
        default_factory=list,
        description="Symbolic credential/key NAMES that are absent (never the secret value).",
    )
    missing_scopes: list[str] = Field(
        default_factory=list,
        description="OAuth scope NAMES that are required but not granted.",
    )
    remediation_command: str | None = Field(
        default=None,
        description="The exact copy-pasteable command that fixes the gap.",
    )
    detail: str | None = Field(
        default=None,
        description="Human-readable explanation of the gap (no secret values, no PII).",
    )


class ProviderHealth(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider_name: str = Field(description="Unique name of the provider.")
    status: ProviderStatus = Field(description="Current health status of the provider.")
    access_tier: ProviderAccessTier = Field(
        description="Privacy Cascade tier at which this provider is currently operating."
    )
    detail: str | None = Field(default=None, description="Technical reason for non-ready status.")
    auth_incomplete: ProviderAuthIncomplete | None = Field(
        default=None,
        description=(
            "Set when a non-ready status is caused by broken/incomplete auth (RZI-018). "
            "Carries the typed gap + exact remediation; ``None`` when auth is complete."
        ),
    )
    user_action: str | None = Field(
        default=None,
        description=(
            "Human-readable fix instruction"
            " (e.g. 'System Settings -> Privacy -> Full Disk Access -> enable Universal Contacts')."
        ),
    )
    error_code: str | None = Field(
        default=None,
        description=(
            "The typed UniversalContactsError code behind a non-ready status (e.g. 'INGEST_BATCH_HEALTH') when "
            "the failure came from a typed domain error; None otherwise."
        ),
    )
    error_details: dict[str, object] | None = Field(
        default=None,
        description=(
            "The ORIGINAL typed error details behind a non-ready status, preserved end-to-end — "
            "never re-stringified (first-run-sync-resilience D3). Aggregates only, no PII."
        ),
    )
    last_sync_at: datetime | None = Field(
        default=None, description="When the provider last successfully synced."
    )
    records_available: int | None = Field(
        default=None, description="Number of records available from this provider."
    )
    fix_commands: list[str] = Field(
        default_factory=list,
        description="Copy-pasteable commands that help remediate a non-ready provider.",
    )


class ProviderManifest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str = Field(description="Unique provider name.")
    provider_type: ProviderType = Field(
        description="The type of data source this provider reads from."
    )
    access_tier: ProviderAccessTier = Field(
        description=(
            "Privacy Cascade tier this provider requires. "
            "One provider class = one fixed tier. "
            "The backplane picks the lowest-tier provider that can initialize successfully."
        ),
    )
    reads: str = Field(description="Human-readable description of what data this provider reads.")
    emits: list[str] = Field(
        default_factory=list,
        description="Names of canonical signal/model types this provider emits.",
    )
    requires: list[str] = Field(
        default_factory=list,
        description=(
            "Human-readable permission or credential requirements for this tier "
            "(e.g. 'Full Disk Access', 'Gmail App Password', 'Linear API key')."
        ),
    )
    required_credentials: list[str] = Field(
        default_factory=list,
        description=(
            "Symbolic credential/secret key NAMES this provider must have to authenticate "
            "(e.g. 'SLACK_TOKEN'). Names only — never a secret value. Preflight checks each "
            "for presence and fires the completeness alarm on any gap (RZI-018). An empty list "
            "is an explicit declaration of 'no credential required' (Tier 0/1 local providers)."
        ),
    )
    required_scopes: list[str] = Field(
        default_factory=list,
        description=(
            "OAuth scope NAMES this provider must be granted (e.g. 'search:read'). "
            "Preflight fires the completeness alarm when a declared scope is not granted. "
            "An empty list explicitly declares 'no scope required'."
        ),
    )
    remediation_command: str | None = Field(
        default=None,
        description=(
            "The exact copy-pasteable command the owner runs to repair an auth gap for this "
            "provider (e.g. 'set UNIVERSAL_CONTACTS_SECRET_SLACK_TOKEN'). Must name a real command."
        ),
    )
    self_identity_source: str = Field(
        description=(
            "Exact API or field that deterministically identifies the owner on this source. "
            "Required — the owner is always known from the authorization context. "
            "Examples: 'EKParticipant.isCurrentUser', "
            "'gmail.users.getProfile(userId=\"me\").emailAddress', "
            "'messages.sender == \"self\"', "
            "'CNContactStore().meContactIdentifier'."
        ),
    )
