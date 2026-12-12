# MG-50 Wave Configuration

These JSON files record the locked budgets and per-wave study settings used by the C1-only MG-50 suite-construction workflow. The adjacent `.lock.json` files pin the corresponding study-budget SHA-256. They are run configuration, not candidate outputs or frozen test data.

The settings refer to local inputs and run outputs under `data/` and `artifacts/`; those packages and outputs are intentionally distributed separately and are not included in Git. Before replaying any wave, verify that its referenced C1 inputs match the hashes and provenance expected by the study record. Never overwrite existing wave outputs or frozen suites.
