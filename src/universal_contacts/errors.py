"""universal_contacts domain errors."""

from universal_contacts.schemas.errors import UniversalContactsError


class PeopleError(UniversalContactsError):
    """Base error for the people engine."""


class PersonNotFoundError(PeopleError):
    """Raised when a canonical_id does not exist in the database."""


class InvalidSplitError(PeopleError):
    """Raised when split_person is called with invalid arguments."""


class CandidateNotFoundError(PeopleError):
    """Raised when a merge candidate ID does not exist in the database."""


class InvalidCandidateStateError(PeopleError):
    """Raised when accept_merge or reject_merge is called on a non-pending candidate."""


class AmbiguousReferenceError(PeopleError):
    """Raised when a name or alias matches several live people; ``details["candidates"]``."""


class IdentifierConflictError(PeopleError):
    """Raised when an identifier is already held by a different live person."""


class MergeConfirmationError(PeopleError):
    """Raised when a confirmed merge no longer matches its preview (the records changed)."""


class MergeError(PeopleError):
    """Raised when a merge_persons operation is invalid (e.g. A==B or A is already merged-away)."""


class OwnerCannotBeForgottenError(PeopleError):
    """Raised when a forget targets the owner identity — the owner is unforgettable (RZI-022)."""


class NotForgottenError(PeopleError):
    """Raised when undo targets a person who is not currently forgotten (RZI-022)."""


class IdentityProjectionVersionError(PeopleError):
    """Raised when stored projection state carries an UNKNOWN (future) projection version.

    A row stamped by newer code than this build means the store and the binary disagree about
    resolver semantics — replaying it could silently serve outcomes this resolver would never
    produce. Fail closed with the repair command (identity-projection-replay-contract).
    """


class MergeEventNotFoundError(PeopleError):
    """Raised when no ``merge_log`` event has the given event ID."""


class UndoConflictError(MergeError):
    """Raised when a merge cannot be undone exactly as recorded.

    ``details["conflicts"]`` lists every blocking condition with its ``code``;
    ``details["blocking_event_id"]`` names the later merge to undo first, when there is one.
    """
