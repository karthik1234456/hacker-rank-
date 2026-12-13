# Open Questions & Ambiguities (`docs/OPEN_QUESTIONS.md`)

Documented directly from Phase 0 inspection of `dataset/*.sqlite`, `dataset/campaign_briefs/*.md`, `dataset/sample_output.csv`, and `dataset/marketing_requests.csv`.

1. **Multiple `ad_limits` rows & `effective_on > reported_on` (194 multi-row pairs; 68 rows with `effective_on > reported_on`):**
   - `ad_limits` has both `reported_on` and `effective_on`. For example, `ad-limit_139` (`reported_on='2026-10-07'`, `effective_on='2026-10-11'`), and `case_50` has limits on `2026-01-22` (`$91`), `2026-01-26` (`$47`), and `2026-01-28` (`$42`, after `as_of='2026-01-27'`).
   - *Rule to verify/enforce:* Only limits where BOTH `reported_on <= as_of` AND `effective_on <= as_of` are active at decision time (`as_of`), taking the latest active record. Need to confirm tie-breaking when two limits share `effective_on` / `reported_on` (e.g., `limit_id` ordering vs prose-only test quote updates like `ad-limit_698`).

2. **`ad_limits.remaining_capacity` vs. `max_spend_usd` (18 non-null rows):**
   - 17 of 18 non-null `remaining_capacity` rows are `0` alongside `max_spend_usd = 0.0`. The 18th is `ad-limit_01` (`scope_110`, `ad_12`, `max_spend_usd=55.0`, `remaining_capacity=12`).
   - *Question:* In `sample_output.csv` `case_01`, `ad_12` in `scope_110` receives `$55` (the full `max_spend_usd`), so `remaining_capacity=12` appears to be inventory/order slot units (not `$12` spend) and only blocks when `remaining_capacity == 0`. Confirm whether any scored case requires converting `remaining_capacity` using historical cost per outcome.

3. **`outcome_reports` multiple snapshots, replacement definitions, and decoys (167 multi-row pairs):**
   - Some deliveries have a cumulative snapshot followed by a `"Signed review replacing the cumulative snapshot..."` row (e.g., `delivery_946`: `144` on `2026-11-03` replaced by `84` on `2026-11-09`) or an `"Operational dashboard export..."` row (`case_164`, `case_323`).
   - *Question:* Should filtering exclude `"Operational dashboard export"` unconditionally (unless `question` explicitly mentions using it only for demand commentary as in `case_164`), and always take the latest remaining `stage='outcome'` report matching `success_event` with `reported_on <= as_of`? What about `measurement_definition` rows like `"Qualification review still open for this cohort."` (60 rows, all paired with `count IS NULL`)?

4. **`outcome_reports` `"partial export"` / `"incomplete"` funnel rows:**
   - 20+ funnel rows say `"Engaged sessions. The final day is a partial export..."` or `"Session denominator for this dashboard. The final day is incomplete."` (`stage='funnel'`).
   - *Question:* When comparing peer or client funnel engagement (e.g. CTR/engaged-session benchmarks in peer-benchmark questions like `case_68`, `case_72`), how should `partial_window` status be flagged in `decision_metrics_json` / `rationale`?

5. **`secondary_reports` intermediate pending snapshots & `window_days` maturity:**
   - On `delivery_947` (`case_189`, `as_of='2026-11-13'`), `secondary-report_2518` (`2026-11-09`, `85/98`) is followed by `secondary-report_2517` (`2026-11-12`, `numerator=None, settles_on='2026-11-18'`) and `secondary-report_2519` (`2026-11-18`, `85/98`). Taking the latest snapshot with `reported_on <= as_of` makes `delivery_947` `pending` at `2026-11-13`, whereas taking any earlier settled row would wrongly treat it as confirmed.
   - *Question:* Are there any `secondary_reports` rows where `numerator IS NOT NULL` and `settles_on IS NULL`, yet `as_of - delivery_date < window_days` (immature review window despite non-null numerator)? Must check across all 2,193 rows in Phase 1/2.

