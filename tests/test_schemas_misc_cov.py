"""Small vendored ``schemas`` modules: validators, guards and pure helpers."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from universal_contacts.schemas.completeness import CompletenessContract, TableClassification
from universal_contacts.schemas.config import env_flag
from universal_contacts.schemas.data_dir import DATA_DIR_ENV, DataDir
from universal_contacts.schemas.errors import ConfigError, TimestampError
from universal_contacts.schemas.evidence import IdentitySignal, RelationshipEvidence
from universal_contacts.schemas.identifier_ownership import OwnershipInterval
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    RawIdentifier,
    RawParticipant,
    is_opaque_identity_name,
    is_opaque_provider_handle,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.name_inference import (
    NAME_CANDIDATE_BATCH_DEFAULT,
    NAME_CANDIDATE_BATCH_MAX,
    NAME_CANDIDATE_BATCH_MIN,
    clamp_batch_size,
)
from universal_contacts.schemas.name_utils import clean_display_name, infer_name_from_email
from universal_contacts.schemas.phone import validate_phone_region
from universal_contacts.schemas.phonetic import _soundex, phonetic_key
from universal_contacts.schemas.secrets import SECRET_ENV_PREFIX, EnvSecretStore, SecretStore
from universal_contacts.schemas.timestamps import iso_utc

NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


def _ident(value: str = "alice@example.com") -> RawIdentifier:
    return RawIdentifier(
        identifier_type=IdentifierType.email, value=value, source="test", observed_at=NOW
    )


# ── timestamps / config / ids ────────────────────────────────────────────────


@pytest.mark.unit
def test_iso_utc_formats_aware_and_rejects_naive() -> None:
    assert iso_utc(NOW) == "2026-03-04T05:06:07.000000+00:00"
    with pytest.raises(TimestampError):
        iso_utc(datetime(2026, 3, 4))


@pytest.mark.unit
def test_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UC_TEST_FLAG", raising=False)
    assert env_flag("UC_TEST_FLAG") is False
    assert env_flag("UC_TEST_FLAG", default=True) is True
    monkeypatch.setenv("UC_TEST_FLAG", " Yes ")
    assert env_flag("UC_TEST_FLAG") is True
    monkeypatch.setenv("UC_TEST_FLAG", "nope")
    assert env_flag("UC_TEST_FLAG", default=True) is False


@pytest.mark.unit
def test_canonical_id_equality_against_other_types() -> None:
    value = uuid4()
    assert CanonicalID(value=value) == CanonicalID(value=value)
    assert CanonicalID(value=value) != str(value)
    assert CanonicalID(value=value).__eq__(object()) is NotImplemented


# ── data dir / secrets / phone ───────────────────────────────────────────────


@pytest.mark.unit
def test_data_dir_warns_inside_cloud_sync_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path / "Dropbox" / "uc"))
    with caplog.at_level(logging.WARNING, logger="universal_contacts.data_dir"):
        data_dir = DataDir.default()
    assert data_dir.is_in_cloud_sync_folder() is True
    assert any("cloud sync folder" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
def test_data_dir_local_path_is_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path / "local"))
    with caplog.at_level(logging.WARNING, logger="universal_contacts.data_dir"):
        data_dir = DataDir.default()
    assert data_dir.for_engine("people") == str(tmp_path / "local" / "db" / "people.db")
    assert caplog.records == []


@pytest.mark.unit
def test_env_secret_store_reads_prefixed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    store = EnvSecretStore()
    assert isinstance(store, SecretStore)
    monkeypatch.delenv(f"{SECRET_ENV_PREFIX}EXAMPLE_KEY", raising=False)
    assert store.get("example_key") is None
    monkeypatch.setenv(f"{SECRET_ENV_PREFIX}EXAMPLE_KEY", "sk-test")
    assert store.get("example_key") == "sk-test"


@pytest.mark.unit
def test_validate_phone_region() -> None:
    assert validate_phone_region(" cr ") == "CR"
    with pytest.raises(ConfigError) as info:
        validate_phone_region("ZZ")
    assert info.value.details["step"] == "phone_region"
    assert info.value.code == "CONFIG_ERROR"


# ── phonetic ─────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_phonetic_key_primary_empty_and_soundex_fallback() -> None:
    assert phonetic_key("123 !!") == ("", "")
    primary, _ = phonetic_key("Zorvex")
    assert primary
    # Double-Metaphone yields no primary for a leading non-Latin letter + vowels/H →
    # deterministic Soundex of the (first) token instead.
    assert phonetic_key("ωagh") == ("Ω200", "")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("Robert", "R163"),  # stops after four characters
        ("Ashcraft", "A261"),  # H is transparent: S and C share a code across it
        ("Lee", "L000"),  # padded
        ("Pfister", "P236"),  # repeated code collapses
    ],
)
def test_soundex(token: str, expected: str) -> None:
    assert _soundex(token) == expected


# ── identity / evidence validators ───────────────────────────────────────────


@pytest.mark.unit
def test_opaque_name_detectors() -> None:
    assert is_opaque_provider_handle(None) is False
    assert is_opaque_provider_handle("   ") is False
    assert is_opaque_provider_handle("U08ABCDEF12") is True
    assert is_opaque_identity_name(None) is True
    assert is_opaque_identity_name("   ") is False
    assert is_opaque_identity_name("Avelith Brenvik") is False
    assert is_opaque_identity_name("U08ABCDEF12") is True
    assert is_opaque_identity_name("alice@example.com") is True
    assert is_opaque_identity_name("+15550100123") is True
    assert is_opaque_identity_name("Zorvex") is False


@pytest.mark.unit
def test_identity_name_rejects_blank() -> None:
    assert IdentityName(value=" Zorvex ", source="test", confidence=0.9).value == "Zorvex"
    with pytest.raises(ValidationError, match="must not be blank"):
        IdentityName(value="  ", source="test", confidence=0.9)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("identifier_type", "value", "message"),
    [
        (IdentifierType.phone_e164, "555-0100", "E.164"),
        (IdentifierType.service_shortcode, "abc", "short numeric"),
        (IdentifierType.whatsapp_user_jid, "15550100123", "provider suffix"),
    ],
)
def test_raw_identifier_shape_validation(
    identifier_type: IdentifierType, value: str, message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        RawIdentifier(identifier_type=identifier_type, value=value, source="t", observed_at=NOW)


@pytest.mark.unit
def test_raw_participant_and_identity_signal_require_identifiers() -> None:
    assert RawParticipant(identifiers=[_ident()]).identifiers
    with pytest.raises(ValidationError, match="at least one identifier"):
        RawParticipant(identifiers=[])
    with pytest.raises(ValidationError, match="at least one identifier"):
        IdentitySignal(identifiers=[], co_occurrence_context="ctx", source="t", observed_at=NOW)
    with pytest.raises(ValidationError, match="must not be blank"):
        IdentitySignal(
            identifiers=[_ident()], co_occurrence_context="  ", source="t", observed_at=NOW
        )


@pytest.mark.unit
def test_relationship_evidence_requires_signal() -> None:
    with pytest.raises(ValidationError, match="signal must not be empty"):
        RelationshipEvidence(
            source="t",
            from_canonical_id=CanonicalID.new(),
            to_canonical_id=CanonicalID.new(),
            evidence_type="co_attendance",
            signal={},
            observed_at=NOW,
        )


@pytest.mark.unit
def test_ownership_interval_contains_is_half_open() -> None:
    interval = OwnershipInterval(
        canonical_id="p1",
        valid_from="2026-01-01T00:00:00+00:00",
        valid_until="2026-02-01T00:00:00+00:00",
    )
    assert interval.contains("2025-12-31T23:59:59+00:00") is False
    assert interval.contains("2026-01-01T00:00:00+00:00") is True
    assert interval.contains("2026-02-01T00:00:00+00:00") is False


# ── name helpers ─────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_clamp_batch_size() -> None:
    assert clamp_batch_size(None) == NAME_CANDIDATE_BATCH_DEFAULT
    assert clamp_batch_size(1) == NAME_CANDIDATE_BATCH_MIN
    assert clamp_batch_size(10**6) == NAME_CANDIDATE_BATCH_MAX


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw",
    ["+EAA=", "Display Name: Zorvex", "displayname: Avelith"],
)
def test_clean_display_name_rejects_encoding_artifacts(raw: str) -> None:
    assert clean_display_name(raw, "alice@example.com") is None


@pytest.mark.unit
def test_infer_name_from_email_never_fabricates_from_punctuation_local_part() -> None:
    assert infer_name_from_email("...@corp.example") is None


# ── completeness declarations ────────────────────────────────────────────────


@pytest.mark.unit
def test_table_classification_validation() -> None:
    ok = TableClassification(store="people", table="t", required=("id",), sparse={"n": "why"})
    assert ok.required == ("id",)
    with pytest.raises(ValidationError, match="BOTH required and sparse"):
        TableClassification(store="people", table="t", required=("id",), sparse={"id": "x"})
    with pytest.raises(ValidationError, match="duplicate column"):
        TableClassification(store="people", table="t", required=("id", "id"))
    with pytest.raises(ValidationError, match="written reason"):
        TableClassification(store="people", table="t", sparse={"n": "  "})


@pytest.mark.unit
def test_completeness_contract_nonzero_threshold_needs_reason() -> None:
    base = {
        "store": "people",
        "table": "persons",
        "column": "display_name",
        "predicate_sql": "display_name <> ''",
        "producer": "people.ingest",
        "remediation": "universal-contacts reindex",
    }
    assert CompletenessContract(**base, threshold=0.1, threshold_reason="sparse source").threshold
    with pytest.raises(ValidationError, match="written reason"):
        CompletenessContract(**base, threshold=0.1)
