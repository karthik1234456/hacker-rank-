# Request Patterns (`docs/REQUEST_PATTERNS.md`)

Cataloged by reading 8 `dataset/campaign_briefs/*.md` files (`starbucks.md`, `att.md`, `target.md`, `ikea.md`, `cadbury.md`, `chagee.md`, `github.md`, `bose.md`), all 37 rows of `dataset/sample_marketing_requests.csv` + `dataset/sample_output.csv`, and scanning all 500 rows of `dataset/marketing_requests.csv`.

## Structural Column Signals

| Column | Distinct Values / Presence | Pattern Signaled |
| --- | --- | --- |
| `objective` | `cost_per_outcome` (34 sample / 418 scored), `net_value` (2 / 52), `max_confirmed_outcomes` (1 / 30) | Primary ranking/optimization objective |
| `outcome_value_usd` | Populated on 2 sample / 36 scored rows (sometimes omitted in CSV and provided instead in `question` or `ad_limits.reason`) | Unit gross/net value per qualifying outcome for `net_value` |
| `incentive_cost_usd` | Populated on 0 sample / 10 scored rows | Per-outcome incentive deduction in `net_value` |
| `secondary_operator` | `<=` (33 sample / 490 scored), `>=` (4 sample / 10 scored) | Ceiling (`<=`) vs. floor (`>=`) secondary guardrail |
| `budget_usd` | `> 0` (36 sample / 500 scored), `0.0` (1 sample: `case_34`) | Zero-budget diagnostic/test-only cases vs. funded rollout |
| `as_of` & `decision_deadline` | ISO dates (`YYYY-MM-DD`) | Cutoff boundary for evidence and rollout timing |

---

## Distinct Request Patterns Observed in `question` & Linked Tables

1. **Multi-Scope Budget Allocation & Cap Optimization (`cost_per_outcome`)**
   - *Signals:* `objective = cost_per_outcome`, multiple eligible scopes with `max_spend_usd` or `ad_limits.max_spend_usd`, `remaining_capacity`.
   - *Examples:* `case_02`, `case_05`, `case_06`, `case_07`, `case_26`, `case_37`, `case_49`.
   - *Behavior:* Exclude `eligible=0`, pending/failed secondary checks, zero/missing outcomes, and inactive limits; allocate greedily by lowest CPO up to scope and ad caps.

2. **Max Confirmed Outcomes & Net Value Optimization**
   - *Signals:* `objective = max_confirmed_outcomes` or `net_value`; `outcome_value_usd` / `incentive_cost_usd` in CSV, `question` (`"signed contribution terms ... $22 ... $25"`), or `ad_limits.reason` (`"Contribution is $9.20..."`).
   - *Examples:* `case_03`, `case_12`, `case_27` (sample); `case_36`, `case_44`, `case_59`, `case_245`, `case_291` (scored).

3. **Cutoff / Pending Evidence & Post-Cutoff Suppression**
   - *Signals:* `outcome_reports` / `secondary_reports` with `reported_on > as_of`, `settles_on > as_of` (`count`/`numerator IS NULL`), or `ad_limits.effective_on > as_of`. Questions mention `"pending"`, `"arrives tomorrow"`, `"one uninstall report will arrive tomorrow"`, `"what would change"`.
   - *Examples:* `case_01`, `case_04`, `case_13`, `case_19`, `case_24` (sample); `case_50`, `case_189`, `case_433` (scored).

4. **Operational Dashboard Decoy & Replacement Snapshots**
   - *Signals:* `question` mentions `"eligibility team's signed seven-day reconciliation"`, `"delivery dashboard"`, `"dashboard export marked operational"`; `outcome_reports.measurement_definition` contains `"Operational dashboard export..."` or `"Signed review replacing the cumulative snapshot..."`, plus `"Partial export"` / `"incomplete"` funnel rows.
   - *Examples:* `case_52`, `case_164`, `case_323` (scored); `delivery_1000` (`outcome-report_2059`), `delivery_850` (`outcome-report_1713`), `delivery_946` (`outcome-report_1934`).

5. **Completed A/B Comparison & Confounding / Audit Diagnostics**
   - *Signals:* `ab_tests` linked to case deliveries with `reported_on <= as_of`; `question` asks `"completed comparison"`, `"credits a single creative edit"`, `"what can we claim"`, `"reconstruct the assigned-arm readout"`, `"assignment audit"`.
   - *Sub-variants:*
     - Clean single-element test (`case_01` `ab-test_01`).
     - Confounded multi-variable test (`case_32` `ab-test_32` changed both flavor and cup count).
     - Multi-delivery pooled arm (14 comparisons with `>2` rows — e.g. `case_52` `ab-test_52`, `ab-test_107`; note `assignment_method` distinguishes clean deduplicated pooling from unlinked/expanded/overlapping contaminated refills!).
   - *Count:* 42+ scored cases explicitly reference completed tests/credits.

