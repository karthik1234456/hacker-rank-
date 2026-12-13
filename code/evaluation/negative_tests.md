# Evaluator Negative Tests Report

Base request used: `case_36` (cutoff `2026-12-16`). All 7 corrupted plans must be flagged as `FAIL`.

| Test Case | Expected Category | Evaluator Verdict | Caught? | Detected Issue Categories |
| --- | --- | --- | --- | --- |
| `over_budget` | `budget_conservation_failed` | FAIL | YES | `budget_conservation_failed` |
| `ineligible_scope` | `ineligible_scope_funded` | FAIL | YES | `ineligible_scope_funded, suboptimal_allocation` |
| `post_as_of_evidence` | `post_cutoff_ref` | FAIL | YES | `post_cutoff_ref` |
| `wrong_secondary_math` | `metric_value_mismatch` | FAIL | YES | `metric_value_mismatch` |
| `fabricated_timestamp` | `fabricated_video_timestamp` | FAIL | YES | `creative_cited_without_inspection, foreign_creative_ad, fabricated_video_timestamp` |
| `suboptimal_allocation` | `suboptimal_allocation` | FAIL | YES | `suboptimal_allocation` |
| `false_ab_credit_claim` | `false_ab_credit_claim` | FAIL | YES | `false_ab_credit_claim` |
