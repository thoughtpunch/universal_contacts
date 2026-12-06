"""Phone-number enrichment providers.

`LocalHeuristicsProvider` is the free, always-on tier (offline geolocation +
message-content heuristics + WhatsApp pushname/business). The remaining
providers are paid and additive; each sources credentials exclusively from a
`SecretStore` at call time and self-disables when its key is absent.
"""

from __future__ import annotations

from universal_contacts.providers.phone_enrichment.caller_name import CallerNameProvider
from universal_contacts.providers.phone_enrichment.local_heuristics import LocalHeuristicsProvider
from universal_contacts.providers.phone_enrichment.reverse_lookup import ReversePhoneLookupProvider
from universal_contacts.providers.phone_enrichment.serp import SerpEnrichmentProvider
from universal_contacts.providers.phone_enrichment.truecaller import TruecallerProvider
from universal_contacts.providers.phone_enrichment.twilio_lookup import TwilioLookupProvider
from universal_contacts.providers.phone_enrichment.whatsapp_names import (
    GroupMemberNameProvider,
    WhatsAppPushNameProvider,
)

__all__ = [
    "CallerNameProvider",
    "GroupMemberNameProvider",
    "LocalHeuristicsProvider",
    "ReversePhoneLookupProvider",
    "SerpEnrichmentProvider",
    "TruecallerProvider",
    "TwilioLookupProvider",
    "WhatsAppPushNameProvider",
]