6. **Language Comparison**
   - *Signals:* `question` or `ab_tests` mentions `"language"`, `"Marathi"`, `"Telugu"`, `"Spanish"`, `"English body copy"`, alongside `case_scopes.audience` / `case_scopes.language` (`"Preferred language: ..."`).
   - *Count / Examples:* 6 scored cases (`case_388`, `case_455`, `case_640`..`case_643`); `ab-test_638`, `ab-test_639`.
   - *Rule:* Check BOTH ad copy language and audience language setting.

7. **Proposed A/B Test Design (With or Without Pricing & Deadlines)**
   - *Signals:* `question` contains `"propose"`, `"design a"`, `"sketch the two-arm"`, `"recommend a comparison/test"`, `"controlled test"`, `"what A/B test"`, `"follow-up"`.
   - *Sub-variants:*
     - Unpriced design (`case_01`, `case_30`, `case_32`, `case_33`, `case_34` in sample; `case_55`, `case_122`, `case_153`, `case_233`, `case_374` in scored).
     - Priced single-quote test (`case_636`, `case_637` in sample; `case_50`, `case_88`, `case_138` in scored — `"$22 for each arm"`, `"setup is $6 once"`).
     - Time-limited & multi-slot quote (`case_50`, `case_433`, `case_459` — `"Standard"` vs `"Accelerated"` slots with delivery pace, unique user minimums/caps, review days, and target readout date).

8. **Video Segment Timestamp Analysis & Opening-Cut Proposals**
   - *Signals:* `video_segment_metrics` rows linked to deliveries; `question` asks about `"timestamp"`, `"opening"`, `"later segment"`, `"CTA clicks per 100 playbacks"`, `"maximum 4-second video slot"`.
   - *Count / Examples:* 30+ scored cases; `case_01`, `case_34` (sample), `case_71`, `case_192`, `case_249`, `case_394`.

9. **Multimodal Visual / Storefront Crop / Placement Clearance Gates**
   - *Signals:* `question` says `"Placement approval requires the shipped creative to use ..."`, `"check the address visible"`, `"match the current handoff to the actual..."`, `"actual art and button"`, OR `ad_limits.reason` cites visual/copy/CTA/crop rules (e.g. `"top 76% of its height"`).
   - *Count / Examples:* 29+ scored cases explicitly in question (`case_52`, `case_61`, `case_64`, `case_75`, `case_78`, `case_162`, `case_625`, `case_638`, `case_639`) plus `ad_limits`-driven visual gates (`case_86`, `case_93`, `case_101`, `case_103`, `case_126`, `case_127`, `case_188`, `case_216`, `case_236`, `case_237`, `case_241`, `case_246`, `case_303`, `case_305`, `case_376`, `case_391`, `case_397`, `case_409`, `case_454`, `case_536`, `case_570`, `case_579`, `case_588`, `case_614`, `case_627`).

10. **New Creative Brief Request**
    - *Signals:* `question` asks to `"draft"`, `"write"`, `"create"`, or design a new creative/caption/brief (`39` scored requests matched keyword signal; `case_82`, `case_100`, `case_143`, etc.).

11. **Peer Ad / Benchmark Evaluation**
    - *Signals:* `question` mentions `"usable benchmark"`, `"engagement target"`, `"reference extract"`, `"delivery_XXXX"`, or names a peer brand (`Meesho`, `New Balance`, `Anker soundcore`, `Best Buy`, `Dunkin'`, `Ford Pro UK`, `Gong cha Vietnam`, `Google Pixel`, `Lindt`, `Square`).
    - *Count / Examples:* `57` scored requests + `case_33` sample; requires checking goal/audience/window comparability and recommending an inspired idea where asked without mixing peer metrics into client allocations.

12. **Indivisible / Fixed-Block / Bundle Bookings**
    - *Signals:* `question` states `"Book at most one complete block"`, `"No partial blocks"`, `"full-budget alternatives"`, `"three fixed booking options"`; `ad_limits.reason` gives `"Signed indivisible booking ... $150 total"`.
    - *Count / Examples:* `22` scored requests (`case_54`, `case_59`, `case_63`, `case_293`, etc.).

13. **Shared Cross-Ad Cap**
    - *Signals:* `question` specifies `"shared cap covers ad_X and ad_Y together"` with dated `"published and effective on YYYY-MM-DD"` amounts (`18` scored cases, e.g. `case_82`).

14. **Minimum Evidence Threshold (`Require at least N confirmed outcomes`)**
    - *Signals:* `question` contains `"Require at least <N> confirmed outcomes before funding an unproven option"` (`40` scored requests, e.g. `case_43`, `case_70`, `case_74`, `case_81`, `case_87`).

15. **Zero-Outcome Follow-Up & Multi-Guardrail Audits**
    - *Signals:* `"Recommend a follow-up creative test for ad_X only if the current cohort has a settled count of zero"` (`20` scored requests, e.g. `case_55`, `case_83`), or auxiliary secondary/audit checks in the question alongside the CSV guardrail (`case_76`, `case_189`, `case_429` requiring e.g. both `first_attempt_assigned_test_link_share >= 94%` AND `live_mode_misrouting_rate == 0`, or `"stress-test"` / `"cushion"` / `"largest number of late orders"` analytical questions).
