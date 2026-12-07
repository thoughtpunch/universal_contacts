"""Read and write contact interchange formats through the identity engine's types."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ValidationError

from universal_contacts.errors import PeopleError
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    PersonSummary,
    RawIdentifier,
)
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.protocols import IdentitySink, PersonResolver

ContactFormat = Literal["json", "csv", "vcard"]
_FIELDS = ("name", "emails", "phones")


class ContactRecord(BaseModel):
    """Portable subset of a canonical contact."""

    name: str = ""
    emails: list[str] = []
    phones: list[str] = []


def _vobject():
    try:
        import vobject
    except ImportError as exc:
        raise PeopleError(
            "vCard support requires the vobject package.",
            details={
                "step": "vcard",
                "user_action": "Install the vcard extra with uv sync --extra vcard.",
            },
        ) from exc
    return vobject


_FILE_ACTION = (
    "Check the file: JSON is an array of objects with name, emails and phones; CSV has a "
    "header row with name and email(s) or phone(s) columns."
)


def _rejected(message: str, action: str, row: int | None = None) -> PeopleError:
    """An import refusal that says which row and what to change. Never carries the value."""
    return PeopleError(message, details={"step": "import", "row": row, "user_action": action})


def _read_records(content: str, format: ContactFormat) -> list[ContactRecord]:
    if format == "json":
        data = json.loads(content)
        if not isinstance(data, list):
            raise _rejected("Expected a JSON array of contact objects.", _FILE_ACTION)
        return [ContactRecord.model_validate(record) for record in data]
    if format == "csv":
        rows = csv.DictReader(io.StringIO(content), strict=True)
        if rows.fieldnames is None or not (
            {"email", "emails", "phone", "phones"} & set(rows.fieldnames)
        ):
            raise _rejected("CSV needs an email, emails, phone, or phones column.", _FILE_ACTION)
        return [
            ContactRecord(
                name=row.get("name") or "",
                emails=(row.get("emails") or row.get("email") or "").split(";"),
                phones=(row.get("phones") or row.get("phone") or "").split(";"),
            )
            for row in rows
        ]
    vobject = _vobject()
    try:
        return [
            ContactRecord(
                name=card.fn.value if "fn" in card.contents else "",
                emails=[line.value for line in card.contents.get("email", [])],
                phones=[line.value for line in card.contents.get("tel", [])],
            )
            for card in vobject.readComponents(content)
            if card.name == "VCARD"
        ]
    except (vobject.base.ParseError, vobject.base.NativeError) as exc:
        raise _rejected(
            "Could not parse the vCard data.", "Export the contacts again as vCard 3.0 or 4.0."
        ) from exc


def _parse(content: str, format: ContactFormat) -> list[ContactRecord]:
    try:
        return _read_records(content, format)
    except (ValueError, csv.Error, ValidationError) as exc:
        raise _rejected("Could not parse the contact data.", _FILE_ACTION) from exc


def preview_import(
    resolver: PersonResolver,
    content: str,
    format: ContactFormat,
    *,
    now: datetime,
    default_phone_region: str,
) -> dict[str, object]:
    """Validate a file exactly as an import would and report what it would do. Writes nothing.

    A record counts as matching when one of its emails or phones already belongs to someone.
    That includes a forgotten person: ``resolve()`` answers None for them, but their record
    stays on the tombstone on import, so it is never counted as a contact to create.
    """
    signals = _signals(
        _parse(content, format), source="dry_run", now=now,
        default_phone_region=default_phone_region,
    )
    matching = sum(
        any(
            resolver.resolve(identifier) is not None
            or resolver.is_forgotten_identifier(identifier)
            for identifier in signal.identifiers
        )
        for signal in signals
    )
    return {
        "dry_run": True,
        "records": len(signals),
        "would_match_existing": matching,
        "would_create": len(signals) - matching,
    }


def import_contacts(
    sink: IdentitySink,
    content: str,
    format: ContactFormat,
    *,
    source: str,
    now: datetime,
    default_phone_region: str,
) -> dict[str, object]:
    """Validate the file before writing, then ingest one signal per contact."""
    return ingest_records(
        sink,
        _parse(content, format),
        source=source,
        now=now,
        default_phone_region=default_phone_region,
    )


def ingest_records(
    sink: IdentitySink,
    records: list[ContactRecord],
    *,
    source: str,
    now: datetime,
    default_phone_region: str,
) -> dict[str, object]:
    """Validate every record before writing anything, then ingest one signal per contact.

    The single gate for contacts entering the store (file import and single adds alike): an
    invalid email, an unparseable phone, or a record with neither rejects the whole batch.
    """
    signals = _signals(records, source=source, now=now, default_phone_region=default_phone_region)
    resolved = sink.assert_identities(signals) if signals else []
    return {"records_imported": len(resolved), "canonical_ids": [str(cid) for cid in resolved]}


def _signals(
    records: list[ContactRecord], *, source: str, now: datetime, default_phone_region: str
) -> list[IdentitySignal]:
    source = source.strip()
    if not source:
        raise _rejected("Import source must be nonempty.", "Name where these contacts came from.")
    signals = []
    for index, record in enumerate(records, start=1):
        values: list[tuple[IdentifierType, str]] = []
        for raw in record.emails:
            email = raw.strip()
            if not email:
                continue
            local, separator, domain = email.partition("@")
            if (
                not (local and separator and domain)
                or "@" in domain
                or any(c.isspace() for c in email)
            ):
                raise _rejected(
                    f"Contact {index} has an invalid email.",
                    f"Fix the address in record {index}: it should look like name@domain.",
                    index,
                )
            values.append((IdentifierType.email, email))
        for raw in record.phones:
            if not raw.strip():
                continue
            phone = normalize_phone_e164(
                raw.removeprefix("tel:"), default_region=default_phone_region
            )
            if phone is None:
                raise _rejected(
                    f"Contact {index} has an unparseable phone number.",
                    f"Write the number in record {index} in international format (+ and the "
                    "country code), or set the phone region for local numbers (now "
                    f"{default_phone_region}; on the command line, --phone-region).",
                    index,
                )
            values.append((IdentifierType.phone_e164, phone))
        if not values:
            raise _rejected(
                f"Contact {index} needs at least one email or phone.",
                f"Add an email or phone to record {index}, or remove it.",
                index,
            )
        signals.append(
            IdentitySignal(
                identifiers=[
                    RawIdentifier(
                        identifier_type=kind,
                        value=value,
                        source=source,
                        observed_at=now,
                    )
                    for kind, value in dict.fromkeys(values)
                ],
                display_name=(
                    IdentityName(value=record.name, source=source, confidence=1.0)
                    if record.name.strip()
                    else None
                ),
                source=source,
                observed_at=now,
                co_occurrence_context="Contact record",
            )
        )
    return signals


def _portable_record(person: PersonSummary) -> ContactRecord:
    emails = [
        identifier.value
        for identifier in person.identifiers
        if identifier.identifier_type.value
        in {"email", "calendar_email", "slack_email", "zoom_email"}
    ]
    phones = [
        identifier.value
        for identifier in person.identifiers
        if identifier.identifier_type == IdentifierType.phone_e164
    ]
    return ContactRecord(
        name=person.preferred_name,
        emails=list(dict.fromkeys(emails)),
        phones=list(dict.fromkeys(phones)),
    )


def export_contacts(people: Iterable[PersonSummary], format: ContactFormat) -> str:
    records = [_portable_record(person) for person in people]
    if format == "json":
        return json.dumps([record.model_dump() for record in records], ensure_ascii=False, indent=2)
    stream = io.StringIO(newline="")
    if format == "csv":
        writer = csv.writer(stream)
        writer.writerow(_FIELDS)
        for record in records:
            writer.writerow((record.name, ";".join(record.emails), ";".join(record.phones)))
        return stream.getvalue()
    vobject = _vobject()
    for record in records:
        card = vobject.vCard()
        card.add("fn").value = record.name
        card.add("n").value = vobject.vcard.Name(family=record.name)
        for email in record.emails:
            card.add("email").value = email
        for phone in record.phones:
            card.add("tel").value = phone
        stream.write(card.serialize())
    return stream.getvalue()
