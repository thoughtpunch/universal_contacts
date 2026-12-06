"""Apple Contacts provider for universal-contacts.

Reads CNContactStore via pyobjc and emits IdentitySignals to the injected
IdentitySink. This is an identity-primary source: a contact record IS a
cluster of co-occurring identifiers (email, phone, apple_contact_id).

Also emits RelationshipEvidence for contactRelations entries (spouse, parent,
child, sibling, friend) when evidence_sink and owner_id are provided.

The macOS API call is isolated in _fetch_raw_contacts() so unit tests can
mock the boundary without touching any domain logic.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from universal_contacts.schemas.directory import (
    DirectoryCard,
    DirectoryIdentifier,
    DirectoryRelation,
)
from universal_contacts.schemas.errors import ProviderAuthError, ProviderUnavailableError
from universal_contacts.schemas.evidence import EvidenceType, IdentitySignal, RelationshipEvidence
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.protocols import (
    DirectoryCardSink,
    EvidenceSink,
    IdentitySink,
    PhoneEnrichmentSink,
    SourceRecordRetractor,
)
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderHealth, ProviderStatus

logger = logging.getLogger("universal_contacts.provider.apple_contacts")

_SOURCE = "apple_contacts"

# CNAuthorizationStatus values (from Contacts framework)
_AUTH_NOT_DETERMINED = 0
_AUTH_RESTRICTED = 1
_AUTH_DENIED = 2
_AUTH_AUTHORIZED = 3

# CNEntityType.contacts = 0
_ENTITY_TYPE_CONTACTS = 0


# NOTE: There is deliberately no background Contacts request function here. A macOS TCC prompt can
# only be presented by the FOREGROUND app host; a background request from the daemon (this provider
# runs inside the daemon) is auto-denied and STICKY, blocking the host's prompt (RZI-007;
# recurrence class background-daemon-tcc-poison). The sole requester is the Tauri host's Rust
# `request_contacts_permission`. This provider reads authorization STATUS only and gates its read.


# Apple Contacts label → RelationshipSubtype value
# Keys are lowercased for case-insensitive matching
_APPLE_LABEL_TO_SUBTYPE: dict[str, str] = {
    # spouse / partner
    "spouse": "spouse",
    "_$!<spouse>!$_": "spouse",
    "partner": "spouse",
    "companion": "spouse",
    "significant other": "spouse",
    # parent
    "parent": "parent",
    "_$!<parent>!$_": "parent",
    "father": "parent",
    "mother": "parent",
    # child
    "child": "child",
    "_$!<child>!$_": "child",
    "son": "child",
    "_$!<son>!$_": "child",
    "daughter": "child",
    "_$!<daughter>!$_": "child",
    "stepchild": "child",
    # sibling
    "sibling": "sibling",
    "_$!<sibling>!$_": "sibling",
    "brother": "sibling",
    "_$!<brother>!$_": "sibling",
    "sister": "sibling",
    "_$!<sister>!$_": "sibling",
    "stepbrother": "sibling",
    "stepsister": "sibling",
    # friend
    "friend": "friend",
    "_$!<friend>!$_": "friend",
}


def _map_apple_label_to_subtype(label: str) -> str:
    """Map an Apple Contacts contactRelation label to a RelationshipSubtype string.

    All unrecognised labels map to 'known_contact'.
    """
    return _APPLE_LABEL_TO_SUBTYPE.get(label.strip().lower(), "known_contact")


class AppleContactsProvider:
    """Reads Apple Contacts via CNContactStore and emits IdentitySignals.

    Accepts IdentitySink via injection — does not import universal_contacts directly.
    Optionally emits RelationshipEvidence for contactRelations entries when
    evidence_sink and owner_id are both provided.
    Designed to be tested with a mock _fetch_raw_contacts boundary.
    """

    def __init__(
        self,
        identity_sink: IdentitySink,
        now: datetime,
        evidence_sink: EvidenceSink | None = None,
        owner_id: CanonicalID | None = None,
        enrichment_sink: PhoneEnrichmentSink | None = None,
        source_record_retractor: SourceRecordRetractor | None = None,
        directory_sink: DirectoryCardSink | None = None,
        *,
        default_phone_region: str = "US",
    ) -> None:
        self._sink = identity_sink
        self._now = now
        self._default_phone_region = default_phone_region
        self._evidence_sink = evidence_sink
        self._owner_id = owner_id
        self._enrichment_sink = enrichment_sink
        self._retractor = source_record_retractor
        self._directory_sink = directory_sink

    def sync(self) -> ProviderHealth:
        """Read all contacts and emit one IdentitySignal per contact.

        Also emits RelationshipEvidence for contactRelations when evidence_sink
        and owner_id are provided.

        Returns ProviderHealth with records_available set to contact count.
        Raises ProviderAuthError if Contacts permission is not granted.
        Raises ProviderUnavailableError if pyobjc is not installed.
        """
        self._check_permission()
        raw_contacts = self._fetch_raw_contacts()
        me_identifier = self._fetch_me_identifier()

        if self._directory_sink is not None:
            # Directory mode (first-run-critical-path D1): the address book is a directory,
            # never a population — owner alias closure + raw index + activation seeds only.
            return self._sync_directory_mode(raw_contacts, me_identifier)

        # Legacy naive mode (no directory sink): bulk-assert every card. The wired product
        # ALWAYS injects the directory sink, so this path exists only for sink-less naive
        # operation (engine law: every provider works in naive mode).
        signals: list[IdentitySignal] = []

        for contact in raw_contacts:
            contact_id = _str_attr(contact, "identifier")
            is_me = bool(me_identifier and contact_id == me_identifier)
            signal = self._contact_to_signal(contact, is_self=is_me)
            if signal is not None:
                signals.append(signal)

        if signals:
            self._sink.assert_identities(signals)

        # `_fetch_raw_contacts` is a COMPLETE read of the Contacts store, so the card ids it did
        # NOT return are cards the owner deleted. Report the full seen-set so the engine retracts
        # those stale source-record pointers — otherwise the product goes on claiming a deleted
        # contact card still exists (ERASE-005). Skipped on an empty read: "zero cards" is
        # indistinguishable from a permission/read failure here, and wiping every card pointer on
        # that ambiguity would be the silent-degradation foot-gun (RZI-018).
        seen_card_ids = {_str_attr(contact, "identifier") for contact in raw_contacts}
        seen_card_ids.discard("")
        retracted = 0
        if self._retractor is not None and seen_card_ids:
            retracted = self._retractor.retract_absent_source_records(
                IdentifierType.apple_contact_id, seen_card_ids, self._now
            )

        # Trigger enrichment for phone-only contacts (phone identifiers, zero email).
        if self._enrichment_sink is not None:
            self._enqueue_phone_only_enrichment(signals)

        # Emit contact_relation evidence for contactRelations entries (task 5.2)
        relation_count = 0
        if self._evidence_sink is not None and self._owner_id is not None:
            relation_count = self._emit_contact_relations(raw_contacts)

        count = len(signals)
        logger.info(
            "apple_contacts sync complete",
            extra={
                "contact_count": count,
                "relation_evidence_count": relation_count,
                "retracted_card_records": retracted,
            },
        )
        return ProviderHealth(
            provider_name="apple_contacts",
            status=ProviderStatus.ready,
            access_tier=ProviderAccessTier.MACOS_FREE_RIDE,
            records_available=count,
        )

    def _sync_directory_mode(
        self, raw_contacts: list[Any], me_identifier: str | None
    ) -> ProviderHealth:
        """Directory-mode sync: owner closure → raw index → seeds → deletion truth.

        Order is the causal chain (first-run-critical-path D5): the Me card asserts FIRST so
        the owner's alias set is closed before anything downstream derives; every card lands
        in the raw index (no resolution); the interaction join + relation-web seed activate
        exactly the cards that are part of the owner's life.
        """
        assert self._directory_sink is not None
        me_signal: IdentitySignal | None = None
        cards: list[DirectoryCard] = []
        by_card_id: dict[str, int] = {}
        for contact in raw_contacts:
            contact_id = _str_attr(contact, "identifier")
            is_me = bool(me_identifier and contact_id == me_identifier)
            signal = self._contact_to_signal(contact, is_self=is_me)
            if signal is None:
                continue
            if is_me and me_signal is None:
                me_signal = signal
            card = self._card_from_contact(contact, signal, is_me)
            if card.card_id in by_card_id:
                # The SAME provider person identifier appearing twice in one complete read is
                # one person statement (ID-005): coalesce into a UNION card — a last-writer
                # replace would silently drop the first record's identifiers.
                prior = cards[by_card_id[card.card_id]]
                merged_idents = tuple(dict.fromkeys([*prior.identifiers, *card.identifiers]))
                digest_basis = "|".join(
                    sorted(f"{i.identifier_type.value}={i.value}" for i in merged_idents)
                )
                display = prior.display_name or card.display_name
                # Merge relations as PAIRS — independent label/name dedup destroys the
                # pairing (audit finding 3: two labels can collapse onto one name).
                merged_pairs = tuple(
                    dict.fromkeys(
                        [
                            *((r.label, r.name) for r in prior.relations),
                            *((r.label, r.name) for r in card.relations),
                        ]
                    )
                )
                relation_basis = sorted(
                    json.dumps([label, name], separators=(",", ":")) for label, name in merged_pairs
                )
                cards[by_card_id[card.card_id]] = prior.model_copy(
                    update={
                        "identifiers": merged_idents,
                        "display_name": display,
                        "relations": tuple(
                            DirectoryRelation(label=label, name=name)
                            for label, name in merged_pairs
                        ),
                        "content_digest": hashlib.sha256(
                            f"{display}|{digest_basis}|{relation_basis}|union".encode()
                        ).hexdigest(),
                    }
                )
            else:
                by_card_id[card.card_id] = len(cards)
                cards.append(card)

        if me_signal is not None:
            # Owner alias closure precedes EVERYTHING (the owner-closure-precedes-derive pin).
            self._sink.assert_identities([me_signal])

        summary = self._directory_sink.upsert_directory_cards(cards, self._now)
        seeded = self._directory_sink.activate_relation_web(self._now)

        seen_card_ids = {_str_attr(contact, "identifier") for contact in raw_contacts}
        seen_card_ids.discard("")
        retracted = 0
        removed = 0
        if seen_card_ids:
            if self._retractor is not None:
                retracted = self._retractor.retract_absent_source_records(
                    IdentifierType.apple_contact_id, seen_card_ids, self._now
                )
            removed = self._directory_sink.retract_absent_directory_cards(
                _SOURCE, seen_card_ids, self._now
            )

        relation_count = 0
        if self._evidence_sink is not None and self._owner_id is not None:
            relation_count = self._emit_contact_relations(raw_contacts)

        logger.info(
            "apple_contacts directory sync complete",
            extra={
                "card_count": summary.cards,
                "changed_cards": summary.changed,
                "activated_by_interaction": summary.activated_by_interaction,
                "relation_seeded": seeded,
                "relation_evidence_count": relation_count,
                "retracted_card_records": retracted,
                "removed_directory_cards": removed,
                "me_card_present": me_signal is not None,
            },
        )
        return ProviderHealth(
            provider_name="apple_contacts",
            status=ProviderStatus.ready,
            access_tier=ProviderAccessTier.MACOS_FREE_RIDE,
            records_available=summary.cards,
        )

    def _card_from_contact(
        self, contact: Any, signal: IdentitySignal, is_me: bool
    ) -> DirectoryCard:
        """A raw index card from the already-parsed signal + the card's relation entries."""
        # Typed (label, name) PAIRS (first-run-integrity-hardening): the two stored tuples
        # are projections of THIS list — never built or deduped independently.
        relation_pairs: list[tuple[str, str]] = []
        for labeled_value in _labeled_values(contact, "contactRelations"):
            label = _str_attr(labeled_value, "label")
            relation = _attr(labeled_value, "value")
            name = _str_attr(relation, "name") if relation is not None else ""
            if name:
                relation_pairs.append(
                    (_map_apple_label_to_subtype(label) if label else "related", name)
                )
        display = signal.display_name.value if signal.display_name is not None else ""
        digest_basis = "|".join(
            sorted(f"{i.identifier_type.value}={i.value}" for i in signal.identifiers)
        )
        # Relations are digest CONTENT as pairs — a label change (spouse -> sibling) with the
        # same name must change the digest (audit finding 3). Canonical JSON per pair (review
        # R6): a delimiter inside a label/name can never collide two distinct pairs.
        relation_basis = sorted(
            json.dumps([label, name], separators=(",", ":")) for label, name in relation_pairs
        )
        digest = hashlib.sha256(
            f"{display}|{digest_basis}|{relation_basis}|{is_me}".encode()
        ).hexdigest()
        return DirectoryCard(
            card_id=_str_attr(contact, "identifier"),
            source=_SOURCE,
            display_name=display,
            identifiers=tuple(
                DirectoryIdentifier(identifier_type=i.identifier_type, value=i.value)
                for i in signal.identifiers
            ),
            relations=tuple(
                DirectoryRelation(label=label, name=name) for label, name in relation_pairs
            ),
            is_me=is_me,
            content_digest=digest,
            observed_at=self._now,
        )

    def _enqueue_phone_only_enrichment(self, signals: list[IdentitySignal]) -> None:
        """Enqueue enrichment for contacts that have phone numbers but no email.

        A contact with an email already has a strong identity signal; phone-only
        contacts are the ones enrichment can meaningfully label.
        """
        assert self._enrichment_sink is not None
        for signal in signals:
            if signal.is_self:
                continue
            phones = [
                i.value
                for i in signal.identifiers
                if i.identifier_type == IdentifierType.phone_e164
            ]
            has_email = any(i.identifier_type == IdentifierType.email for i in signal.identifiers)
            if not phones or has_email:
                continue
            for number in phones:
                self._enrichment_sink.enqueue_enrichment(number, [], _SOURCE)

    def _emit_contact_relations(self, raw_contacts: list[Any]) -> int:
        """Emit RelationshipEvidence for contactRelations entries.

        Apple Contacts stores relations on the contact card that HAS the
        relationship (e.g. owner's card says "my spouse is Spouse Example"), not
        on the related person's card. Two cases are handled:

        Case 1 — Owner's card: relations name other people as related to owner.
          Build a name→canonical map from all contacts, then look up each
          named person to get their canonical ID.

        Case 2 — Other contacts: if their contactRelations include the owner's
          name, treat that contact as entity_b with the given label subtype.

        Requires evidence_sink and owner_id to be set — callers must check.
        Returns count of evidence records emitted.
        """
        assert self._evidence_sink is not None
        assert self._owner_id is not None

        # Phase 1: build full-name → canonical ID lookup from all contacts.
        # Used to resolve named persons in the owner's contactRelations.
        name_to_canonical: dict[str, CanonicalID] = {}
        for contact in raw_contacts:
            cid = self._resolve_contact_canonical(contact)
            if cid is None:
                continue
            given = _str_attr(contact, "givenName").strip()
            middle = _str_attr(contact, "middleName").strip()
            family = _str_attr(contact, "familyName").strip()
            parts = [p for p in [given, middle, family] if p]
            full_name = " ".join(parts)
            if full_name:
                name_to_canonical[full_name.lower()] = cid
            # Also store without middle name for partial matching
            if given and family:
                name_to_canonical[f"{given} {family}".lower()] = cid

        # Phase 2: get owner's display name for reverse lookup (Case 2)
        lookup_fn = getattr(self._sink, "get_person", None)
        owner_names: set[str] = set()
        if lookup_fn is not None:
            owner_person = lookup_fn(self._owner_id)
            if owner_person is not None:
                pname = getattr(owner_person, "preferred_name", None)
                if pname:
                    owner_names.add(str(pname).lower())

        evidence_list: list[RelationshipEvidence] = []

        for contact in raw_contacts:
            relations = _labeled_values(contact, "contactRelations")
            if not relations:
                continue

            contact_canonical = self._resolve_contact_canonical(contact)

            for labeled_value in relations:
                raw_label = _str_attr(labeled_value, "label")
                # CNContactRelation.name() is the display name of the related person
                relation_obj = _attr(labeled_value, "value")
                named_person = (
                    _str_attr(relation_obj, "name").strip() if relation_obj is not None else ""
                )

                if not raw_label:
                    continue

                subtype = _map_apple_label_to_subtype(raw_label)

                # Case 1: this is the owner's card — contactRelations name
                # people who are related TO the owner.
                if contact_canonical is not None and contact_canonical == self._owner_id:
                    if not named_person:
                        continue
                    canonical_b = _lookup_by_name(named_person, name_to_canonical)
                    if canonical_b is None or canonical_b == self._owner_id:
                        continue
                    evidence_list.append(
                        RelationshipEvidence(
                            source=_SOURCE,
                            from_canonical_id=self._owner_id,
                            to_canonical_id=canonical_b,
                            evidence_type=EvidenceType.contact_relation,
                            signal={"subtype": subtype, "apple_label": raw_label},
                            confidence=1.0,
                            observed_at=self._now,
                        ),
                    )

                # Case 2: another person's card names the owner as related to them —
                # treat that contact as entity_b, with the given label as the subtype.
                elif contact_canonical is not None and named_person.lower() in owner_names:
                    evidence_list.append(
                        RelationshipEvidence(
                            source=_SOURCE,
                            from_canonical_id=self._owner_id,
                            to_canonical_id=contact_canonical,
                            evidence_type=EvidenceType.contact_relation,
                            signal={"subtype": subtype, "apple_label": raw_label},
                            confidence=1.0,
                            observed_at=self._now,
                        ),
                    )

        if evidence_list:
            self._evidence_sink.submit_evidence(evidence_list)

        return len(evidence_list)

    def _resolve_contact_canonical(self, contact: Any) -> CanonicalID | None:
        """Resolve a contact to its canonical ID by asking the identity sink.

        Tries apple_contact_id first, then email.
        Returns None if resolution fails — emission is silently skipped.
        """
        contact_id = _str_attr(contact, "identifier")
        lookup = getattr(self._sink, "get_canonical_id_for_identifier", None)
        if lookup is None:
            return None

        # Try apple_contact_id first
        if contact_id:
            cid: CanonicalID | None = lookup(IdentifierType.apple_contact_id, contact_id)
            if cid is not None:
                return cid

        # Fall back to email
        for labeled_value in _labeled_values(contact, "emailAddresses"):
            email = _str_attr(labeled_value, "value")
            if email:
                cid = lookup(IdentifierType.email, email)
                if cid is not None:
                    return cid

        return None

    def _fetch_me_identifier(self) -> str | None:
        """Return the CNContactStore Me card identifier, or None when no Me card is designated.

        Owner identity is foundational (RZI-003), so this is **fail-fast, not fail-soft**: it does
        NOT swallow exceptions (the old broad ``except: return None`` hid a wrong-API bug —
        ``meContactIdentifier()`` is not a CNContactStore method — by silently degrading the owner's
        self-identity to "no card"). A genuinely-undesignated Me card is the ONLY soft case: the
        real ``unifiedMeContactWithKeysToFetch:error:`` API returns ``None`` (no exception), the
        owner is then anchored from other bootstrap signals, and that legitimate None is returned.
        Any unexpected read failure propagates so the mandatory apple_contacts provider halts the
        sync loudly (``OwnerNotSetError``) instead of quietly losing the owner's Me card.

        ``_check_permission()`` (called before this in ``sync``) already handles the missing-pyobjc
        and denied-authorization cases, so reaching here means the store is usable.
        """
        import Contacts

        store = Contacts.CNContactStore.alloc().init()
        me_contact, _err = store.unifiedMeContactWithKeysToFetch_error_(
            [Contacts.CNContactIdentifierKey], None
        )
        if me_contact is None:
            return None  # no Me card designated — legitimate; owner anchors from other signals
        me_id = me_contact.identifier()
        return str(me_id) if me_id else None

    # ------------------------------------------------------------------
    # System boundary — mocked in unit tests
    # ------------------------------------------------------------------

    def _check_permission(self) -> None:
        """Check Contacts authorization status. Raises on denied/unavailable."""
        try:
            import Contacts
        except ImportError as exc:
            raise ProviderUnavailableError(
                "pyobjc-framework-Contacts is not installed. "
                "Install universal-contacts[macos] to enable Apple Contacts sync.",
                details={"error": str(exc)},
            ) from exc

        status = int(
            Contacts.CNContactStore.authorizationStatusForEntityType_(_ENTITY_TYPE_CONTACTS)
        )
        # Status-only gate — the daemon MUST NOT call requestAccess. A macOS TCC prompt can only be
        # presented by the FOREGROUND app host; a background requestAccess from this provider (it
        # runs in the daemon) auto-denies and STICKILY blocks the host prompt (RZI-007;
        # background-daemon-tcc-poison). not-determined is honestly surfaced so the host can still
        # prompt — never coerced into a background request.
        if status == _AUTH_NOT_DETERMINED:
            raise ProviderAuthError(
                "Contacts access not yet granted.",
                details={
                    "user_action": (
                        "Grant Contacts access from the the app that launched the command — it shows the macOS prompt."
                    ),
                    "status": status,
                },
            )
        if status in (_AUTH_DENIED, _AUTH_RESTRICTED):
            raise ProviderAuthError(
                "Contacts access denied.",
                details={
                    "user_action": (
                        "Grant Contacts access in System Settings → Privacy & Security → Contacts"
                    ),
                    "status": status,
                },
            )

    def _fetch_raw_contacts(self) -> list[Any]:
        """Fetch all contacts from CNContactStore.

        Returns a list of CNContact objects. Isolated here so unit tests
        can monkeypatch this method without importing pyobjc.
        """
        import Contacts  # pyobjc macOS-only; stubs present on macOS

        keys_to_fetch = [
            # Identity
            Contacts.CNContactIdentifierKey,
            # Name fields
            Contacts.CNContactNamePrefixKey,
            Contacts.CNContactGivenNameKey,
            Contacts.CNContactMiddleNameKey,
            Contacts.CNContactFamilyNameKey,
            Contacts.CNContactPreviousFamilyNameKey,
            Contacts.CNContactNameSuffixKey,
            Contacts.CNContactNicknameKey,
            Contacts.CNContactPhoneticGivenNameKey,
            Contacts.CNContactPhoneticMiddleNameKey,
            Contacts.CNContactPhoneticFamilyNameKey,
            # Work
            Contacts.CNContactOrganizationNameKey,
            Contacts.CNContactDepartmentNameKey,
            Contacts.CNContactJobTitleKey,
            Contacts.CNContactPhoneticOrganizationNameKey,
            # Contact info — all linked value types
            Contacts.CNContactEmailAddressesKey,
            Contacts.CNContactPhoneNumbersKey,
            Contacts.CNContactUrlAddressesKey,
            Contacts.CNContactSocialProfilesKey,
            Contacts.CNContactInstantMessageAddressesKey,
            Contacts.CNContactPostalAddressesKey,
            # Dates
            Contacts.CNContactBirthdayKey,
            Contacts.CNContactNonGregorianBirthdayKey,
            Contacts.CNContactDatesKey,
            # Relations
            Contacts.CNContactRelationsKey,
            # Notes — fetched for future engine-level parsing (handles, URLs in freeform text)
            Contacts.CNContactNoteKey,
        ]

        store = Contacts.CNContactStore.alloc().init()

        # Block-free fetch: per container, unifiedContactsMatchingPredicate. The packaged runtime
        # Cython-compiles this module, and pyobjc cannot bridge a Cython function as an ObjC block
        # ("Cannot create native callable for instances of type cython_function_or_method"), so
        # enumerateContactsWithFetchRequest_error_usingBlock_ failed every sync and — Contacts being
        # mandatory — halted the whole sync loop.
        #
        # FAIL CLOSED: callers treat this result as a COMPLETE read and retract every card id it
        # does not return (ERASE-005). Skipping one failed container would therefore report a
        # partial snapshot as complete and mass-retract that container's cards. Any container
        # error raises instead, so the sync degrades and no retraction runs.
        #
        # A unified contact linked across containers comes back once per container as the SAME
        # unified CNContact (same identifier, same unified field values), so first-wins dedupe
        # loses nothing.
        containers, err = store.containersMatchingPredicate_error_(None, None)
        if containers is None:
            raise ProviderUnavailableError(
                "Could not list Contacts containers.",
                details={"error": str(err), "step": "containersMatchingPredicate"},
            )

        contacts: list[Any] = []
        seen: set[str] = set()
        for container in containers:
            predicate = Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(
                container.identifier(),
            )
            batch, err = store.unifiedContactsMatchingPredicate_keysToFetch_error_(
                predicate,
                keys_to_fetch,
                None,
            )
            if batch is None:
                raise ProviderUnavailableError(
                    "Could not read one Contacts container — refusing a partial snapshot.",
                    details={"error": str(err), "step": "unifiedContactsMatchingPredicate"},
                )
            for contact in batch:
                contact_id = str(contact.identifier())
                if contact_id not in seen:
                    seen.add(contact_id)
                    contacts.append(contact)
        return contacts

    # ------------------------------------------------------------------
    # Domain logic — tested with fixture data, no pyobjc
    # ------------------------------------------------------------------

    def _contact_to_signal(self, contact: Any, is_self: bool = False) -> IdentitySignal | None:
        """Convert a CNContact (or duck-typed mock) to an IdentitySignal.

        Returns None if the contact has no usable identifiers.
        is_self=True marks this as the owner's Me card — stamped via assert_identities().
        """
        identifiers: list[RawIdentifier] = []

        # apple_contact_id — always present on a valid CNContact
        contact_id = _str_attr(contact, "identifier")
        if contact_id:
            identifiers.append(
                RawIdentifier(
                    identifier_type=IdentifierType.apple_contact_id,
                    value=contact_id,
                    source=_SOURCE,
                    observed_at=self._now,
                ),
            )

        # email addresses
        for labeled_value in _labeled_values(contact, "emailAddresses"):
            email = _str_attr(labeled_value, "value")
            if email:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.email,
                        value=email,
                        source=_SOURCE,
                        observed_at=self._now,
                    ),
                )

        # phone numbers — normalize to E.164 via the single canonical normalizer
        # (RZI-014/E029) so a Contacts number keys identically to the same number observed
        # in chat/calendar. A number it cannot parse is not emitted as a phone_e164 key.
        for labeled_value in _labeled_values(contact, "phoneNumbers"):
            phone_obj = _attr(labeled_value, "value")
            if phone_obj is not None:
                raw_phone = _str_attr(phone_obj, "stringValue")
                phone = (
                    normalize_phone_e164(raw_phone, default_region=self._default_phone_region)
                    if raw_phone else None
                )
                if phone:
                    identifiers.append(
                        RawIdentifier(
                            identifier_type=IdentifierType.phone_e164,
                            value=phone,
                            source=_SOURCE,
                            observed_at=self._now,
                        ),
                    )

        # URL addresses — classify by domain; for handle types extract the handle
        for labeled_value in _labeled_values(contact, "urlAddresses"):
            url_val = _str_attr(labeled_value, "value")
            if url_val:
                itype, canonical_val = _classify_url(url_val)
                identifiers.append(
                    RawIdentifier(
                        identifier_type=itype,
                        value=canonical_val,
                        source=_SOURCE,
                        observed_at=self._now,
                    ),
                )

        # Social profiles (CNSocialProfile: Facebook, Twitter, LinkedIn, GitHub, etc.)
        for labeled_value in _labeled_values(contact, "socialProfiles"):
            profile = _attr(labeled_value, "value")
            if profile is None:
                continue
            service = _str_attr(profile, "service").lower()
            username = _str_attr(profile, "username")
            url_string = _str_attr(profile, "urlString")

            if service == "github" and username:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.github_handle,
                        value=username,
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            elif service == "twitter" and username:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.twitter_handle,
                        value=username.lstrip("@"),
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            elif service == "instagram" and username:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.instagram_handle,
                        value=username.lstrip("@"),
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            elif service == "linkedin" and url_string:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.linkedin_url,
                        value=url_string,
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            elif service == "facebook" and url_string:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.facebook_url,
                        value=url_string,
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            elif url_string:
                itype, canonical_val = _classify_url(url_string)
                identifiers.append(
                    RawIdentifier(
                        identifier_type=itype,
                        value=canonical_val,
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            elif username and service:
                # Unknown social service: preserve as a typed URL-like scoped handle.
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.url,
                        value=f"{service}:{username}",
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )

        # Instant message addresses (iMessage, Skype, etc.)
        for labeled_value in _labeled_values(contact, "instantMessageAddresses"):
            im = _attr(labeled_value, "value")
            if im is None:
                continue
            service = _str_attr(im, "service").lower()
            username = _str_attr(im, "username")
            if not username:
                continue

            if service == "imessage":
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.imessage_id,
                        value=username,
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )
            else:
                identifiers.append(
                    RawIdentifier(
                        identifier_type=IdentifierType.imessage_handle,
                        value=f"{service}:{username}",
                        source=_SOURCE,
                        observed_at=self._now,
                    )
                )

        # Organizational context — org, job_title, department (sphere classification signals)
        org = _str_attr(contact, "organizationName") or ""
        if org.strip():
            identifiers.append(
                RawIdentifier(
                    identifier_type=IdentifierType.org,
                    value=org.strip().lower(),
                    source=_SOURCE,
                    observed_at=self._now,
                )
            )
        job_title = _str_attr(contact, "jobTitle") or ""
        if job_title.strip():
            identifiers.append(
                RawIdentifier(
                    identifier_type=IdentifierType.job_title,
                    value=job_title.strip().lower(),
                    source=_SOURCE,
                    observed_at=self._now,
                )
            )
        department = _str_attr(contact, "departmentName") or ""
        if department.strip():
            identifiers.append(
                RawIdentifier(
                    identifier_type=IdentifierType.department,
                    value=department.strip().lower(),
                    source=_SOURCE,
                    observed_at=self._now,
                )
            )

        if not identifiers:
            return None

        # Build typed display name candidate.
        given = _str_attr(contact, "givenName") or ""
        middle = _str_attr(contact, "middleName") or ""
        family = _str_attr(contact, "familyName") or ""
        nickname = _str_attr(contact, "nickname") or ""
        org = _str_attr(contact, "organizationName") or ""
        full = " ".join(p for p in [given, middle, family] if p)
        name = full or nickname or org

        # If no text name, use first phone number as display name
        if not name:
            for lv in _labeled_values(contact, "phoneNumbers"):
                phone_obj = _attr(lv, "value")
                if phone_obj:
                    phone = _str_attr(phone_obj, "stringValue")
                    if phone:
                        name = phone
                        break

        # Skip contacts with no name AND no email — pure UUID stubs are not useful
        has_email = any(i.identifier_type == IdentifierType.email for i in identifiers)
        if not name and not has_email:
            return None

        return IdentitySignal(
            identifiers=identifiers,
            co_occurrence_context="Apple Contacts identity",
            display_name=(
                IdentityName(value=name, source=_SOURCE, confidence=0.95) if name else None
            ),
            source=_SOURCE,
            observed_at=self._now,
            is_self=is_self,
        )


