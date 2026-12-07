## ADDED Requirements

### Requirement: Push archives export as vCard
`ucontacts push archive export <plan-id> [--item <item-id>] PATH` SHALL write the archived pre-change cards of a push plan as a vCard file with mode 0600, so the owner can restore a card by hand, and `push archive prune --before DATE` SHALL delete archives older than DATE only on the owner's command.

#### Scenario: Exporting a plan's archives
- **WHEN** the owner exports the archives of a plan that deleted two cards
- **THEN** the file holds two vCards that vobject parses, each with the archived values, and the file mode is 0600

#### Scenario: Archives of a forgotten person
- **WHEN** a person in the plan has since been forgotten
- **THEN** the export omits their card and reports one item omitted as `forgotten`
