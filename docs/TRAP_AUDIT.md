# Trap Audit Across All 500 Scored Outputs

Audited all 500 scored requests in `dataset/marketing_requests.csv` against the final live-Gemini `output.csv` and `code/runs/traces/case_*.json` using independent raw SQLite verification (`code/evaluation/run_eval.py`) and the 12-trap submission gate (`STEP 5`).

## Audit Summary (Before vs After Hardening & Live Gemini Run)

| # | Trap Category | Initial Findings (Pre-Phase 8/9 Audit) | Root Cause Fix in General Logic | Final 500-Case Count |
| --- | --- | --- | --- | ---: |
| 1 | `as_of` leakage (deliveries, outcomes, secondary, limits, AB tests, video segments) | `0` | Strict `delivery_date <= as_of`, `reported_on <= as_of`, `effective_on <= as_of` enforced in `tools/data_tools.py`, `verify/verifier.py`, and raw SQLite `run_eval.py`. | **0** |
| 2 | Wrong join / client vs peer mixing | `0` | Strict `ad_id` & `delivery_id` joins; `peer` ads segregated to `get_peers` and blocked in `allocator.py` & `verifier.py`. | **0** |
| 3 | Peer misuse (uncomparable benchmark or allocation) | `0` (`case_33` peer mismatch fixed in 10B) | `_check_peer_comparability` verifies goal, audience, and window; `_score_peer_relevance` selects relevant peer creative angle without borrowing metrics. | **0** |
| 4 | Scope & ad limit violations (both caps applied) | `0` | `allocator.py` intersects `scope_cap_usd`, `ad_cap_usd`, `remaining_capacity`, and `parse_shared_ad_cap`; verified LP-optimal across all 500 cases. | **0** |
| 5 | Secondary limit breaches / rate-averaging / immature windows / false partial window | `1` (`case_63` in Phase 9 audit) | Pooled `sum(numerator) / sum(denominator)` math + `as_of >= window_ends_on`; narrowed partial-window detection cleanly. | **0** |
| 6 | `unallocated_budget_usd` conservation & test-cost separation | `0` | `unallocated = round(budget - sum(rollout allocations), 2)` locked deterministically; LLM cannot alter allocations. | **0** |
| 7 | A/B credit without holding audience, placement, offer fixed | `0` (`14` incomplete tag extractions) | `ab.py` flags multi-variable confounding and maps `"assignment roster"` / `"market"` cleanly; verifier blocks `FALSE_AB_ISOLATION_CLAIM`. | **0** |
| 8 | Language comparisons (copy vs audience language) | `0` | `ab.py` inspects both `detect_copy_language(ad_copy)` and `detect_audience_language(scope_language, scope_audience, assignment_method)`. | **0** |
| 9 | Proposed test costing & deadline feasibility | `0` | `test_planner.py` sums 2 arms + one-time fees vs post-rollout reserve; verifier locks numeric test cost/deadline fields. | **0** |
| 10 | Video timestamps & playback window bounds & real disk media decode | `4` sample (`18` uncataloged assets fixed in Phase 10B/11) | Multimodal inspection clamps observations to `[0, duration_s]`, `tools/creative.py` verifies `88/88` assets via OpenCV `cv2`, and `verifier.py` rejects fabricated copy/timestamps/assets. | **0** |
| 11 | "Most clicks" / CTR trap | `0` | Ranks solely by client brief `objective` (`cost_per_outcome`, `max_confirmed_outcomes`, `net_value`); ignores raw clicks/CTR rankings. | **0** |
| 12 | Over-allocation of weak evidence | `0` | Enforces `outcome_status == 'confirmed'`, `min_impressions`, `min_outcomes`, non-zero CPO denominators, leaving unsupported reserve unallocated. | **0** |

**Result:** **0 violations across all 12 traps over all 500 live-Gemini scored requests**, **500/500 PASS** (`0` PARTIAL, `0` FAIL) in `code/evaluation/evaluation.md`, **0 deterministic fallbacks**, **0 final verifier failures**, **500/500 structurally distinct rationales**, and **7/7** negative corruption checks caught in `code/evaluation/negative_tests.md`.
