"""Direct tests for the contact interchange codecs (JSON, CSV, and vCard via the vobject seam).

vobject is an optional extra. The vCard paths are exercised against a minimal stand-in module
injected at the import boundary, so these tests run whether or not the extra is installed (the
real codec round-trip lives in ``test_contact_frontends.py`` behind ``importorskip``).
"""

from __future__ import annotations

import json
import sys
import types
from datetime import UTC, datetime

import pytest

from universal_contacts.errors import PeopleError
from universal_contacts.file_contacts import (
    ContactRecord,
    export_contacts,
    import_contacts,
    ingest_records,
)
from universal_contacts.schemas.identity import IdentifierType, PersonSummary, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID

NOW = datetime(2026, 1, 1, tzinfo=UTC)

pytestmark = pytest.mark.unit


class _RecordingSink:
    def __init__(self) -> None:
        self.signals: list[object] = []

    def assert_identities(self, signals: list[object]) -> list[CanonicalID]:
        self.signals.extend(signals)
        return [CanonicalID.new() for _ in signals]


def _import(content: str, fmt: str, sink: _RecordingSink | None = None) -> dict[str, object]:
    return import_contacts(
        sink or _RecordingSink(),  # type: ignore[arg-type]
        content,
        fmt,  # type: ignore[arg-type]
        source="sample",
        now=NOW,
        default_phone_region="US",
    )


def _ingest(records: list[ContactRecord], source: str = "sample") -> dict[str, object]:
    return ingest_records(
        _RecordingSink(),  # type: ignore[arg-type]
        records,
        source=source,
        now=NOW,
        default_phone_region="US",
    )


# ── JSON / CSV ────────────────────────────────────────────────────────────────


def test_json_import_requires_an_array() -> None:
    with pytest.raises(PeopleError, match="JSON array"):
        _import(json.dumps({"name": "Quill"}), "json")


def test_json_array_imports_one_signal_per_record() -> None:
    sink = _RecordingSink()
    content = json.dumps([{"name": "Quill Orvane", "emails": ["quill@example.com"]}])
    assert _import(content, "json", sink)["records_imported"] == 1
    assert sink.signals[0].display_name.value == "Quill Orvane"  # type: ignore[attr-defined]


def test_json_record_of_wrong_shape_is_a_typed_parse_error() -> None:
    with pytest.raises(PeopleError, match="Could not parse"):
        _import(json.dumps([{"emails": "not-a-list"}]), "json")


def test_malformed_json_is_a_typed_parse_error() -> None:
    with pytest.raises(PeopleError, match="Could not parse"):
        _import("{not json", "json")


def test_csv_without_identifier_column_is_rejected() -> None:
    with pytest.raises(PeopleError, match="email, emails, phone, or phones"):
        _import("name,notes\nQuill Orvane,hi\n", "csv")


def test_empty_csv_is_rejected() -> None:
    with pytest.raises(PeopleError, match="email, emails, phone, or phones"):
        _import("", "csv")


def test_csv_plural_columns_split_on_semicolons() -> None:
    sink = _RecordingSink()
    result = _import(
        "name,emails,phones\nQuill Orvane,quill@example.com;q@example.org,+15555550123;\n",
        "csv",
        sink,
    )
    assert result["records_imported"] == 1
    (signal,) = sink.signals
    values = [(i.identifier_type, i.value) for i in signal.identifiers]  # type: ignore[attr-defined]
    assert values == [
        (IdentifierType.email, "quill@example.com"),
        (IdentifierType.email, "q@example.org"),
        (IdentifierType.phone_e164, "+15555550123"),
    ]


# ── ingest gate ───────────────────────────────────────────────────────────────


def test_blank_source_is_rejected() -> None:
    with pytest.raises(PeopleError, match="source must be nonempty"):
        _ingest([ContactRecord(emails=["quill@example.com"])], source="   ")


@pytest.mark.parametrize(
    "email", ["no-at-sign", "@example.com", "quill@", "a@b@example.com", "quill orvane@example.com"]
)
def test_invalid_email_rejects_the_batch(email: str) -> None:
    with pytest.raises(PeopleError, match="Contact 1 has an invalid email"):
        _ingest([ContactRecord(emails=[email])])


def test_unparseable_phone_rejects_the_batch() -> None:
    with pytest.raises(PeopleError, match="Contact 2 has an unparseable phone"):
        _ingest([ContactRecord(phones=["+15555550123"]), ContactRecord(phones=["not a phone"])])


def test_record_with_only_blank_values_is_rejected() -> None:
    with pytest.raises(PeopleError, match="needs at least one email or phone"):
        _ingest([ContactRecord(name="Quill", emails=["  "], phones=[""])])