# ------------------------------------------------------------------
# Helpers for CNContact attribute access — work with both real pyobjc
# objects and plain mock objects in tests
# ------------------------------------------------------------------


def _attr(obj: Any, name: str) -> Any:
    """Get an attribute by name, returning None if absent."""
    try:
        return getattr(obj, name)()  # pyobjc uses method calls
    except (AttributeError, TypeError):
        try:
            return getattr(obj, name)  # plain Python attribute (mocks)
        except AttributeError:
            return None


def _str_attr(obj: Any, name: str) -> str:
    """Get a string attribute, returning empty string if absent or None."""
    val = _attr(obj, name)
    if val is None:
        return ""
    return str(val)


def _labeled_values(obj: Any, name: str) -> list[Any]:
    """Get a list of CNLabeledValue objects (or mock equivalents)."""
    val = _attr(obj, name)
    if val is None:
        return []
    try:
        return list(val)
    except TypeError:
        return []


def _lookup_by_name(name: str, name_map: dict[str, CanonicalID]) -> CanonicalID | None:
    """Look up a canonical ID by display name with progressive fallbacks.

    Tries: exact → strip middle initials → first+last only.
    The relation's stored name may include middle initials not present in the
    contact card (e.g. "Alice B. Example" vs contact "Alice Example").
    """
    key = name.strip().lower()
    if key in name_map:
        return name_map[key]
    # Strip single-char initials (e.g. "Alice B. Example" → "alice example")
    parts = key.split()
    bare = {p: p.replace(".", "") for p in parts}  # "b." and "b" are both initials
    filtered = [p for p in parts if len(bare[p]) > 1 or not bare[p].isalpha()]
    if filtered and len(filtered) < len(parts):
        short_key = " ".join(filtered)
        if short_key in name_map:
            return name_map[short_key]
    # First + last only
    if len(parts) >= 2:
        first_last = f"{parts[0]} {parts[-1]}"
        if first_last in name_map:
            return name_map[first_last]
    return None


