## ADDED Requirements

### Requirement: Write-back receipts table
The store SHALL keep a `write_back_receipts` table (`receipt_id` PK, `source`, `card_id`, `person_id`, `field`, `value_normalized`, `written_claim_ids` JSON, `etag_after`, `written_at`, `created_at`, `updated_at`) created by an additive migration and indexed on `(source, card_id)`.

#### Scenario: Forget removes receipt values
- **WHEN** a person is forgotten
- **THEN** every receipt of theirs that carries a contact value is deleted in the same transaction, and only `field = '_card'` creation markers (whose `value_normalized` is the card href) remain, so a later plan can offer to delete cards Universal Contacts created

#### Scenario: Projection reset keeps receipts
- **WHEN** `reset_identity_projection()` runs
- **THEN** no receipt is deleted