def test_tel_prefix_and_duplicate_values_collapse_and_blank_name_has_no_display() -> None:
    sink = _RecordingSink()
    ingest_records(
        sink,  # type: ignore[arg-type]
        [ContactRecord(name="  ", phones=["tel:+15555550123", "+1 555 555 0123"])],
        source="sample",
        now=NOW,
        default_phone_region="US",
    )
    (signal,) = sink.signals
    assert [i.value for i in signal.identifiers] == ["+15555550123"]  # type: ignore[attr-defined]
    assert signal.display_name is None  # type: ignore[attr-defined]


def test_no_records_imports_nothing() -> None:
    assert _ingest([]) == {"records_imported": 0, "canonical_ids": []}


# ── export ────────────────────────────────────────────────────────────────────


def _person() -> PersonSummary:
    def ident(kind: IdentifierType, value: str) -> RawIdentifier:
        return RawIdentifier(identifier_type=kind, value=value, source="t", observed_at=NOW)

    return PersonSummary(
        canonical_id=CanonicalID.new(),
        preferred_name="Quill Orvane",
        identifiers=[
            ident(IdentifierType.email, "quill@example.com"),
            ident(IdentifierType.calendar_email, "quill@example.com"),
            ident(IdentifierType.phone_e164, "+15555550123"),
            ident(IdentifierType.github_handle, "qorvane"),
        ],
    )


def test_export_json_dedupes_and_keeps_only_portable_fields() -> None:
    data = json.loads(export_contacts([_person()], "json"))
    assert data == [
        {"name": "Quill Orvane", "emails": ["quill@example.com"], "phones": ["+15555550123"]}
    ]


def test_export_csv_round_trips_through_import() -> None:
    text = export_contacts([_person()], "csv")
    assert text.splitlines() == [
        "name,emails,phones",
        "Quill Orvane,quill@example.com,+15555550123",
    ]
    sink = _RecordingSink()
    assert _import(text, "csv", sink)["records_imported"] == 1


# ── vCard via the vobject seam ────────────────────────────────────────────────


def _fake_vobject() -> types.ModuleType:
    class ParseError(Exception):
        pass

    class NativeError(Exception):
        pass

    class _Line:
        def __init__(self, value: str = "") -> None:
            self.value = value

    class _Card:
        def __init__(self, name: str = "VCARD", contents: dict | None = None) -> None:
            self.name = name
            self.contents: dict[str, list[_Line]] = contents or {}

        @property
        def fn(self) -> _Line:
            return self.contents["fn"][0]

        def add(self, key: str) -> _Line:
            line = _Line()
            self.contents.setdefault(key, []).append(line)
            return line

        def serialize(self) -> str:
            out = ["BEGIN:VCARD"]
            for key, lines in self.contents.items():
                out += [f"{key.upper()}:{line.value}" for line in lines]
            return "\n".join([*out, "END:VCARD", ""])

    def read_components(content: str):
        if "BROKEN" in content:
            raise ParseError("bad")
        if "NATIVE" in content:
            raise NativeError("bad")
        yield _Card(
            contents={
                "fn": [_Line("Quill Orvane")],
                "email": [_Line("quill@example.com")],
                "tel": [_Line("+15555550123")],
            }
        )
        yield _Card(contents={"email": [_Line("nameless@example.com")]})
        yield _Card(name="VEVENT")

    module = types.ModuleType("vobject")
    module.base = types.SimpleNamespace(ParseError=ParseError, NativeError=NativeError)  # type: ignore[attr-defined]
    module.vcard = types.SimpleNamespace(Name=lambda family: f"Name({family})")  # type: ignore[attr-defined]
    module.readComponents = read_components  # type: ignore[attr-defined]
    module.vCard = _Card  # type: ignore[attr-defined]
    return module


def test_vcard_import_reads_cards_and_skips_other_components(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "vobject", _fake_vobject())
    sink = _RecordingSink()
    assert _import("ignored", "vcard", sink)["records_imported"] == 2
    named, nameless = sink.signals
    assert named.display_name.value == "Quill Orvane"  # type: ignore[attr-defined]
    assert nameless.display_name is None  # type: ignore[attr-defined]


@pytest.mark.parametrize("content", ["BROKEN", "NATIVE"])
def test_vcard_parse_failures_are_typed(monkeypatch: pytest.MonkeyPatch, content: str) -> None:
    monkeypatch.setitem(sys.modules, "vobject", _fake_vobject())
    with pytest.raises(PeopleError, match="Could not parse the vCard"):
        _import(content, "vcard")


def test_vcard_export_writes_one_card_per_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "vobject", _fake_vobject())
    text = export_contacts([_person()], "vcard")
    assert "FN:Quill Orvane" in text
    assert "N:Name(Quill Orvane)" in text
    assert "EMAIL:quill@example.com" in text
    assert "TEL:+15555550123" in text


def test_missing_vobject_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "vobject", None)  # makes `import vobject` fail
    with pytest.raises(PeopleError) as excinfo:
        export_contacts([_person()], "vcard")
    assert "vcard extra" in excinfo.value.details["user_action"]
