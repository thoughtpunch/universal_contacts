"""Contacts Me card proactive reader.

Reads the owner's Me card from CNContactStore at bootstrap time — before
apple_contacts provider sync. Extracts all emails, phones, and contactRelations.

Requires pyobjc-framework-Contacts (universal-contacts[macos]). Returns empty MeCardData
silently if Contacts is not authorized or pyobjc is unavailable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("universal_contacts.bootstrap.contacts_me_proactive")

# Canonical label → inferred_relation mapping (spec Decision 4)
_LABEL_TO_RELATION: dict[str, str] = {
    "spouse": "spouse_or_partner",
    "_$!<spouse>!$_": "spouse_or_partner",
    "partner": "spouse_or_partner",
    "companion": "spouse_or_partner",
    "significant other": "spouse_or_partner",
    "wife": "spouse_or_partner",
    "husband": "spouse_or_partner",
    "girlfriend": "spouse_or_partner",
    "boyfriend": "spouse_or_partner",
    "child": "child",
    "_$!<child>!$_": "child",
    "son": "child",
    "_$!<son>!$_": "child",
    "daughter": "child",
    "_$!<daughter>!$_": "child",
    "stepchild": "child",
    "stepson": "child",
    "stepdaughter": "child",
    "mother": "parent",
    "father": "parent",
    "parent": "parent",
    "_$!<parent>!$_": "parent",
    "sibling": "sibling",
    "_$!<sibling>!$_": "sibling",
    "brother": "sibling",
    "_$!<brother>!$_": "sibling",
    "sister": "sibling",
    "_$!<sister>!$_": "sibling",
    "stepbrother": "sibling",
    "stepsister": "sibling",
}


@dataclass
class ContactRelation:
    """A single contactRelation entry from the Me card."""

    label: str
    name: str
    inferred_relation: str  # from _LABEL_TO_RELATION or "unknown"


@dataclass
class MeCardData:
    """Data extracted from the owner's Contacts Me card."""

    name: str | None = None
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    contact_relations: list[ContactRelation] = field(default_factory=list)


class ContactsMeProactiveReader:
    """Reads the owner's Me card from CNContactStore at bootstrap time."""

    def read(self) -> MeCardData:
        """Return Me card data. Returns empty MeCardData on any failure (never raises)."""
        try:
            import Contacts  # pyobjc macOS-only; stubs present on macOS
        except ImportError:
            logger.debug("contacts_me_proactive_skipped", extra={"reason": "pyobjc_not_installed"})
            return MeCardData()

        try:
            _AUTH_AUTHORIZED = 3
            status = Contacts.CNContactStore.authorizationStatusForEntityType_(0)
            if status != _AUTH_AUTHORIZED:
                logger.info(
                    "contacts_me_proactive_skipped",
                    extra={
                        "reason": "not_authorized",
                        "status": int(status),
                        "user_action": (
                            "Grant Contacts access in System Settings → Privacy → Contacts"
                        ),
                    },
                )
                return MeCardData()

            store = Contacts.CNContactStore.alloc().init()
            # pyobjc: pass None for the NSError** out-param; returns list of contact IDs
            me_ids = store.meContactIdentifiers_(None)
            me_id = me_ids[0] if me_ids else None
            if not me_id:
                logger.info("contacts_me_card_not_set")
                return MeCardData()

            return self._fetch_me_card(store, me_id, Contacts)

        except Exception:
            logger.warning("contacts_me_proactive_read_failed", exc_info=True)
            return MeCardData()

    def _fetch_me_card(self, store: Any, me_id: Any, Contacts: Any) -> MeCardData:
        keys = [
            Contacts.CNContactGivenNameKey,
            Contacts.CNContactFamilyNameKey,
            Contacts.CNContactEmailAddressesKey,
            Contacts.CNContactPhoneNumbersKey,
            Contacts.CNContactRelationsKey,
        ]
        predicate = Contacts.CNContact.predicateForContactsWithIdentifiers_([me_id])
        # pyobjc returns a (contacts, error) TUPLE for the `error:` out-param — unpack it. Treating
        # the whole tuple as the contacts list silently yielded an empty Me card (the classic
        # silent-degradation bug: `contacts[0]` was the array, not a contact).
        contacts, _err = store.unifiedContactsMatchingPredicate_keysToFetch_error_(
            predicate,
            keys,
            None,
        )
        if not contacts:
            return MeCardData()
        me = contacts[0]

        given = str(_get_attr(me, "givenName") or "").strip()
        family = str(_get_attr(me, "familyName") or "").strip()
        name = f"{given} {family}".strip() or None

        emails = [
            str(_get_attr(lv, "value") or "")
            for lv in (_get_attr(me, "emailAddresses") or [])
            if _get_attr(lv, "value")
        ]
        phones = [
            str(_get_attr(_get_attr(lv, "value"), "stringValue") or "")
            for lv in (_get_attr(me, "phoneNumbers") or [])
            if _get_attr(lv, "value")
        ]

        relations: list[ContactRelation] = []
        for lv in _get_attr(me, "contactRelations") or []:
            raw_label = str(_get_attr(lv, "label") or "").strip()
            relation_obj = _get_attr(lv, "value")
            relation_name = (
                str(_get_attr(relation_obj, "name") or "").strip() if relation_obj else ""
            )
            if not relation_name:
                continue
            inferred = _LABEL_TO_RELATION.get(raw_label.lower(), "unknown")
            relations.append(
                ContactRelation(
                    label=raw_label,
                    name=relation_name,
                    inferred_relation=inferred,
                )
            )

        return MeCardData(
            name=name,
            emails=[e for e in emails if e],
            phones=[p for p in phones if p],
            contact_relations=relations,
        )


def _get_attr(obj: Any, name: str) -> Any:
    try:
        return getattr(obj, name)()
    except (AttributeError, TypeError):
        try:
            return getattr(obj, name)
        except AttributeError:
            return None


# Backwards-compatible dataclass for bootstrap/run.py
@dataclass
class FamilyContactData:
    name: str
    contact_relation: str
    apple_contact_id: str | None = None
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)


def read_me_card_relations() -> list[FamilyContactData]:
    """Backwards-compatible wrapper — converts MeCardData to FamilyContactData list."""
    data = ContactsMeProactiveReader().read()
    results: list[FamilyContactData] = []
    for rel in data.contact_relations:
        if rel.inferred_relation not in ("spouse_or_partner", "child", "parent", "sibling"):
            continue
        results.append(
            FamilyContactData(
                name=rel.name,
                contact_relation=rel.inferred_relation,
                apple_contact_id=None,
                emails=[],
                phones=[],
            )
        )
    return results
