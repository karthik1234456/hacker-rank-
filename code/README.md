# HackerRank Orchestrate December 2026 — Campaign Budget & Creative Agent

## Architecture Overview

The runnable solution lives in `code/` (`code/` sits directly on `sys.path`, without a `code/__init__.py` shadowing Python's stdlib `code` module). All database reads use strict read-only SQLite URI mode (`?mode=ro`) against `dataset/` without mutating kickoff inputs.

### Modules

- `config.py` & `llm/gemini_client.py`:
  - `GeminiConfig` (`load_gemini_config`) & `PRICING_PER_1M_USD` (ai.google.dev list rates + Free Tier tracking).
  - `GeminiClient` reads `GEMINI_API_KEY` from the runtime environment only (never persisted to files, logs, traces, or ZIPs; keys stripped via `redact_secrets`). Implements a thread-safe `SlidingWindowRateLimiter` (configurable `--rpm`), `response_json_schema` structured JSON mode enforcement, tolerant partial-batch JSON salvage (`salvage_batch_results_json` recovering complete items before retrying only missing `case_id`s), request timeout, exponential backoff + jitter (fast-failing on Free Tier `PerDay` RPD exhaustion), SHA-256 prompt+image-bytes disk cache (`cache/llm_cache.jsonl`), and per-call usage logging (`provider`, `model`, `input_tokens`, `cached_tokens`, `output_tokens`, `thoughts_tokens`, `estimated_cost_usd`) to `runs/usage.jsonl`.
- `db.py` & `tools/` (`data_tools.py`, `creative.py`):
  - `ToolBox` enforces `delivery_date <= as_of`, `reported_on <= as_of`, `effective_on <= as_of`, excludes `"Operational dashboard export"` decoys, detects immature `window_days` / `partial_window` snapshots, and checks peer comparability.
  - `inspect_creative` & `describe_creative_frames`: verifies still images/MP4 videos from disk via OpenCV, extracts keyframes covering `video_segment_metrics` windows, runs multimodal Gemini frame inspection when visual creative details could change funding or tests (`observations` with clamped `[0, duration_s]` timestamps stored in traces), and checks trafficking clearance gates (`88/88` assets covered by verified `cache/media_catalog.json` offline fallback).
- `analysis/` (`metrics.py`, `secondary.py`, `allocator.py`, `ab.py`, `test_planner.py`):
  - Deterministic source of truth for primary objectives (`cost_per_outcome`, `max_confirmed_outcomes`, `net_value`), pooled secondary guardrails, auxiliary checks, constrained divisible/indivisible/bundle optimization, A/B confounding/contamination detection, and test budget/deadline feasibility.
- `agent/` (`orchestrator.py`, `synthesizer.py`, `llm_client.py`):
  - Builds a compact verified evidence table per case (deduplicating repeated campaign/creative context via `build_batch_payload`), routes routine cases to the cheaper/faster default model (`gemini-3.1-flash-lite`) and multimodal/ambiguous cases to the stronger model (`gemini-3.5-flash-lite`), and merges drafted `creative_recommendations`, `comparisons`, and `rationale` onto locked deterministic allocations/metrics.
- `verify/verifier.py`:
  - Enforces hard constraints plus LLM guardrails (allocation immutability, cutoff compliance, asset/copy/timestamp groundness, unknown ID detection, secondary/unallocated/AB isolation contradiction checks), triggering **one single-case repair pass** on failure before falling back deterministically.
- `run.py`, `main.py`, `usage_report.py`:
  - Resumable batched runner (`run_batch`) supporting `--resume`, `--retry-fallbacks`, `--fresh`, `--rpm`, `--batch-size`, `--strong-batch-size`, `--timeout`, `--model`, `--complex-model`, and `--no-multimodal`. `main.py` generates `output.csv` and `evaluation/usage_report.md`.
- `evaluation/run_eval.py`:
  - Completely independent raw-SQLite + OpenCV + `scipy.optimize.linprog` evaluator (zero imports from `db`, `tools`, `analysis`, `agent`, `llm`, `verify`, `config`, or `run`, and does not read `cache/media_catalog.json`), producing `evaluation/evaluation.md` and `evaluation/negative_tests.md`.

## Which Parts Use the LLM vs Deterministic Code

- **100% Deterministic (LLM cannot modify):** SQLite queries, `as_of` cutoffs, funnel/primary/secondary math, caps, scope eligibility, peer exclusion, creative clearance gates, `allocations_json`, `unallocated_budget_usd`, `decision_metrics_json`, `evidence_refs_json`, and proposed test numeric cost/deadline fields.
- **LLM-Powered (when `GEMINI_API_KEY` is set):**
  1. **Multimodal Vision (`gemini-3.5-flash-lite`):** Inspects real images and extracted video keyframes when creative details affect funding or tests; stores timestamped observations in traces.
  2. **Batched Synthesis & One Repair Pass:** Routine cases use `gemini-3.1-flash-lite`; multimodal/ambiguous cases and verifier repair passes use `gemini-3.5-flash-lite`.

## Fallback & Resumability

- Missing `GEMINI_API_KEY`, exhausted `PerDay` Free Tier quotas, failed API calls after retries, or post-repair verifier rejections cleanly fall back to the deterministic baseline for that case (`llm_fallback=True`, `llm_fallback_reason` logged in `runs/traces/case_*.json`).
- Passing `--resume` loads finished verified traces immediately without re-calling Gemini; `--retry-fallbacks` selectively retries earlier fallbacks.

## Setup & Reproduction

From the repository root:

1. **Install dependencies (Python >= 3.11; verified on Python 3.13.7):**
   ```powershell
   pip install -r code/requirements.txt
   ```
2. **Run tests (`38 passed`):**
   ```powershell
   python -m pytest code/tests -v
   ```
3. **Run full 500-case Gemini pipeline + generate `output.csv` and `evaluation/usage_report.md`:**
   ```powershell
   $env:GEMINI_API_KEY="<your-key>"
   python code/main.py --input marketing_requests.csv --output output.csv --mode llm --provider gemini --rpm 12 --batch-size 5 --strong-batch-size 5 --workers 1 --fresh
   ```
   *(Omit `GEMINI_API_KEY` or pass `--mode deterministic` for 100% offline deterministic execution; use `--resume --retry-fallbacks` to re-run only earlier fallback cases while appending to `runs/usage.jsonl`.)*
4. **Run independent evaluator (`evaluation/evaluation.md` & `evaluation/negative_tests.md`):**
   ```powershell
   python code/evaluation/run_eval.py --input marketing_requests.csv --output output.csv --report code/evaluation/evaluation.md
   ```
5. **Run 37-sample gold check (`dataset/sample_output.csv`):**
   ```powershell
   python code/run.py --sample --output scratch_sample_out.csv --fresh
   python code/evaluation/run_eval.py --sample --output scratch_sample_out.csv --report scratch_sample_eval.md
   ```

## Evaluator Criteria (`evaluation/run_eval.py`)

Audits every case across **Evidence** (trace tool coverage, `88/88` disk media readability + `cv2` video length checks, cutoff compliance, decoy rejection), **Reasoning** (independent SQLite metric/window recomputation, raw AB confounding/arm-CPO reconstruction, test cost/deadline math, structural creative checks, diverse case-grounded rationale), and **Decision** (schema, budget conservation, caps, guardrails, LP/indivisible optimality), plus `7/7` negative corruption tests (`evaluation/negative_tests.md`).

## Design Limitations & Determinism Notes

- **Free Tier Quota Constraints:** Testing showed Google AI Studio Free Tier caps non-lite Flash models (`gemini-3.5-flash`/`3.6-flash`) at 20 requests/day (`RPD`) and `gemini-4-hydrogen` experiences `503 UNAVAILABLE` spikes. Default routing uses `gemini-3.1-flash-lite` (default) and `gemini-3.5-flash-lite` (strong/multimodal), both 500 RPD Free Tier; paid-tier users can pass `--model` / `--complex-model`.
- **LP Optimality & Visual Pixel Gates:** `run_eval.py` skips strict global LP lower bounds when visual-pixel gates exclude unverified alternatives (to remain independent of `media_catalog.json`), while still verifying all structural rules, caps, secondary guardrails, and non-visual optimality.
- **Reproducibility:** Deterministic mode is 100% reproducible (`0` tokens, `$0.00`). Live Gemini calls use `temperature=0.0` + SHA-256 disk caching, though uncached model snapshots or rate-limit fallbacks can introduce minor wording variation across fresh runs.
