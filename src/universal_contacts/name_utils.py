"""Name cleaning, validation, and email-prefix inference for universal-contacts.

The deterministic implementation lives in ``universal_contacts.schemas.name_utils``. This module
re-exports the public API and preserves the ``infer_name_from_email(email, llm=None)``
signature for existing callers.

Name quality is NOT restored here by a synchronous per-item LLM call or a global
names corpus. Both were removed: the corpus dragged a heavy names/country dataset
into the signed runtime, and the synchronous LLM path put perception in a canonical
projection helper. Richer names arrive from source display names, signatures, owner
corrections, and the product-wired batch name-candidate pass
(``lightweight-name-inference-batches``) — which emits candidate evidence that
deterministic projection promotes.

Public API
----------
FREE_EMAIL_PROVIDERS    frozenset[str] — mass/free email provider domains
is_free_provider        email -> bool
clean_display_name      (raw, email) -> str | None
infer_name_from_email   (email, llm=None) -> str | None   (llm is ignored)
best_preferred_name     (display_name, email) -> str
"""

from __future__ import annotations

from typing import Any

from universal_contacts.schemas.name_utils import (  # noqa: F401  # pylint: disable=unused-import
    _ROLE_ADDRESSES,
    FREE_EMAIL_PROVIDERS,
    clean_display_name,
    is_free_provider,
)
from universal_contacts.schemas.name_utils import (  # pylint: disable=useless-import-alias,unused-import
    best_preferred_name as best_preferred_name,
)
from universal_contacts.schemas.name_utils import (
    infer_name_from_email as _schema_infer_name_from_email,
)


def infer_name_from_email(email: str, llm: Any = None) -> str | None:
    """Deterministic email-local-part gate; the ``llm`` argument is ignored.

    Delegates to the dependency-free ``universal_contacts.schemas`` implementation, which never
    fabricates a name from the local-part or a names corpus. The ``llm`` parameter
    is retained only for backward API compatibility — no synchronous LLM call is
    made. LLM-assisted names come from the batch candidate pass, not from here.
    """
    return _schema_infer_name_from_email(email)
