"""Runtime type-enforcement helpers for package boundaries."""

from __future__ import annotations

from functools import cache


@cache
def beartype_this_package(package_name: str) -> None:
    """Install beartype import hooks for one package.

    The call is cached so repeated imports of package ``__init__`` files do not
    re-install hooks.
    """
    from beartype.claw import beartype_package

    beartype_package(package_name)
