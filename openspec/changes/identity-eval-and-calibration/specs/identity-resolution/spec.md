## ADDED Requirements

### Requirement: Probability is published as calibrated only for validated populations
The engine SHALL publish `probability` as a calibrated value only for a `(verb, stratum)` population that the shipped calibration map validated on synthetic and public data, SHALL otherwise publish `probability: null` with `calibrated: false` and the raw posterior only as `raw_posterior`, and SHALL never fit a map on the owner's labels in 1.0.

#### Scenario: Fit on synthetic and public data
- **WHEN** the shipped map is built
- **THEN** it is fitted on `TRAIN_SEED` and FEBRL training folds by temperature scaling or Platt scaling with target smoothing, whichever has the lower person-grouped 5-fold log-loss, and isotonic regression is not used

#### Scenario: Validated population
- **WHEN** a population has at least 300 scored items on `TEST_SEED` and both equal-mass and equal-width ECE of the calibrated value are at most 0.05
- **THEN** the map lists it as validated, and judgments in it carry the calibrated `probability`, the `raw_posterior` and `calibrated: true`

#### Scenario: Unvalidated population or version mismatch
- **WHEN** a judgment falls outside every validated population, or the map's `model_version` differs from `matching.MODEL_VERSION`
- **THEN** `probability` is `null`, `raw_posterior` carries the scorer's value, and `calibrated` is `false`

#### Scenario: Queue eligibility does not move
- **WHEN** a map is shipped or changed
- **THEN** review-queue eligibility is still decided by the raw posterior (`review_eligible`), so no pending candidate enters or leaves the queue because of calibration
