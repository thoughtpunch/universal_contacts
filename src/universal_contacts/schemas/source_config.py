"""Universal owner source-configuration model (RZI-017 configured-source single ingress).

One canonical home for "which sources may Universal Contacts read?" across every provider — *access ≠
ownership*. A provider's access (an OS permission, EventKit visibility/writability, a valid token,
a readable local DB) grants only the right to *discover* sources; ingest is separate and gated by
``require_source_configured``.

The owner-facing disposition is a **three-tier relevance dial** (RZI-017 refinement): a source is
``relevant`` (deep-processed — feeds identity/relationship/obligation/briefing/day-pass),
``passive`` (the default — passively watched, may surface a *notable* item, but never deep-processed
and never building durable relationship/obligation/briefing state), or ``hard-ignore`` (an explicit
owner privacy opt-out — never read, never discovered-into, absent from every surface). A single
deterministic ``effective_processing`` predicate maps the tier to ``deep``/``watch``/``never`` — the
one contract every read-model and the ingest gate consult. The orthogonal ``priority``
(muted|normal|important) weights ``relevant`` sources downstream; a per-provider
``inclusion_policy`` (allowlist|denylist) governs only whether an undecided chat source is
surfaced in the review queue.
"""

from __future__ import annotations

from enum import StrEnum




class SourceKind(StrEnum):
    """The selectable unit grain, pinned per provider (one ``source_id`` is one of these)."""

    calendar = "calendar"  # apple_calendar / google_calendar — a stable EventKit/Google calendar id
    mailbox = "mailbox"  # apple_mail / gmail — an account (or account/folder)
    thread = "thread"  # imessage — a conversation (1:1 handle or group), NOT the local DB
    chat = "chat"  # whatsapp — a 1:1 chat, group, or broadcast channel
    channel = "channel"  # slack — a workspace/channel pair
