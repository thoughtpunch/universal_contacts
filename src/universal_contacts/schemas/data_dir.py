"""Data directory — the single path resolver for on-disk state.

No module hardcodes a path. All paths flow through :class:`DataDir`.

Resolution order for the root:

1. an explicit ``root`` argument,
2. the ``UNIVERSAL_CONTACTS_HOME`` environment variable,
3. ``~/.universal_contacts``.

The directory is created owner-only (0700): the people database holds personal data.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("universal_contacts.data_dir")

#: Environment variable that overrides the data root.
DATA_DIR_ENV = "UNIVERSAL_CONTACTS_HOME"
#: Neutral default data root (expanded at runtime).
DEFAULT_DATA_DIR = "~/.universal_contacts"

# Known cloud sync folder prefixes (relative to $HOME)
_CLOUD_SYNC_PREFIXES = [
    "Library/Mobile Documents/",  # iCloud Drive
    "Dropbox/",
    "OneDrive/",
    "Google Drive/",
]

_SUBDIRS = ("db", "logs")


class DataDir:
    """Resolves all on-disk paths from a single root.

    Usage:
        data_dir = DataDir.default()
        data_dir.ensure()  # create subdirs on first run
        db_path = data_dir.for_engine("people")
    """

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).expanduser().resolve()

    @classmethod
    def default(cls) -> DataDir:
        """Return the DataDir for ``$UNIVERSAL_CONTACTS_HOME`` or ``~/.universal_contacts``."""
        root = os.environ.get(DATA_DIR_ENV, "").strip() or DEFAULT_DATA_DIR
        instance = cls(root)
        if instance.is_in_cloud_sync_folder():
            logger.warning(
                "data dir is inside a cloud sync folder — SQLite WAL files may be "
                "corrupted by cloud sync; set %s to a local path",
                DATA_DIR_ENV,
                extra={"data_dir": str(instance.root)},
            )
        return instance

    @property
    def root(self) -> Path:
        return self._root

    def for_engine(self, name: str) -> str:
        """SQLite store path for a named store: ``{root}/db/{name}.db``."""
        return str(self._root / "db" / f"{name}.db")

    def log_file(self) -> str:
        """Structured log file: ``{root}/logs/universal_contacts.jsonl``."""
        return str(self._root / "logs" / "universal_contacts.jsonl")

    def ensure(self) -> None:
        """Create the root and its subdirectories owner-only (0700)."""
        for path in (self._root, *(self._root / sub for sub in _SUBDIRS)):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.chmod(0o700)

    def is_in_cloud_sync_folder(self) -> bool:
        """Return True if the root is inside a known cloud sync folder.

        Live SQLite WAL databases inside cloud sync folders are a silent
        corruption risk — cloud sync agents do not understand SQLite WAL.
        """
        home = Path.home()
        resolved = str(self._root)
        return any(resolved.startswith(str(home / prefix)) for prefix in _CLOUD_SYNC_PREFIXES)

    def __str__(self) -> str:
        return str(self._root)

    def __repr__(self) -> str:
        return f"DataDir({self._root!r})"
