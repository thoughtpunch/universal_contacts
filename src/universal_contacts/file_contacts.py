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
from universal_contacts.schemas.protocols import IdentitySink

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


def _read_records(content: str, format: ContactFormat) -> list[ContactRecord]:
    if format == "json":
        data = json.loads(content)
        if not isinstance(data, list):
            raise PeopleError("Expected a JSON array of contact objects.")
        return [ContactRecord.model_validate(record) for record in data]
    if format == "csv":
        rows = csv.DictReader(io.StringIO(content), strict=True)
        if rows.fieldnames is None or not (
            {"email", "emails", "phone", "phones"} & set(rows.fieldnames)
        ):
            raise PeopleError("CSV needs an email, emails, phone, or phones column.")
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
        raise PeopleError("Could not parse the vCard data.") from exc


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
    try:
        records = _read_records(content, format)
    except (ValueError, csv.Error, ValidationError) as exc:
        raise PeopleError("Could not parse the contact data.") from exc
    return ingest_records(
        sink, records, source=source, now=now, default_phone_region=default_phone_region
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
    source = source.strip()
    if not source:
        raise PeopleError("Import source must be nonempty.")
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
                raise PeopleError(f"Contact {index} has an invalid email.")
            values.append((IdentifierType.email, email))
        for raw in record.phones:
            if not raw.strip():
                continue
            phone = normalize_phone_e164(
                raw.removeprefix("tel:"), default_region=default_phone_region
            )
            if phone is None:
                raise PeopleError(f"Contact {index} has an unparseable phone number.")
            values.append((IdentifierType.phone_e164, phone))
        if not values:
            raise PeopleError(f"Contact {index} needs at least one email or phone.")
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
    resolved = sink.assert_identities(signals) if signals else []
    return {"records_imported": len(resolved), "canonical_ids": [str(cid) for cid in resolved]}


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
