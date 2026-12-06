"""Provider registry.

Adding a new provider: implement the class, add an entry here.
CLI derives --source choices from REGISTRY automatically.
Ordered by access tier (lowest cost first) — determines --source all sequence.
"""

from universal_contacts.providers.apple_contacts import AppleContactsProvider  # Tier 0 MACOS_FREE_RIDE

REGISTRY: dict[str, type] = {
    "apple_contacts": AppleContactsProvider,
}
