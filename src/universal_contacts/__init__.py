"""universal_contacts: identity resolution into canonical people, with review and provenance."""

import pkgutil

from universal_contacts.schemas.runtime_typing import beartype_this_package

# Runtime type enforcement (beartype import hooks) for the engine modules. The vendored
# ``schemas`` and the ``testing`` helpers are excluded, exactly as they were when they
# lived in separate packages before the extraction.
_UNCHECKED_SUBPACKAGES = frozenset({"schemas", "testing"})
for _module in pkgutil.iter_modules(__path__):
    if _module.name not in _UNCHECKED_SUBPACKAGES:
        beartype_this_package(f"{__name__}.{_module.name}")

from universal_contacts._version import __version__  # noqa: E402
from universal_contacts.engine import PeopleEngine  # noqa: E402
from universal_contacts.normalization import normalize  # noqa: E402

__all__ = [
    "PeopleEngine",
    "__version__",
    "normalize",
]
