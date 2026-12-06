"""BaseEngine abstract base class for all Universal Contacts engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseEngine(ABC):
    """Abstract base class for all Universal Contacts engine packages.

    Each engine package (universal-contacts, calendar adapters, etc.) extends this class.
    All engines must implement engine_name, initialize(), and health().
    """

    @property
    @abstractmethod
    def engine_name(self) -> str:
        """Human-readable name of this engine (e.g. 'people', 'calendar')."""
        ...

    @abstractmethod
    def initialize(self) -> None:
        """Initialize the engine: run migrations, warm caches, etc."""
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """Return engine health status.

        Must include at minimum:
            {"engine": engine_name, "status": "ready"|"degraded"|"unavailable",
             "detail": str | None}
        """
        ...