6. **Multiple distinct `secondary_metric` records on the same delivery (`case_76`, `case_189`, `case_429`):**
   - Some deliveries have both the CSV's `secondary_metric` AND a second audit metric in `secondary_reports` (e.g. `case_429` has `first_attempt_assigned_test_link_share >= 94%` in the CSV AND `"Require zero live-mode misroutes in the separate live-mode routing review"` in `question`, backed by `live_mode_misrouting_rate` in `secondary_reports`).
   - *Question:* When `question` states a second separate guardrail present in `secondary_reports`, both must be checked for clearance and cited in `evidence_refs_json` / `decision_metrics_json`.

7. **`net_value` valuation precedence (`outcome_value_usd` & `incentive_cost_usd`):**
   - `outcome_value_usd` appears in the CSV (36/52 `net_value` scored cases), in `question` (`case_36`, `case_44`), or per-ad inside `ad_limits.reason` (`case_59` with dated revisions `effective_on='2026-07-23'` vs `'2026-07-25'`).
   - *Question:* Confirm exact precedence (`ad_limits.reason` active at `as_of` -> `question` per-ad terms -> CSV `outcome_value_usd`) and verify whether `net_value` in `decision_metrics_json` for indivisible block quotes represents historical observed net value (`outcomes * (val - inc) - historical_spend`) or projected block net value.

8. **`ab_tests.assignment_method` contamination & multi-delivery arm pooling:**
   - 14 of 98 `comparison_id`s have `>2` rows (multi-delivery arms). Some `assignment_method` strings explicitly endorse pooling (`"independent post-flight roster reconciliation found one eligible assignment per subject across both arms"`), while others warn of contamination (`"unlinked roster"`, `"automatic audience expansion"`, `"legacy CRM household mapping"`, `"open countertop QR list"`, `"publisher check ... still open"`).
   - *Question:* Which `ab_tests` comparisons must NOT be pooled across deliveries because of `assignment_method` contamination?

9. **Rollout-level vs. per-placement secondary check & discrete fixed bundles (`case_293`):**
   - In `case_293`, standalone Seattle `ad_13` has `3/20 = 15% > 10%` uninstalls, while the question states: `"Apply the 10% secondary limit to the rollout using its combined projected uninstall and install counts"` (`(3+1)/(20+20) = 4/40 = 10%` if paired with Boston `ad_12`, vs `2/30 = 6.67%` for the bundle).
   - *Question:* Identify all fixed-bundle / rollout-level secondary-limit questions in `marketing_requests.csv` so the allocator handles combined-rollout guardrails where explicitly specified, rather than rejecting valid multi-market bundles.

10. **Test deadline vs. `decision_deadline` (`fits_deadline`):**
    - `dataset/output_json.md` says: `"Include fits_deadline only when the request gives a deadline for the test result."`
    - *Question:* Distinguish the rollout `decision_deadline` CSV column from an explicit test readout deadline in `question` (e.g., `case_50` `"by January 31"`, `case_433`/`case_459` `"by February 25"`), and verify date arithmetic (`start date is day zero` + `ceil(needed / daily)` + `review_days`).

11. **Zero-budget & peer-benchmark cases (`budget_usd = 0` or `"Set an engagement target"`):**
    - `sample_marketing_requests.csv` has 1 zero-budget case (`case_34`); `marketing_requests.csv` has 0 zero-budget cases, 57 peer-benchmark questions, and 40 `"Require at least N confirmed outcomes"` cases.
    - *Question:* In `"Require at least N confirmed outcomes"` cases (`case_43`), does the threshold apply to every ad or only `"unproven"` options lacking prior clearance/comparison? Must check `ad_limits` and `ab_tests` across all 40 cases in Phase 1/2.
