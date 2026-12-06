"""Unit tests for universal_contacts.name_utils.

Name inference no longer depends on a global names corpus (`names-dataset`) or a
synchronous per-item LLM call. `infer_name_from_email` never fabricates a name from
the email local-part; `best_preferred_name` falls back to the honest email address.
Richer names come from display-name/signature evidence + the product-wired batch
candidate pass (`lightweight-name-inference-batches`).
"""

from __future__ import annotations

import pytest

from universal_contacts.name_utils import (
    FREE_EMAIL_PROVIDERS,
    best_preferred_name,
    clean_display_name,
    infer_name_from_email,
    is_free_provider,
)

# ── is_free_provider ──────────────────────────────────────────────────────────


@pytest.mark.unit
def test_free_provider_gmail() -> None:
    assert is_free_provider("alice@gmail.com") is True


@pytest.mark.unit
def test_free_provider_protonmail() -> None:
    assert is_free_provider("user@protonmail.com") is True


@pytest.mark.unit
def test_free_provider_custom_domain() -> None:
    assert is_free_provider("alice@acme.com") is False


@pytest.mark.unit
def test_free_provider_icloud() -> None:
    assert is_free_provider("jordan@icloud.com") is True


@pytest.mark.unit
def test_free_provider_googlemail() -> None:
    assert is_free_provider("ondrea@googlemail.com") is True


@pytest.mark.unit
def test_free_provider_no_at_sign() -> None:
    assert is_free_provider("notanemail") is False


@pytest.mark.unit
def test_free_provider_constants_non_empty() -> None:
    assert len(FREE_EMAIL_PROVIDERS) >= 23


# ── clean_display_name (dependency-free primitive, preserved) ─────────────────


@pytest.mark.unit
def test_clean_display_name_none_input() -> None:
    assert clean_display_name(None, "alice@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_empty_string() -> None:
    assert clean_display_name("", "alice@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_equals_email() -> None:
    assert clean_display_name("alice@acme.com", "alice@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_equals_email_case_insensitive() -> None:
    assert clean_display_name("Alice@Acme.com", "alice@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_contains_at() -> None:
    assert clean_display_name("alice@acme.com is the best", "alice@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_ical_artifact() -> None:
    corrupted = "Career Framework & Levels', display name: alice@example.com"
    assert clean_display_name(corrupted, "alice@example.com") is None


@pytest.mark.unit
def test_clean_display_name_display_name_colon_artifact() -> None:
    assert clean_display_name("Bob Smith, display name: bob@example.com", "bob@example.com") is None


@pytest.mark.unit
def test_clean_display_name_ical_trailing_apostrophe() -> None:
    assert clean_display_name("Company Offsite in Palm Springs'", "someone@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_too_short() -> None:
    assert clean_display_name("Al", "al@acme.com") is None


@pytest.mark.unit
def test_clean_display_name_valid_name() -> None:
    assert clean_display_name("Alice Chen", "alice@acme.com") == "Alice Chen"


@pytest.mark.unit
def test_clean_display_name_strips_whitespace() -> None:
    assert clean_display_name("  Bob Smith  ", "bob@acme.com") == "Bob Smith"


@pytest.mark.unit
def test_clean_display_name_unicode_name() -> None:
    assert clean_display_name("Ángela García", "angela@empresa.es") == "Ángela García"


# ── infer_name_from_email (never fabricates a name; no corpus) ────────────────


@pytest.mark.unit
def test_infer_name_custom_domain_no_corpus_membership() -> None:
    """A plausible local-part on a custom domain no longer becomes a name."""
    assert infer_name_from_email("zorvan@companyname.example") is None


@pytest.mark.unit
def test_infer_name_firstname_lastname_not_fabricated() -> None:
    """firstname.lastname does not synthesize a full name from a corpus."""
    assert infer_name_from_email("alice.smith@companyname.example") is None


@pytest.mark.unit
def test_infer_name_basic_first_name_not_fabricated() -> None:
    assert infer_name_from_email("alice@example.com") is None


@pytest.mark.unit
def test_infer_name_gmail_suppressed() -> None:
    assert infer_name_from_email("john@gmail.com") is None


@pytest.mark.unit
def test_infer_name_googlemail_suppressed() -> None:
    assert infer_name_from_email("ondrea@googlemail.com") is None


@pytest.mark.unit
def test_infer_name_role_address_suppressed() -> None:
    assert infer_name_from_email("info@acme.example") is None


@pytest.mark.unit
def test_infer_name_support_role_address() -> None:
    assert infer_name_from_email("support@acme.example") is None


@pytest.mark.unit
def test_infer_name_everyone_role_address() -> None:
    assert infer_name_from_email("everyone@acme.example") is None


@pytest.mark.unit
def test_infer_name_role_first_token_suppresses_last_name_too() -> None:
    assert infer_name_from_email("info.smith@acme.example") is None


@pytest.mark.unit
def test_infer_name_short_token() -> None:
    assert infer_name_from_email("al@acme.example") is None


@pytest.mark.unit
def test_infer_name_no_at_sign() -> None:
    assert infer_name_from_email("notanemail") is None


@pytest.mark.unit
def test_infer_name_llm_argument_does_not_trigger_sync_call() -> None:
    """The llm arg is retained for API compatibility but must never be called."""

    class _ExplodingLLM:
        def complete(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("infer_name_from_email must not call the LLM synchronously")

    assert infer_name_from_email("jsmith@example.com", llm=_ExplodingLLM()) is None


# ── best_preferred_name (honest email fallback) ───────────────────────────────


@pytest.mark.unit
def test_best_preferred_name_clean_display_name_used() -> None:
    assert best_preferred_name("Alice Chen", "alice@acme.example") == "Alice Chen"


@pytest.mark.unit
def test_best_preferred_name_corrupted_falls_back_to_email() -> None:
    assert best_preferred_name("alice@acme.example", "alice@acme.example") == "alice@acme.example"


@pytest.mark.unit
def test_best_preferred_name_none_display_name_falls_back_to_email() -> None:
    assert best_preferred_name(None, "zorvan@acme.example") == "zorvan@acme.example"


@pytest.mark.unit
def test_best_preferred_name_gmail_falls_back_to_email() -> None:
    assert best_preferred_name(None, "john123@gmail.com") == "john123@gmail.com"


@pytest.mark.unit
def test_best_preferred_name_ical_artifact_falls_back_to_email() -> None:
    corrupted = "Career Framework & Levels', display name: alice@example.com"
    assert best_preferred_name(corrupted, "alice@example.com") == "alice@example.com"


# ── Determinism ───────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_infer_name_deterministic() -> None:
    email = "zorvan@acme.example"
    assert infer_name_from_email(email) == infer_name_from_email(email)


@pytest.mark.unit
def test_best_preferred_name_deterministic() -> None:
    email = "alice@example.com"
    assert best_preferred_name(None, email) == best_preferred_name(None, email)
