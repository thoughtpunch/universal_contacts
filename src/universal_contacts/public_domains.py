"""Public mailbox providers: mail domains that say nothing about who shares them.

Two people at a free or disposable provider do not share an employer or a small context, so
the matcher gives such a domain no weight and never blocks on it. The registry is DATA, not
logic: ``data/public_mail_domains.txt`` is the maintained ``free-email-domains`` list (MIT),
joined with the small list name inference already used (``FREE_EMAIL_PROVIDERS``).

No registry is complete. ``matching.FrequencyTables.is_public_domain`` therefore also treats
a domain as public when, in the owner's own store, more unrelated surnames hold a mailbox
there than one organisation's small context plausibly has.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from universal_contacts.schemas.name_utils import FREE_EMAIL_PROVIDERS

_REGISTRY_PATH = Path(__file__).parent / "data" / "public_mail_domains.txt"


@lru_cache(maxsize=1)
def public_mail_domains() -> frozenset[str]:
    """Every bundled public mailbox domain, lower case. Read once per process."""
    listed = (line.strip().lower() for line in _REGISTRY_PATH.read_text().splitlines())
    return FREE_EMAIL_PROVIDERS | {line for line in listed if line and not line.startswith("#")}
