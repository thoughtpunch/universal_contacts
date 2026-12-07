## ADDED Requirements

### Requirement: Card review tables
The store SHALL hold `card_review_items` (one open item per card, bound to `card_revision` = the card's `content_digest`), `card_review_values` (each card identifier, its holder and its role) and an append-only `card_decisions` log keyed by source, card and revision, added idempotently with categories and timestamps. A projection reset SHALL keep `card_decisions` and recompute items. Forget SHALL purge `card_review_values` rows naming the forgotten person.

#### Scenario: Reset keeps owner decisions
- **WHEN** the owner kept a card separate and the identity projection is reset and rebuilt
- **THEN** the `card_decisions` row remains and no item is raised for that card revision

#### Scenario: Forget purges item values
- **WHEN** a person named as a holder on a card item is forgotten
- **THEN** no `card_review_values` row names that person or holds their values
