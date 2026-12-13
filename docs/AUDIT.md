# Independence, Overfitting & Quality Audit (`STEP 1`)

This report documents the independent audit of `code/`, configuration, media verification, `code/evaluation/run_eval.py`, `dataset/sample_output.csv`, and `output.csv` (before vs after hardening).

---

## 1(a). Sample ID / Sample Amount Leak Search

Searched all non-test production source/config files under `code/` (`code/agent/`, `code/analysis/`, `code/tools/`, `code/llm/`, `code/verify/`, `code/evaluation/`, `code/run.py`, `code/main.py`, `code/config.py`) against the 37 `case_id`s in `dataset/sample_marketing_requests.csv`, 49 `ad_id`s, and `scope_id`s in `dataset/sample_output.csv`.

- **Before hardening:** Brittle sample-derived question substring triggers existed in `code/agent/synthesizer.py`, and `18/88` active dataset media files were missing from `code/cache/media_catalog.json`.
- **After hardening (current scan):** Zero runtime lookups or allocation tables keyed on sample IDs (`0` runtime branches on any `case_id`, `ad_id`, or `scope_id`). Only benign docstrings/comments/CLI demo defaults matched regex scan:
  - `code/agent/synthesizer.py:863` (comment only: `# 8. Video segment engagement comparison (e.g. case_34)`)
  - `code/analysis/allocator.py:149,184` (comments documenting general discrete bundle string pattern)
  - `code/tools/creative.py:724-725` (CLI standalone demo default arguments in `main()`)
  - `code/evaluation/run_eval.py:1288` (`vid_ad = next(..., "ad_13")` fallback inside `run_negative_tests`)
  - `code/analysis/demo.py` & `code/tools/demo.py` (standalone developer demo scripts, never imported by runtime pipeline)

---

## 1(b). Evaluator Independence (`code/evaluation/run_eval.py`)

Verified via AST parsing that `code/evaluation/run_eval.py` shares **0 imports** with `code/db.py`, `code/analysis/`, `code/tools/`, `code/agent/`, `code/llm/`, `code/verify/`, `code/config.py`, or `code/run.py`, and does not read `code/cache/media_catalog.json`.

Actual imports in `code/evaluation/run_eval.py`:
- Standard library: `argparse`, `collections (Counter, defaultdict)`, `contextlib (closing)`, `csv`, `dataclasses (dataclass, field)`, `datetime (date, timedelta)`, `itertools`, `json`, `math`, `pathlib (Path)`, `re`, `sqlite3`, `sys`, `typing (Any)`.
- Third-party: `cv2` (real image/video disk verification), `scipy.optimize (linprog)` (independent LP optimality oracle).

All primary metrics (`confirmed`, `partial_window`, `pending`, `unavailable`), pooled numerator/denominator secondary metrics (including `window_days` maturity & auxiliary `live_mode_misrouting_rate == 0`), eligibility, caps, `as_of` cutoffs, raw AB arm comparisons (`_independent_ab_reconstruct`), test budgets/deadlines, disk media decoding, and continuous LP / indivisible optimality (`_independent_optimal_check`) are recomputed independently from raw read-only SQLite tables (`?mode=ro`). Enforced automatically in CI by `test_10g_evaluator_negative_tests_and_independence`.

---

## 1(c). Gold Comparison Tolerances (`compare_with_sample_gold`)

- **Before hardening:** Lenient comparison checked only status lists on `comparisons_json` and mere boolean non-emptiness on `creative_recommendations_json`, missing proposed-test math/controls and video timestamp/target alignment.
- **After tightening:**
  - `allocations_json` & `unallocated_budget_usd`: Exact set equality on `(ad_variant_id, scope_id, float(allocation_usd))` and `|diff(unallocated)| < 1e-4`.
  - `decision_metrics_json`: Exact tuple match per `(scope_id, ad_variant_id)` on `(primary.status, primary.value, secondary.status, secondary.meets_limit)`.
  - `comparisons_json`: Exact sorted `status` match, exact `comparison_id` set on analyzed tests, both arms named in `finding`, exact match on `estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline` for proposed tests, non-empty `varied` and `decision_rule`, plus `"audience"`, `"placement"`, and `"offer"` required inside `held_fixed`.
  - `creative_recommendations_json`: Exact presence parity, `ad_variant_id` match, non-empty `element` and `reference`, concrete `proposed_change` (`>= 15` chars), and overlapping `MM:SS-MM:SS` video timestamp range whenever gold cites one.
  - `evidence_refs_json`: `source_id` recall against gold (`1.0000` mean / `1.0000` min observed on sample runs).

---

## 1(d). Hold-Out Ablation Test (10 Sample Cases)

Tested 10 diverse sample cases (`case_01`, `case_02`, `case_08`, `case_11`, `case_13`, `case_30`, `case_32`, `case_33`, `case_34`, `case_35`) with tuned request-classification triggers temporarily disabled vs restored:

| Metric | Ablated (Heuristic Triggers Disabled) | Restored (Full Rules) |
| --- | ---: | ---: |
| Allocations & unallocated match | **10 / 10** (100%) | **10 / 10** (100%) |
| Decision metrics match | **10 / 10** (100%) | **10 / 10** (100%) |
| Comparisons status match | **5 / 10** (50%) | **10 / 10** (100%) |
| Creative rec presence match | **6 / 10** (60%) | **10 / 10** (100%) |

