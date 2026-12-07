## ADDED Requirements

### Requirement: Calibrated probability with a minimum-label rule
The engine SHALL report `probability` as the raw scorer posterior passed through the active calibration map, SHALL keep the raw posterior visible, and SHALL claim `calibrated: true` only when a map for the current model version is active (an adopted owner map, or the shipped synthetic map that passed the same held-out test on `TRAIN_SEED`).

#### Scenario: Method depends on how many labels exist
- **WHEN** `ucontacts eval calibrate` fits a map on labelled pairs with a probability
- **THEN** with fewer than 100 labels or fewer than 20 of either class it fits nothing and reports reliability only; with 100 to 499 labels and at least 20 per class it fits Platt scaling on the log-odds; with 500 or more and at least 50 per class it fits isotonic regression when its 5-fold person-grouped log-loss beats Platt's, otherwise Platt

#### Scenario: Adoption needs held-out evidence
- **WHEN** a fitted map's 5-fold person-grouped held-out ECE is above 0.05 or not lower than the raw posterior's
- **THEN** the map is not adopted and `calibrated` stays `false`

#### Scenario: Monotone and versioned
- **WHEN** a map is active
- **THEN** it is monotone non-decreasing so candidate rankings do not change, and a map whose `model_version` differs from `matching.MODEL_VERSION` is ignored

#### Scenario: Map precedence and response fields
- **WHEN** an identity judgment carries a scored probability
- **THEN** the map used is the adopted owner map in `UNIVERSAL_CONTACTS_HOME/eval/`, else the shipped synthetic map for the model version, else none
- **AND** the response carries `probability`, `raw_posterior`, `calibrated`, and `calibration` with its `source` (`owner`, `synthetic` or `none`), method and label count

#### Scenario: Bands apply to the calibrated value
- **WHEN** a map is active
- **THEN** the `likely_same` (`0.95`) and review (`0.20`) bands, and the review producer's threshold, are applied to the calibrated probability, while the exact-full-name rule is unchanged

#### Scenario: Adoption is an owner step with a dry run
- **WHEN** `ucontacts eval calibrate --apply` adopts a map
- **THEN** it first reports how many pending candidates would enter or leave the review queue under the new map, writes the map only under `UNIVERSAL_CONTACTS_HOME/eval/`, and leaves re-scoring to `rescore-candidates --apply`
