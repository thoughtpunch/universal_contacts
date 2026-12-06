"""Data-quality issue vocabulary reported through the ``HealthSink`` protocol.

Trimmed from Roselyn's steward ledger: only the issue types the identity engine
raises are kept. The persistent ledger itself (``StewardDB``) was not vendored —
inject any object satisfying ``HealthSink`` (see
``universal_contacts.testing.mocks.RecordingHealthSink`` for an in-memory one).
"""

from __future__ import annotations

from enum import StrEnum


class IssueType(StrEnum):
    #: A self-signal conflicted with an already-stamped owner; surfaced for review.
    owner_stamp_blocked = "owner_stamp_blocked"
    #: A merge candidate sat in the review queue past its staleness horizon.
    merge_candidate_stuck = "merge_candidate_stuck"


class IssueSeverity(StrEnum):
    info = "info"
    warning = "warning"
    error = "error"
    critical = "critical"