def _classify_url(url: str) -> tuple[IdentifierType, str]:
    """Map a URL to (IdentifierType, canonical_value).

    For handle-based platforms (Twitter/X, Instagram, GitHub), extract
    the username as the canonical value — the URL itself is not the identifier.
    For URL-based platforms (LinkedIn, Facebook), return the URL as-is.
    Everything else falls back to (url, original_url).
    """
    lower = url.strip().lower()

    if "linkedin.com/" in lower:
        return IdentifierType.linkedin_url, url.strip()

    if "facebook.com/" in lower or "fb.com/" in lower:
        return IdentifierType.facebook_url, url.strip()

    # Handle-based platforms: extract the first path segment as username
    try:
        parsed = urlparse(lower)
        handle = parsed.path.strip("/").split("/")[0]
    except Exception:
        handle = ""

    if (
        handle
        and ("twitter.com" in lower or "x.com" in lower)
        and handle not in ("i", "intent", "share", "hashtag", "search")
    ):
        # Skip special Twitter paths that aren't profiles
        return IdentifierType.twitter_handle, handle

    if handle and "instagram.com" in lower and handle not in ("p", "explore", "reel", "stories"):
        return IdentifierType.instagram_handle, handle

    if (
        handle
        and "github.com" in lower
        and handle not in ("orgs", "marketplace", "features", "topics")
    ):
        return IdentifierType.github_handle, handle

    return IdentifierType.url, url.strip()