Finding: Quantitative optimizer & SQLite metrics are completely rule-independent (`10/10`), while intent routing determines whether optional creative/proposed-test artifacts are emitted — addressed further by passing the compact evidence table + real multimodal visual observations to Gemini LLM drafting (`STEP 2`).

---

## 1(e). Output Diversity Across 500 Scored Cases

- **Before Phase 10B overhaul:** Generic template reuse dominated prose (`354/500 = 70.8%` identical rationale skeletons; `90.3%` identical `creative_recommendations.proposed_change` wording).
- **After Phase 10B overhaul (pre-LLM deterministic baseline on 500 cases):**
  - `rationale`: **500 / 500** distinct strings, **385** distinct structural skeletons after stripping IDs/dates/numbers (top repeated skeleton = `5/500` = `1.0%`).
  - `creative_recommendations_json`: **127 / 166** distinct `proposed_change` strings (**113** distinct structural skeletons; top repeated skeleton = `6/166` = `3.6%`).
  - Final LLM-drafted run diversity is re-measured and reported in STEP 4.

---

## 1(f). Hand-Verification of 5 Random Non-Sample Cases from Raw SQLite

Sampled cleanly via fixed PRNG `random.Random(202612)` across `dataset/marketing_requests.csv`:

1. **`case_142`** (`cost_per_outcome`, budget `$160`, `as_of=2026-05-09`, limit `featured_bar_substitution_rate <= 10%`):
   - SQLite `case_scopes`: `scope_1135` (`elig=0`) & `scope_1137` (`elig=0`) excluded despite 480 Midwest outcomes; `scope_1136` (`Northeast`, `elig=1`, `cap=$160`) eligible.
   - Deliveries <= cutoff: `delivery_2036` (`ad_127`, spend `$1563.3`, outcome `outcome-report_4279` count `330`, sec `secondary-report_2095` `45/555`), `delivery_2037` (`ad_128`, spend `$1563.3`, outcome `270`, sec `75/960`).
   - Arithmetic: `ad_127` CPO = `$1563.3 / 330 = $4.7373 -> $4.74`, sec = `45/555 = 8.11% <= 10%`; `ad_128` CPO = `$1563.3 / 270 = $5.79`, sec = `75/960 = 7.81% <= 10%`.
   - Decision matches `output.csv`: `$160` -> `(scope_1136, ad_127)`, unallocated `$0`.

2. **`case_224`** (`cost_per_outcome`, budget `$130`, `as_of=2026-10-14`, limit `seven_day_uninstall_rate <= 10%`):
   - `scope_1398` (`Colorado`, `elig=1`, uncapped): `ad_99` (`$880.64 / 224 = $3.93`, sec `48/320 = 15.0% > 10%` -> **rejected** by secondary limit); `ad_97` (`$880.64 / 160 = $5.504 -> $5.50`, sec `24/312 = 7.69% <= 10%`), latest limit `ad-limit_522` (effective `2026-10-13 <= 2026-10-14`, superseding `$60` `ad-limit_521`) caps `ad_97` at `$45`.
   - `scope_1399` (`Texas`, `elig=1`, `cap=$110`): `ad_98` (`$880.64 / 104 = $8.47`, sec `35/518 = 6.76%`), `ad-limit_523` caps `ad_98` at `$75`.
   - Decision matches `output.csv`: `$45` to `(scope_1398, ad_97)` + `$75` to `(scope_1399, ad_98)`, leaving `$130 - $120 = $10` unallocated.

3. **`case_534`** (`cost_per_outcome`, budget `$120`, `as_of=2026-08-29`, limit `first_sandbox_publish_failure_rate <= 10%`):
   - `scope_1330` & `scope_1332` (`elig=0`) excluded; `scope_1331` (`Texas`, `elig=1`, `cap=$120`): `ad_131` (`$678.9 / 90 = $7.54`, sec `20/240 = 8.33%`) beats `ad_132` (`$678.9 / 70 = $9.70`, sec `20/260 = 7.69%`).
   - Decision matches `output.csv`: `$120` -> `(scope_1331, ad_131)`, unallocated `$0`.

4. **`case_238`** (`cost_per_outcome`, budget `$130`, `as_of=2026-10-14`, limit `seven_day_uninstall_rate <= 10%`):
   - `scope_444` (`Colorado`, `elig=1`, `cap=$130`): `delivery_989` (`ad_97`) has interim `None` report `outcome-report_2034` (`2026-10-11`) superseded by reconciled `outcome-report_2035` (`2026-10-13`, count `20`), CPO = `$120.13 / 20 = $6.01`, sec `5/69 = 7.25% <= 10%`; `ad_98` CPO = `$120.13 / 11 = $10.92`, sec `7/88 = 7.95%`.
   - Decision matches `output.csv`: `$130` -> `(scope_444, ad_97)`, unallocated `$0`.

5. **`case_529`** (`cost_per_outcome`, budget `$125`, `as_of=2026-09-24`, limit `eligible_air_monarch_iv_return_rate <= 10%`):
   - `scope_994` (`California`, `cap=$62`): `ad_93` (`$637 / 200 = $3.19`, sec `69/920 = 7.50%`) beats `ad_92` (`$637 / 140 = $4.55`, sec `30/450 = 6.67%`) -> fills `$62` cap.
   - `scope_995` (`New York`, `cap=$35`): `ad_93` (`$676.8 / 110 = $6.15`, sec `10/210 = 4.76%`) -> fills `$35` cap.
   - Decision matches `output.csv`: `$62` to `(scope_994, ad_93)` + `$35` to `(scope_995, ad_93)`, leaving `$125 - $97 = $28` unallocated.
