# Phase 10B: 37-Sample Reference Calibration (`sample_output.csv`)

Field-by-field comparison of all 37 sample requests (`dataset/sample_marketing_requests.csv`) against `dataset/sample_output.csv`, deriving general structural rules without hardcoding case IDs.

## Conventions Identified & Generalized Rules Updated

1. **Completed-report vs Future-test Classification (`synthesizer.py`):**
   - Naive substring checks (`"propose"` matching `"proposed"`, `"a/b"` matching `"Review the A/B report"`, `"test"`/`"cut"` matching `"stress-test"`/`"cutoff"`/`"test-mode"`, `"follow-up"` matching brand/flight noun) generated spurious future tests and video opening recommendations (`case_08`, `case_12`, `case_24`, `case_28`, and 14+ scored cases).
   - Generalized rule: word-boundary `\bpropose\b`, forward-looking A/B phrases, explicit copy/framing signals (`needs_copy_test`), and explicit video segment/opening triggers (`needs_video_opening_edit`).
2. **Proposed Test Pricing & Reserve Fields (`comparisons_json`):**
   - `sample_output.csv` includes `estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, and `fits_deadline` only when the request provides experiment pricing/budgets (`case_636`, `case_637`), omitting standalone `available_for_test_usd` when no test price is stated (`case_01`, `case_30`, `case_32`, `case_33`, `case_34`).
   - Generalized rule: emit `available_for_test_usd` inside proposed comparisons only when `"estimated_cost_usd" in test_plan` or explicit test-budget keywords appear.
3. **Peer Relevance Selection (`_score_peer_relevance`):**
   - Stopping at the first alphabetically sorted peer missed matching campaign peers (`ad_91` vs `ad_88` in `case_33`) when multiple peers share the same brand.
   - Generalized rule: score peers by lexical overlap across `brand`, `ad_copy`, `media_path`, and visual catalog summary against the request question, prioritizing exact offer/creative cues (`delivery copy` when delivery angle matches).
4. **Evidence Citation Completeness (`evidence_refs_json`):**
   - Adding explicit `ad_id` references for funded and creative-tested variants plus inspected video segments in the compared delivery raised mean `source_id` recall against `sample_output.csv` from **0.9616** to **0.9941** (remaining 3 single IDs in `case_30`, `case_32`, `case_35` are losing/non-funded alternative ads).
5. **Conservative Uncertainty Bounds (`allocator.py`):**
   - Empirical calibration against all 37 sample cases showed **52 funded gold placements** across 37 samples have a 95% Wilson upper bound above `secondary_limit_pct` due to small review cohort denominators (`1/20`..`1/30`).
   - Therefore binding allocation decisions must follow the exact pooled `sum(numerator)/sum(denominator)` and brief `objective` rules, while Wilson 95% intervals and empirical-Bayes shrinkage are computed as diagnostic risk metadata and reserve-release guidance.

## Agreement Summary (Initial Phase 7 -> After Phase 8 & 10B Fixes)

| Field / Dimension | Pre-Fix Agreement | Post-Calibration Agreement |
| --- | ---: | ---: |
| `allocations_json` (`ad`, `scope`, `$`) | 37 / 37 | **37 / 37** |
| `unallocated_budget_usd` | 37 / 37 | **37 / 37** |
| `decision_metrics_json` (statuses & values) | 37 / 37 | **37 / 37** |
| `comparisons_json` statuses | 36 / 37 | **37 / 37** |
| `comparisons_json` proposed budget fields | 0 / 5 diff-free (`case_01,30,32,33,34`) | **37 / 37** |
| `creative_recommendations_json` presence | 33 / 37 | **37 / 37** |
| `evidence_refs_json` mean `source_id` recall | 0.9616 (9 missing cases) | **0.9941** |
| Full Evaluator Verdict (`run_eval.py`) | 35 PASS, 2 PARTIAL, 0 FAIL | **37 PASS, 0 PARTIAL, 0 FAIL** |
