"""universal_contacts.bootstrap — owner identity and family stub bootstrap.

Runs synchronously inside PeopleEngine.initialize() before _ready = True.
All sources are Tier 0/1 (local, offline, no credentials). Never raises.
"""

from universal_contacts.bootstrap.bootstrap import (
    BootstrapFamilyStub,
    BootstrapResult,
    OwnerGroundTruthBootstrap,
)
from universal_contacts.bootstrap.contacts_me_proactive import ContactsMeProactiveReader, MeCardData
from universal_contacts.bootstrap.family_sharing import FamilySharingParticipant, FamilySharingReader
from universal_contacts.bootstrap.macos_reader import MacOSSignalReader
from universal_contacts.bootstrap.signals import OwnerSignal, OwnerSignalReader

__all__ = [
    "BootstrapFamilyStub",
    "BootstrapResult",
    "ContactsMeProactiveReader",
    "FamilySharingParticipant",
    "FamilySharingReader",
    "MacOSSignalReader",
    "MeCardData",
    "OwnerGroundTruthBootstrap",
    "OwnerSignal",
    "OwnerSignalReader",
]
