# Output Specification (`docs/OUTPUT_SPEC.md`)

Derived directly from `dataset/output.csv`, `dataset/output_json.md`, and all 37 rows of `dataset/sample_output.csv`.

## CSV Contract (`output.csv`)

- **Encoding & line endings:** UTF-8 with LF (`\n`) line endings (`SUBMISSION.md`).
- **Header (exact order):**
  ```text
  case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
  ```
- **Row cardinality:** Exactly 1 row per `case_id` in `dataset/marketing_requests.csv` (500 data rows).
- **JSON cell formatting:** Single-line compact JSON array of objects (`[]` when empty). Use JSON `null` for pending/undefined values and numeric `0` for confirmed zero counts.

---

## Per-Column Field Specification

### 1. `allocations_json`

JSON array of objects, one per funded `(ad_variant_id, scope_id)` placement.

- **Required fields:**
  - `ad_variant_id` (`string`): funded `ad_id` (must be client ad, never `ad_source = 'peer'`)
  - `scope` (`object`): `{"scope_id": "<scope_id>"}`
  - `allocation_usd` (`number`): USD funded in this placement (`> 0`)
- **Example (`dataset/output_json.md` / `sample_output.csv` `case_01`):**
  ```json
  [
    {"ad_variant_id": "ad_12", "scope": {"scope_id": "scope_110"}, "allocation_usd": 55},
    {"ad_variant_id": "ad_13", "scope": {"scope_id": "scope_29"}, "allocation_usd": 110}
  ]
  ```

### 2. `unallocated_budget_usd`

Scalar number (`number`): `budget_usd - sum(allocation_usd)`. Must be `>= 0`. Proposed A/B test costs are **not** deducted from `unallocated_budget_usd` (`PRD.md` / `problem_statement.md`).

### 3. `decision_metrics_json`

JSON array of objects, one per ad/scope candidate relevant to the decision.

- **Top-level fields (`output_json.md` + `sample_output.csv`):**
  - `ad_variant_id` (`string`)
  - `scope` (`object`): `{"scope_id": "<scope_id>"}`
  - `spend_usd` (`number`, present in 266/270 sample entries): observed historical spend
  - `qualifying_outcomes` (`integer | null`, present in 266/270 sample entries): observed qualifying outcome count
  - `primary` (`object`):
    - `name` (`string`): e.g. `"cost_per_outcome"`, `"max_confirmed_outcomes"`, `"net_value"`
    - `value` (`number | null`)
    - `unit` (`string`): `"USD"` or `"count"`
    - `status` (`string`): `"confirmed"` | `"pending"` | `"unavailable"` | `"partial_window"` | `"projected"`
  - `secondary` (`object`):
    - `name` (`string`)
    - `value` (`number | null`)
    - `unit` (`string`): `"percent"`
    - `status` (`string`): `"confirmed"` | `"pending"` | `"unavailable"` | `"partial_window"` | `"projected"`
    - `operator` (`string`): `"<="` | `">="`
    - `limit` (`number`): percentage threshold from request
    - `meets_limit` (`boolean | null`): `true`, `false`, or `null` when pending/unavailable
    - `numerator` (`integer`, optional — present in `case_636`, `case_637`)
    - `denominator` (`integer`, optional — present in `case_636`, `case_637`)
- **Example (`dataset/output_json.md`):**
  ```json
  [
    {
      "ad_variant_id": "ad_12",
      "scope": {"scope_id": "scope_110"},
      "primary": {"name": "cost_per_outcome", "value": 9, "unit": "USD", "status": "confirmed"},
      "secondary": {
        "name": "seven_day_uninstall_rate",
        "value": 4,
        "unit": "percent",
        "status": "confirmed",
        "operator": "<=",
        "limit": 10,
        "meets_limit": true
      }
    }
  ]
  ```

### 4. `creative_recommendations_json`

JSON array of objects (empty `[]` when no creative edit/keep/brief is requested or warranted).

