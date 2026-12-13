# Dataset Schema (`docs/SCHEMA.md`)

Introspected directly from all 8 `.sqlite` databases, `dataset/campaign_briefs/`, `dataset/media/`, and the dataset CSVs. No SQLite table declares explicit `FOREIGN KEY` constraints (`PRAGMA foreign_key_list` returns `[]` for every table), so all relational keys below are verified empirically against actual values.

## Inspection Queries Run

```sql
SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name;
PRAGMA table_info("<table>");
PRAGMA foreign_key_list("<table>");
SELECT COUNT(*) FROM "<table>";
SELECT * FROM "<table>" LIMIT 3;
```

---

## 1. `dataset/ads.sqlite`

### Table: `ads` (221 rows)

```sql
CREATE TABLE "ads" (
    ad_id TEXT PRIMARY KEY NOT NULL,
    campaign_id TEXT NOT NULL,
    ad_copy TEXT,
    cta TEXT,
    media_path TEXT NOT NULL DEFAULT '',
    ad_source TEXT NOT NULL CHECK (ad_source IN ('campaign','peer')),
    brand TEXT NOT NULL,
    UNIQUE (campaign_id, ad_id)
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `ad_id` | `TEXT` | 1 | — | 1 | Unique ad identifier (`ad_01`, ...) |
| 1 | `campaign_id` | `TEXT` | 1 | — | 0 | Links to `campaign_briefs/*.md` (`campaign_01`..`campaign_30`, 30 distinct) |
| 2 | `ad_copy` | `TEXT` | 0 | — | 0 | Ad caption/body text (English, Telugu, Marathi, Spanish) |
| 3 | `cta` | `TEXT` | 0 | — | 0 | Button / call-to-action label (nullable/empty on some ads) |
| 4 | `media_path` | `TEXT` | 1 | `''` | 0 | Relative path(s) under `dataset/` (`''` for 8 text-only ads; `\n`-separated for 6 multi-image galleries) |
| 5 | `ad_source` | `TEXT` | 1 | — | 0 | `'campaign'` (207 rows) or `'peer'` (14 rows) |
| 6 | `brand` | `TEXT` | 1 | — | 0 | Advertiser or competitor brand name |

**Sample rows (3):**
1. `{"ad_id": "ad_28", "campaign_id": "campaign_06", "ad_copy": "Bring four eligible phones and see whether your household qualifies for the advertised AT&T unlimited plan. Review the terms before transferring your numbers.", "cta": "Shop Now", "media_path": "media/att/bring-your-phone-still-1448495016928983.jpg", "ad_source": "campaign", "brand": "AT&T"}`
2. `{"ad_id": "ad_52", "campaign_id": "campaign_11", "ad_copy": "Discover the Calico Critters Red Roof Cozy Cottage—your new home-sweet-home in Calico Village! 🏡✨", "cta": "Shop now", "media_path": "media/barnes-and-noble/calico-critters-cozy-cottage-1540755104503237.mp4", "ad_source": "campaign", "brand": "Barnes & Noble"}`
3. `{"ad_id": "ad_121", "campaign_id": "campaign_25", "ad_copy": "Long distance sisters = saying yes to any excuse to be together 🥹 Grateful she’s always down for the adventure!!", "cta": "Shop now", "media_path": "media/jbl/soundgear-sisters-getaway-1148597707925628.mp4", "ad_source": "campaign", "brand": "JBL"}`

---

## 2. `dataset/case_scopes.sqlite`

### Table: `case_scopes` (1,239 rows)

```sql
CREATE TABLE case_scopes (
    scope_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT,
    country TEXT NOT NULL,
    region TEXT,
    audience TEXT NOT NULL,
    platform TEXT NOT NULL,
    channel TEXT NOT NULL,
    device TEXT,
    os TEXT,
    language TEXT,
    age_band TEXT,
    eligible INTEGER CHECK (eligible IN (0,1)),
    max_spend_usd REAL CHECK (max_spend_usd >= 0),
    CHECK (case_id IS NOT NULL AND eligible IS NOT NULL
        OR case_id IS NULL AND eligible IS NULL AND max_spend_usd IS NULL)
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `scope_id` | `TEXT` | 1 | — | 1 | Unique scope identifier |
| 1 | `case_id` | `TEXT` | 0 | — | 0 | Request ID (`NULL` on all 45 peer scopes; 537 distinct non-null IDs = 37 sample + 500 scored) |
| 2 | `country` | `TEXT` | 1 | — | 0 | Country code |
| 3 | `region` | `TEXT` | 0 | — | 0 | City/state/region label |
| 4 | `audience` | `TEXT` | 1 | — | 0 | Audience definition (may encode language preference, e.g. Marathi/Spanish/Telugu) |
| 5 | `platform` | `TEXT` | 1 | — | 0 | Platform name |
| 6 | `channel` | `TEXT` | 1 | — | 0 | Placement channel |
| 7 | `device` | `TEXT` | 0 | — | 0 | Device type |
| 8 | `os` | `TEXT` | 0 | — | 0 | OS |
| 9 | `language` | `TEXT` | 0 | — | 0 | Locale tag (e.g. `ko-KR`, `en-US`) |
| 10 | `age_band` | `TEXT` | 0 | — | 0 | Age targeting |
| 11 | `eligible` | `INTEGER` | 0 | — | 0 | `1` (726 rows), `0` (468 rows), or `NULL` (45 peer rows) |
| 12 | `max_spend_usd` | `REAL` | 0 | — | 0 | Per-scope spend cap (`0.0` on 29 eligible rows; `NULL` = uncapped on 80 eligible rows) |

**Sample rows (3):**
1. `{"scope_id": "scope_01", "case_id": "case_10", "country": "KR", "region": "Seoul", "audience": "working professionals considering a foldable phone", "platform": "Facebook", "channel": "facebook_feed", "device": "mobile", "os": "iOS", "language": "ko-KR", "age_band": "25–44", "eligible": 0, "max_spend_usd": null}`
2. `{"scope_id": "scope_02", "case_id": "case_06", "country": "US", "region": "United States", "audience": "platform engineering leads", "platform": "Facebook", "channel": "facebook_feed", "device": "mobile", "os": "iOS", "language": "en-US", "age_band": "18+", "eligible": 1, "max_spend_usd": 74.0}`
3. `{"scope_id": "scope_03", "case_id": "case_30", "country": "SG", "region": "Singapore", "audience": "internal developer-tooling and platform engineering teams", "platform": "Facebook", "channel": "facebook_feed", "device": "desktop", "os": "web", "language": "en-SG", "age_band": "25–49", "eligible": 0, "max_spend_usd": null}`

---

## 3. `dataset/ad_limits.sqlite`

### Table: `ad_limits` (792 rows)

```sql
CREATE TABLE ad_limits (
    limit_id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL,
    ad_id TEXT NOT NULL,
    max_spend_usd REAL CHECK (max_spend_usd >= 0),
    remaining_capacity INTEGER CHECK (remaining_capacity >= 0),
    effective_on TEXT NOT NULL,
    reported_on TEXT NOT NULL,
    reason TEXT NOT NULL,
    CHECK (max_spend_usd IS NOT NULL OR remaining_capacity IS NOT NULL)
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `limit_id` | `TEXT` | 1 | — | 1 | Limit record ID (`ad-limit_01`, ...) |
| 1 | `scope_id` | `TEXT` | 1 | — | 0 | FK -> `case_scopes.scope_id` |
| 2 | `ad_id` | `TEXT` | 1 | — | 0 | FK -> `ads.ad_id` |
| 3 | `max_spend_usd` | `REAL` | 0 | — | 0 | Ad-specific spend ceiling (non-null in all 792 rows) |
| 4 | `remaining_capacity` | `INTEGER` | 0 | — | 0 | Non-null in 18 rows (`12` once, `0` seventeen times) |
| 5 | `effective_on` | `TEXT` | 1 | — | 0 | ISO date when limit takes effect (`effective_on > reported_on` on 68 rows) |
| 6 | `reported_on` | `TEXT` | 1 | — | 0 | ISO date when limit row was published |
| 7 | `reason` | `TEXT` | 1 | — | 0 | Free text carrying clearances, creative/crop rules, test quotes, indivisible block prices, or contribution terms |

**Sample rows (3):**
1. `{"limit_id": "ad-limit_01", "scope_id": "scope_110", "ad_id": "ad_12", "max_spend_usd": 55.0, "remaining_capacity": 12, "effective_on": "2026-06-05", "reported_on": "2026-06-05", "reason": "Boston operations cleared up to $55 of additional spend for this placement and variant."}`
2. `{"limit_id": "ad-limit_02", "scope_id": "scope_114", "ad_id": "ad_71", "max_spend_usd": 0.0, "remaining_capacity": null, "effective_on": "2026-05-10", "reported_on": "2026-05-10", "reason": "The creative names the other market's parlour."}`
3. `{"limit_id": "ad-limit_03", "scope_id": "scope_114", "ad_id": "ad_74", "max_spend_usd": 0.0, "remaining_capacity": null, "effective_on": "2026-05-10", "reported_on": "2026-05-10", "reason": "The creative names the other market's parlour."}`

Note: 194 `(scope_id, ad_id)` pairs have multiple `ad_limits` rows across dates (`reported_on` / `effective_on`).

---

## 4. `dataset/delivery_report.sqlite`

### Table: `delivery_report` (2,155 rows)

```sql
CREATE TABLE delivery_report (
    delivery_id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL,
    delivery_date TEXT NOT NULL,
    impressions INTEGER NOT NULL CHECK (impressions >= 0),
    clicks INTEGER NOT NULL CHECK (clicks >= 0),
    interactions INTEGER CHECK (interactions >= 0),
    video_starts INTEGER CHECK (video_starts >= 0),
    spend_usd REAL NOT NULL CHECK (spend_usd >= 0),
    ad_id TEXT NOT NULL
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `delivery_id` | `TEXT` | 1 | — | 1 | Delivery segment ID |
| 1 | `scope_id` | `TEXT` | 1 | — | 0 | FK -> `case_scopes.scope_id` |
| 2 | `delivery_date` | `TEXT` | 1 | — | 0 | ISO date `YYYY-MM-DD` |
| 3 | `impressions` | `INTEGER` | 1 | — | 0 | Impression count |
| 4 | `clicks` | `INTEGER` | 1 | — | 0 | Click count |
| 5 | `interactions` | `INTEGER` | 0 | — | 0 | Interaction count |
| 6 | `video_starts` | `INTEGER` | 0 | — | 0 | Video start count (`NULL` for non-video ads) |
| 7 | `spend_usd` | `REAL` | 1 | — | 0 | Historical ad spend in USD |
| 8 | `ad_id` | `TEXT` | 1 | — | 0 | FK -> `ads.ad_id` |

**Sample rows (3):**
1. `{"delivery_id": "delivery_01", "scope_id": "scope_110", "delivery_date": "2026-05-26", "impressions": 6400, "clicks": 168, "interactions": 245, "video_starts": 1040, "spend_usd": 72.0, "ad_id": "ad_13"}`
2. `{"delivery_id": "delivery_02", "scope_id": "scope_110", "delivery_date": "2026-05-26", "impressions": 6400, "clicks": 132, "interactions": 164, "video_starts": null, "spend_usd": 72.0, "ad_id": "ad_12"}`
3. `{"delivery_id": "delivery_03", "scope_id": "scope_29", "delivery_date": "2026-05-27", "impressions": 7550, "clicks": 193, "interactions": 271, "video_starts": 1180, "spend_usd": 90.0, "ad_id": "ad_13"}`

Note: 45 deliveries join to the 14 `ad_source = 'peer'` ads; all 45 join to `case_scopes` rows with `case_id IS NULL` and `eligible IS NULL`.

---

## 5. `dataset/outcome_reports.sqlite`

### Table: `outcome_reports` (4,571 rows)

```sql
CREATE TABLE outcome_reports (
    report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL,
    event TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('funnel','outcome')),
    count INTEGER CHECK (count >= 0),
    reported_on TEXT NOT NULL,
    settles_on TEXT,
    measurement_definition TEXT,
    CHECK (settles_on IS NULL OR (count IS NULL AND settles_on >= reported_on)),
    UNIQUE (delivery_id,event,reported_on)
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `report_id` | `TEXT` | 1 | — | 1 | Report ID |
| 1 | `delivery_id` | `TEXT` | 1 | — | 0 | FK -> `delivery_report.delivery_id` |
| 2 | `event` | `TEXT` | 1 | — | 0 | Event name (compare to `success_event` in requests CSV) |
| 3 | `stage` | `TEXT` | 1 | — | 0 | `'funnel'` (2,289 rows) or `'outcome'` (2,282 rows) |
| 4 | `count` | `INTEGER` | 0 | — | 0 | `NULL` on 62 pending rows; `0` on 20 settled outcome rows |
| 5 | `reported_on` | `TEXT` | 1 | — | 0 | ISO publication date |
| 6 | `settles_on` | `TEXT` | 0 | — | 0 | Expected settlement date when `count IS NULL` (62 rows) |
| 7 | `measurement_definition` | `TEXT` | 0 | — | 0 | Methodological notes (166 distinct non-null values; includes replacement signed reconciliations, partial exports, and `"Operational dashboard export..."` rows) |

**Sample rows (3):**
1. `{"report_id": "outcome-report_01", "delivery_id": "delivery_01", "event": "attributed_new_install", "stage": "funnel", "count": 25, "reported_on": "2026-05-29", "settles_on": null, "measurement_definition": null}`
2. `{"report_id": "outcome-report_02", "delivery_id": "delivery_01", "event": "first_fulfilled_attributed_app_order", "stage": "outcome", "count": 12, "reported_on": "2026-05-29", "settles_on": null, "measurement_definition": null}`
3. `{"report_id": "outcome-report_03", "delivery_id": "delivery_02", "event": "attributed_new_install", "stage": "funnel", "count": 25, "reported_on": "2026-05-29", "settles_on": null, "measurement_definition": null}`

Note: 167 `(delivery_id, event)` pairs have multiple snapshots across `reported_on` dates.

---

## 6. `dataset/secondary_reports.sqlite`

### Table: `secondary_reports` (2,193 rows)

```sql
CREATE TABLE secondary_reports (
    report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    numerator INTEGER CHECK (numerator BETWEEN 0 AND denominator),
    denominator INTEGER CHECK (denominator >= 0),
    window_days INTEGER NOT NULL CHECK (window_days >= 0),
    reported_on TEXT NOT NULL,
    settles_on TEXT,
    CHECK (numerator IS NULL OR denominator IS NOT NULL),
    CHECK (settles_on IS NULL OR (numerator IS NULL AND settles_on >= reported_on)),
    UNIQUE (delivery_id,metric,reported_on)
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `report_id` | `TEXT` | 1 | — | 1 | Report ID |
| 1 | `delivery_id` | `TEXT` | 1 | — | 0 | FK -> `delivery_report.delivery_id` |
| 2 | `metric` | `TEXT` | 1 | — | 0 | Metric name (e.g. `seven_day_uninstall_rate`) |
| 3 | `numerator` | `INTEGER` | 0 | — | 0 | `NULL` on 77 pending rows |
| 4 | `denominator` | `INTEGER` | 0 | — | 0 | Cohort denominator (`0` in 0 rows) |
| 5 | `window_days` | `INTEGER` | 1 | — | 0 | Review window length (`2`..`8` days; `3`=1,660 rows, `7`=502 rows) |
| 6 | `reported_on` | `TEXT` | 1 | — | 0 | ISO publication date |
| 7 | `settles_on` | `TEXT` | 0 | — | 0 | Expected settlement date when `numerator IS NULL` (77 rows) |

**Sample rows (3):**
1. `{"report_id": "secondary-report_01", "delivery_id": "delivery_01", "metric": "seven_day_uninstall_rate", "numerator": 3, "denominator": 25, "window_days": 7, "reported_on": "2026-06-03", "settles_on": null}`
2. `{"report_id": "secondary-report_02", "delivery_id": "delivery_02", "metric": "seven_day_uninstall_rate", "numerator": 1, "denominator": 25, "window_days": 7, "reported_on": "2026-06-03", "settles_on": null}`
3. `{"report_id": "secondary-report_03", "delivery_id": "delivery_03", "metric": "seven_day_uninstall_rate", "numerator": 1, "denominator": 30, "window_days": 7, "reported_on": "2026-06-04", "settles_on": null}`

Note: 76 `(delivery_id, metric)` pairs have multiple reports across `reported_on` dates (including cases where a pending snapshot sits between two settled snapshots, or a later snapshot updates numerator).

---

## 7. `dataset/ab_tests.sqlite`

### Table: `ab_tests` (210 rows, 98 distinct `comparison_id` values)

```sql
CREATE TABLE "ab_tests" (
    comparison_id TEXT NOT NULL,
    arm_id TEXT NOT NULL,
    delivery_id TEXT NOT NULL,
    assignment_method TEXT NOT NULL,
    changed_element TEXT NOT NULL,
    held_fixed TEXT NOT NULL,
    reported_on TEXT NOT NULL,
    PRIMARY KEY (comparison_id,arm_id,delivery_id)
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `comparison_id` | `TEXT` | 1 | — | 1 | Experiment identifier (`ab-test_01`, ...) |
| 1 | `arm_id` | `TEXT` | 1 | — | 2 | Arm identifier (`arm_01`, `arm_02`) |
| 2 | `delivery_id` | `TEXT` | 1 | — | 3 | FK -> `delivery_report.delivery_id` (an arm can span multiple deliveries; 14 comparisons have >2 rows) |
| 3 | `assignment_method` | `TEXT` | 1 | — | 0 | Randomization/roster audit narrative (includes clean deduplicated pooling vs. unlinked/overlapping/expanded contamination notes) |
| 4 | `changed_element` | `TEXT` | 1 | — | 0 | Description of what varied across arms (may reflect 1 change or multiple confounded changes) |
| 5 | `held_fixed` | `TEXT` | 1 | — | 0 | Description of fixed dimensions (audience, placement, offer, CTA, spend, etc.) |
| 6 | `reported_on` | `TEXT` | 1 | — | 0 | ISO publication date |

**Sample rows (3):**
1. `{"comparison_id": "ab-test_01", "arm_id": "arm_01", "delivery_id": "delivery_01", "assignment_method": "Arm A drew its control group at random from “new eligible iPhone customers”. Starbucks ran this ad in Boston on 2026-05-26.", "changed_element": "This is the Starbucks control in Boston. The caption opens with “On a tight break? Order in the Starbucks app and choose a pickup time at a participating store.” The button reads “Install Now”. Arm B contains the change. The attachment changed from video to text only.", "held_fixed": "Both arms shared copy, CTA label, offer, audience, placement, delivery dates, and total arm spend. The Starbucks control ran on Facebook feed in Boston on 2026-05-26.", "reported_on": "2026-06-03"}`
2. `{"comparison_id": "ab-test_01", "arm_id": "arm_02", "delivery_id": "delivery_02", "assignment_method": "Arm B received a randomized share of “new eligible iPhone customers”. Starbucks ran this ad in Boston on 2026-05-26.", "changed_element": "This is the Starbucks treatment in Boston. The caption opens with “On a tight break? Order in the Starbucks app and choose a pickup time at a participating store.” The button reads “Install Now”. The attachment changed from video to text only.", "held_fixed": "Both arms shared copy, CTA label, offer, audience, placement, delivery dates, and total arm spend. The Starbucks treatment ran on Facebook feed in Boston on 2026-05-26.", "reported_on": "2026-06-03"}`
3. `{"comparison_id": "ab-test_32", "arm_id": "arm_01", "delivery_id": "delivery_517", "assignment_method": "Arm A drew its control group at random from “adults in participating shops’ pickup areas”. CHAGEE ran this ad in Los Angeles on 2026-07-02.", "changed_element": "This is the CHAGEE control in Los Angeles. The caption opens with “Which tiramisu tea are you picking up? Choose Da Hong Pao oolong or matcha at a participating CHAGEE…” The ad has no CTA label. Arm B contains the change. The product image changed in both cup composition and featured flavor.", "held_fixed": "Both arms shared audience, placement, caption, and total arm spend. The CHAGEE control ran on Facebook feed in Los Angeles on 2026-07-02.", "reported_on": "2026-07-12"}`

---

## 8. `dataset/video_segment_metrics.sqlite`

### Table: `video_segment_metrics` (594 rows)

```sql
CREATE TABLE video_segment_metrics (
    segment_report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL,
    segment_start_ms INTEGER NOT NULL CHECK (segment_start_ms >= 0),
    segment_end_ms INTEGER NOT NULL CHECK (segment_end_ms > segment_start_ms),
    playbacks_at_start INTEGER NOT NULL CHECK (playbacks_at_start >= 0),
    playbacks_at_end INTEGER NOT NULL CHECK (playbacks_at_end BETWEEN 0 AND playbacks_at_start),
    cta_clicks INTEGER CHECK (cta_clicks >= 0),
    reported_on TEXT NOT NULL
)
```

| cid | Column | Type | Not Null | Default | PK | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `segment_report_id` | `TEXT` | 1 | — | 1 | Video segment report ID |
| 1 | `delivery_id` | `TEXT` | 1 | — | 0 | FK -> `delivery_report.delivery_id` |
| 2 | `segment_start_ms` | `INTEGER` | 1 | — | 0 | Start offset in ms from start of linked original video |
| 3 | `segment_end_ms` | `INTEGER` | 1 | — | 0 | End offset in ms |
| 4 | `playbacks_at_start` | `INTEGER` | 1 | — | 0 | Playback count entering the window |
| 5 | `playbacks_at_end` | `INTEGER` | 1 | — | 0 | Playback count reaching the end of the window |
| 6 | `cta_clicks` | `INTEGER` | 0 | — | 0 | CTA clicks observed during this window |
| 7 | `reported_on` | `TEXT` | 1 | — | 0 | ISO publication date |

**Sample rows (3):**
1. `{"segment_report_id": "video-segment_01", "delivery_id": "delivery_03", "segment_start_ms": 0, "segment_end_ms": 3000, "playbacks_at_start": 1180, "playbacks_at_end": 690, "cta_clicks": 14, "reported_on": "2026-05-28"}`
2. `{"segment_report_id": "video-segment_02", "delivery_id": "delivery_03", "segment_start_ms": 3000, "segment_end_ms": 4000, "playbacks_at_start": 690, "playbacks_at_end": 580, "cta_clicks": 36, "reported_on": "2026-05-28"}`
3. `{"segment_report_id": "video-segment_03", "delivery_id": "delivery_45", "segment_start_ms": 0, "segment_end_ms": 3100, "playbacks_at_start": 567, "playbacks_at_end": 390, "cta_clicks": 10, "reported_on": "2026-05-17"}`

---

## Inferred Foreign Keys & Join Graph

Verified with `0` orphan keys across every relationship:

- `marketing_requests.csv` / `sample_marketing_requests.csv`:
  - `case_id` -> `case_scopes.case_id` (37/37 sample `case_id`s and 500/500 scored `case_id`s present; 0 overlap; 0 extra `case_id`s).
  - `campaign_id` -> `campaign_briefs/*.md` (`Campaign ID` metadata) and `ads.campaign_id` (30 campaigns).
- `case_scopes.scope_id` <- `delivery_report.scope_id` (0 orphans), `ad_limits.scope_id` (0 orphans).
- `ads.ad_id` <- `delivery_report.ad_id` (0 orphans), `ad_limits.ad_id` (0 orphans).
- `ads.ad_source` (`'campaign'` vs `'peer'`): separates client ads (`207` rows) from competitor peer ads (`14` rows). All `45` deliveries using peer ads point to `45` `case_scopes` rows where `case_id IS NULL` and `eligible IS NULL`.
- `delivery_report.delivery_id` <- `outcome_reports.delivery_id` (0 orphans), `secondary_reports.delivery_id` (0 orphans), `ab_tests.delivery_id` (0 orphans), `video_segment_metrics.delivery_id` (0 orphans).

```text
requests CSV (case_id, campaign_id)
  ├── campaign_id ──> campaign_briefs/*.md & ads(ad_id, campaign_id, ad_source, media_path)
  └── case_id     ──> case_scopes(scope_id, case_id, eligible, max_spend_usd)
                        ├── ad_limits(limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity, effective_on, reported_on)
                        └── delivery_report(delivery_id, scope_id, ad_id, delivery_date, spend_usd, ...)
                              ├── outcome_reports(report_id, delivery_id, event, stage, count, reported_on, settles_on, measurement_definition)
                              ├── secondary_reports(report_id, delivery_id, metric, numerator, denominator, window_days, reported_on, settles_on)
                              ├── ab_tests(comparison_id, arm_id, delivery_id, assignment_method, changed_element, held_fixed, reported_on)
                              └── video_segment_metrics(segment_report_id, delivery_id, segment_start_ms, segment_end_ms, ...)
```

## Non-SQLite Dataset Files

- `dataset/marketing_requests.csv`: 500 scored requests (`case_id,campaign_id,question,as_of,decision_deadline,budget_usd,objective,success_event,outcome_value_usd,incentive_cost_usd,secondary_metric,secondary_operator,secondary_limit_pct`).
- `dataset/sample_marketing_requests.csv`: 37 development sample requests with identical columns.
- `dataset/sample_output.csv`: 37 worked plans with the 8 output columns.
- `dataset/output.csv`: Blank header template for submission.
- `dataset/output_json.md`: Official field specification and examples for JSON cells.
- `dataset/campaign_briefs/*.md`: 30 Markdown campaign brief documents (`amazon.md` .. `target.md`).
- `dataset/media/`: Creative image (`.jpg`) and video (`.mp4`) files referenced by `ads.media_path`.
