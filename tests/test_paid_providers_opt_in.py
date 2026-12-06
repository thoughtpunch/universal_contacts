"""Paid/remote enrichment providers are opt-in: nothing in the package wires them by default.

They exist as importable classes, but a caller must construct one explicitly and inject a
``SecretStore`` holding its credential. These tests pin that structural guarantee.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import universal_contacts
from universal_contacts.providers import REGISTRY
from universal_contacts.schemas.secrets import EnvSecretStore, default_secret_store

PAID_PROVIDER_NAMES = {
    "CallerNameProvider",
    "ReversePhoneLookupProvider",
    "SerpEnrichmentProvider",
    "TruecallerProvider",
    "TwilioLookupProvider",
}
PAID_PROVIDER_MODULES = {"caller_name", "reverse_lookup", "serp", "truecaller", "twilio_lookup"}

SRC_ROOT = Path(universal_contacts.__file__).parent
PHONE_ENRICHMENT_DIR = SRC_ROOT / "providers" / "phone_enrichment"


@pytest.mark.unit
def test_no_module_outside_the_provider_package_references_a_paid_provider() -> None:
    offenders: list[str] = []
    for py in SRC_ROOT.rglob("*.py"):
        if PHONE_ENRICHMENT_DIR in py.parents:
            continue
        for node in ast.walk(ast.parse(py.read_text())):
            names: set[str] = set()
            if isinstance(node, ast.ImportFrom):
                names = {alias.name for alias in node.names}
                names.add((node.module or "").rsplit(".", 1)[-1])
            elif isinstance(node, ast.Name):
                names = {node.id}
            if names & (PAID_PROVIDER_NAMES | PAID_PROVIDER_MODULES):
                offenders.append(f"{py.relative_to(SRC_ROOT)}:{node.lineno}")
    assert offenders == [], f"paid providers must stay opt-in; wired by default in: {offenders}"


@pytest.mark.unit
def test_sync_registry_contains_no_paid_provider() -> None:
    assert {cls.__name__ for cls in REGISTRY.values()}.isdisjoint(PAID_PROVIDER_NAMES)


@pytest.mark.unit
def test_default_secret_store_is_env_only_and_empty_by_default(monkeypatch) -> None:
    monkeypatch.delenv("UNIVERSAL_CONTACTS_SECRET_TELNYX_API_KEY", raising=False)
    store = default_secret_store()
    assert isinstance(store, EnvSecretStore)
    assert store.get("TELNYX_API_KEY") is None
