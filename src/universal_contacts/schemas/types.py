"""Shared type aliases for the shared schemas domain models."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

Confidence = Annotated[float, Field(ge=0.0, le=1.0)]