- **Observed fields in `dataset/output_json.md` and `sample_output.csv`:**
  - `ad_variant_id` (`string | null`): base ad ID, or `null` for a brand-new creative brief with no base variant
  - `element` (`string`): part of creative to keep, edit, or make (e.g. `"video opening"`, `"primary copy"`, `"cup count"`, `"opening shot"`, `"second sentence of the copy"`)
  - `proposed_change` (`string`): actionable edit, creative brief (scene, headline/copy, CTA), or retention instruction
  - `reference` (`string`, optional; required when timestamp, image detail, or copy line matters): e.g. `"00:03–00:04"`, `"00:04–00:07.8"`, `"The winning still shows one Da Hong Pao oolong cup."`, or exact copy line
  - `reason` (`string`, optional; observed in 4/7 sample entries)
  - `source_id` (`string`, optional; observed in 4/7 sample entries, e.g. `"video-segment_02"`, `"ad_139"`)
- **Example (`sample_output.csv` `case_01` & `case_636`):**
  ```json
  [
    {
      "ad_variant_id": "ad_13",
      "element": "video opening",
      "reference": "00:03–00:04",
      "proposed_change": "Open with the phone shot and the on-screen line “Order ahead in the app.”",
      "reason": "The phone shot gives viewers a clear next step. Test it up front and measure completed orders.",
      "source_id": "video-segment_02"
    }
  ]
  ```

### 5. `comparisons_json`

JSON array of objects (`[]` when no completed or proposed A/B comparison applies).

- **Common fields (lists of strings for `arms`, `varied`, `held_fixed`):**
  - `status` (`string`): `"analyzed"` (completed test) or `"proposed"` (future test)
  - `comparison_id` (`string | null`): recorded ID (e.g. `"ab-test_01"`) for `"analyzed"`, `null` for `"proposed"`
  - `arms` (`list[string]`): arm IDs for `"analyzed"`, short arm labels for `"proposed"`
  - `varied` (`list[string]`): elements that differed
  - `held_fixed` (`list[string]`): elements held constant
- **Additional fields for `status: "analyzed"`:**
  - `finding` (`string`): primary and secondary outcomes for both arms, secondary limit pass/fail, pending status, spend & counts when needed, pooling notes, and confounding caveats
- **Additional fields for `status: "proposed"`:**
  - `decision_rule` (`string`): primary + secondary decision criterion that switches or keeps the plan
  - `estimated_cost_usd` (`number`, optional — include when request gives test prices: both arms + one-time fees)
  - `available_for_test_usd` (`number`, optional — `unallocated_budget_usd` left after rollout)
  - `fits_budget` (`boolean`, optional)
  - `fits_deadline` (`boolean`, optional — include only when request specifies a deadline/readout date for the test result, accounting for delivery + reporting time)
- **Example (`dataset/output_json.md` / `sample_output.csv` `case_01` & `case_636`):**
  ```json
  [
    {
      "status": "analyzed",
      "comparison_id": "ab-test_01",
      "arms": ["arm_01", "arm_02"],
      "varied": ["video attached versus text only"],
      "held_fixed": ["copy", "CTA", "offer", "audience", "placement", "spend"],
      "finding": "Video was cheaper at $6 per fulfilled order, but 12% uninstalls missed the 10% limit. Text passed at 4% and cost $9 per order."
    },
    {
      "status": "proposed",
      "comparison_id": null,
      "arms": ["current opening", "order ahead shown first"],
      "varied": ["opening scene"],
      "held_fixed": ["Seattle audience", "copy", "CTA", "offer", "placement"],
      "decision_rule": "Switch if the edit lowers cost per fulfilled first order and seven-day uninstalls stay at or below 10% after both arms settle."
    }
  ]
  ```

### 6. `evidence_refs_json`

JSON array of objects citing every record relied on (`case_id`, `scope_id`, `delivery_id`, `outcome-report_*`, `secondary-report_*`, `ad-limit_*`, `ab-test_*`, `video-segment_*`, `ad_*`).

- **Fields:**
  - `source_id` (`string`)
  - `detail` (`string`)
- **Example (`dataset/output_json.md`):**
  ```json
  [
    {"source_id": "secondary-report_02", "detail": "Boston text had one uninstall across 25 reviewed installs."}
  ]
  ```

### 7. `rationale`

Plain string (`string`): concise explanation tying the allocation, unallocated balance, creative/test call, and any blockers directly to the client's primary goal, secondary metric limit, and cutoff date `as_of`.
