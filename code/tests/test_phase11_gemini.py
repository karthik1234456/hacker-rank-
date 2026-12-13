"""Phase 11 tests for GeminiClient, RPM rate limiter, backoff, secret redaction, multimodal frames, verifier repair, batching & resume."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.error
from pathlib import Path
from unittest.mock import patch

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignOrchestrator  # noqa: E402
from agent.orchestrator import BATCH_RESPONSE_SCHEMA  # noqa: E402
from config import load_gemini_config  # noqa: E402
from llm import GeminiClient, SlidingWindowRateLimiter, redact_secrets, salvage_batch_results_json  # noqa: E402
from run import run_batch  # noqa: E402
from tools import ToolBox, describe_creative_frames, inspect_creative  # noqa: E402
from verify import verify_case_plan  # noqa: E402


def test_secret_redaction_and_missing_key_deterministic_fallback() -> None:
    fake_secret = "AQ." + "Ab8TestSecretToken1234567890"
    redacted = redact_secrets(f"Request to https://example.com?key={fake_secret} failed with {fake_secret}")
    assert fake_secret not in redacted

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        with patch.dict(os.environ, {}, clear=True):
            cfg = load_gemini_config(cache_path=tmp / "c.jsonl", usage_path=tmp / "u.jsonl", traces_dir=tmp / "tr")
            gc = GeminiClient(config=cfg, mode="auto")
            assert gc.enabled is False
            assert gc.provider == "none"

            orch = CampaignOrchestrator(llm_client=gc, traces_dir=tmp / "tr")
            tr = orch.solve_case("case_01", verifier_fn=verify_case_plan)
            assert tr["verification"]["passed"] is True
            assert tr["llm_used"] is False


def test_gemini_client_rate_limit_backoff_cache_and_usage_log() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg = load_gemini_config(
            rpm_limit=12,
            max_retries=3,
            backoff_base_sec=0.01,
            cache_path=tmp / "cache.jsonl",
            usage_path=tmp / "usage.jsonl",
        )
        gc = GeminiClient(config=cfg, mode="llm", api_key="AQ." + "DummyTestKey1234567890")
        assert fake_not_in_repr(gc)

        http_429 = urllib.error.HTTPError("https://example.com", 429, "Too Many Requests", hdrs={}, fp=None)  # type: ignore[arg-type]
        with patch("llm.gemini_client.time.sleep") as sleep_mock:
            with patch.object(gc, "_call_api_raw", side_effect=[http_429, ('{"ok": true}', 120, 40, 10, 0)]) as api_mock:
                r1 = gc.generate_json("sys", "usr", case_id="case_01", call_kind="synthesis", is_complex=False)
                assert r1.parsed == {"ok": True}
                assert r1.model == "gemini-3.1-flash-lite"
                assert r1.input_tokens == 120 and r1.output_tokens == 50
                assert r1.from_cache is False
                assert api_mock.call_count == 2
                assert sleep_mock.call_count >= 1

                # Second identical call hits prompt-hash disk cache (0 HTTP calls)
                r2 = gc.generate_json("sys", "usr", case_id="case_01", call_kind="synthesis", is_complex=False)
                assert r2.from_cache is True
                assert r2.estimated_cost_usd == 0.0
                assert api_mock.call_count == 2

        usage_rows = [json.loads(ln) for ln in (tmp / "usage.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(usage_rows) == 2
        assert usage_rows[0]["provider"] == "gemini" and usage_rows[0]["model"] == "gemini-3.1-flash-lite"
        assert usage_rows[0]["input_tokens"] == 120 and usage_rows[0]["output_tokens"] == 50
        assert usage_rows[1]["from_cache"] is True

        # Sliding window limiter triggers acquire cleanly without error
        rl = SlidingWindowRateLimiter(rpm_limit=60)
        rl.acquire()
        rl.acquire()


def fake_not_in_repr(gc: GeminiClient) -> bool:
    return "DummyTestKey" not in repr(gc)


def test_multimodal_timestamp_clamping_and_trace_storage() -> None:
    tb = ToolBox()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg = load_gemini_config(cache_path=tmp / "c.jsonl", usage_path=tmp / "u.jsonl", traces_dir=tmp / "tr")
        gc = GeminiClient(config=cfg, mode="llm", api_key="AQ." + "DummyTestKey1234567890")
        cinfo = inspect_creative(
            "ad_13",
            window=(3.0, 4.0),
            delivery_id="delivery_03",
            as_of="2026-06-05",
            toolbox=tb,
            extract_frames=True,
            frames_dir=tmp / "frames",
            cover_all_segments=True,
        )
        assert len(cinfo["frames"]) >= 3
        mm_payload = json.dumps(
            {
                "ad_id": "ad_13",
                "observations": [
                    {
                        "timestamp": "00:03–00:04",
                        "t_start_s": 3.0,
                        "t_end_s": 4.0,
                        "visual_elements": ["phone", "pickup-time selector"],
                        "on_screen_text": ["Order ahead"],
                        "description": "Mobile screen demonstrates Order ahead pickup-time selector.",
                    },
                    {
                        "timestamp": "09:00–09:10",
                        "t_start_s": 540.0,
                        "t_end_s": 550.0,
                        "description": "Hallucinated timestamp beyond video length must be stripped.",
                    },
                ],
                "overall_summary": "Shows Order ahead phone pickup-time selector at 00:03–00:04.",
            }
        )
        with patch.object(gc, "_call_api_raw", return_value=(mm_payload, 500, 90, 20, 0)):
            desc = describe_creative_frames(cinfo, question="What happens at 00:03-00:04?", gemini_client=gc)
            assert desc["mode"] == "gemini_multimodal"
            assert desc["model"] == "gemini-3.5-flash-lite"
            assert len(desc["observations"]) == 1
            assert "pickup-time selector" in desc["focused_observation"]


def test_verifier_contradiction_and_one_repair_pass_plus_fallback() -> None:
    tb = ToolBox()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg = load_gemini_config(cache_path=tmp / "c.jsonl", usage_path=tmp / "u.jsonl", traces_dir=tmp / "tr", enable_multimodal=False)
        gc = GeminiClient(config=cfg, mode="llm", api_key="AQ." + "DummyTestKey1234567890")
        orch = CampaignOrchestrator(toolbox=tb, llm_client=gc, traces_dir=tmp / "tr")
        ctx = orch.prepare_case_context("case_01")
        ev = orch.build_compact_evidence_table(ctx)
        assert ev["locked_allocations"] and ev["analytical_facts"]

        # 1. Draft tries to tamper allocations + omit funded ad + hallucinate unknown ad_9999 -> rejected, 1 repair fixes it
        bad_draft = {
            "allocations": [{"ad_variant_id": "ad_12", "scope": {"scope_id": "scope_01"}, "allocation_usd": 999}],
            "creative_recommendations": ctx["baseline"]["creative_recommendations"],
            "comparisons": [c for c in ctx["baseline"]["comparisons"]],
            "rationale": "Allocate full budget cleanly with fake ad_9999.",
        }
        good_repair_json = json.dumps(
            {
                "creative_recommendations": ctx["baseline"]["creative_recommendations"],
                "comparisons": ctx["baseline"]["comparisons"],
                "rationale": ctx["baseline"]["rationale"],
            }
        )
        with patch.object(gc, "_call_api_raw", return_value=(good_repair_json, 250, 70, 0, 0)) as rep_mock:
            tr = orch.finalize_with_llm_draft(ctx, bad_draft, verifier_fn=verify_case_plan, llm_model_used="gemini-3.5-flash")
            assert tr["verifier_initial_passed"] is False
            assert any(e["code"] == "LLM_ALLOCATION_OVERRIDE_ATTEMPT" for e in tr["verifier_initial_errors"])
            assert tr["auto_repaired"] is True
            assert tr["verification"]["passed"] is True
            assert tr["final_plan"]["allocations"] == ctx["allocations"]
            assert rep_mock.call_count == 1

        # 2. If repair ALSO fails -> falls back to deterministic baseline cleanly and logs fallback
        bad_draft_2 = {**bad_draft, "rationale": "Allocate full budget cleanly with fake ad_8888."}
        still_bad_json = json.dumps(
            {
                "creative_recommendations": [],
                "comparisons": [],
                "rationale": "Short bad repair mentioning ad_9999.",
            }
        )
        with patch.object(gc, "_call_api_raw", return_value=(still_bad_json, 250, 40, 0, 0)):
            tr_fb = orch.finalize_with_llm_draft(ctx, bad_draft_2, verifier_fn=verify_case_plan, llm_model_used="gemini-3.5-flash")
            assert tr_fb["verification"]["passed"] is True
            assert tr_fb["llm_fallback"] is True
            assert tr_fb["llm_used"] is False
            assert tr_fb["llm_fallback_reason"] is not None


def test_batched_runner_routing_and_resume_with_mocked_gemini() -> None:
    tb = ToolBox()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg = load_gemini_config(
            rpm_limit=120,
            batch_size=2,
            strong_batch_size=2,
            max_retries=2,
            backoff_base_sec=0.01,
            cache_path=tmp / "cache.jsonl",
            usage_path=tmp / "usage.jsonl",
            enable_multimodal=False,
        )
        gc = GeminiClient(config=cfg, mode="llm", api_key="AQ." + "DummyTestKey1234567890")
        orch_ref = CampaignOrchestrator(toolbox=tb, save_traces=False)

        # Build valid batch responses dynamically per incoming prompt
        calls_models: list[str] = []

        def fake_api_raw(model_name: str, sys_p: str, usr_p: str, media_parts=None, response_json_schema=None):
            calls_models.append(model_name)
            payload = json.loads(usr_p)
            assert response_json_schema == BATCH_RESPONSE_SCHEMA
            results = []
            for item in payload["cases"]:
                cid = item["case_id"]
                ctx = orch_ref.prepare_case_context(cid)
                results.append(
                    {
                        "case_id": cid,
                        "creative_recommendations": ctx["baseline"]["creative_recommendations"],
                        "comparisons": ctx["baseline"]["comparisons"],
                        "rationale": ctx["baseline"]["rationale"],
                    }
                )
            return json.dumps({"results": results}), 400, 120, 0, 0

        with patch.object(gc, "_call_api_raw", side_effect=fake_api_raw):
            s1 = run_batch(
                input_csv="sample_marketing_requests.csv",
                output_csv=str(tmp / "out.csv"),
                cases=["case_01", "case_02", "case_03"],
                fresh=True,
                workers=1,
                traces_dir=tmp / "traces",
                usage_path=tmp / "usage.jsonl",
                failed_path=tmp / "failed.json",
                llm_client_override=gc,
            )
            assert s1["verifier_passed"] == 3
            assert s1["llm_used_count"] == 3
            # case_01 is ambiguous (strong model), case_02 & case_03 are routine (default fast model)
            assert "gemini-3.5-flash-lite" in calls_models
            assert "gemini-3.1-flash-lite" in calls_models

        # Resume must skip all 3 finished cases without invoking API again
        with patch.object(gc, "_call_api_raw", side_effect=AssertionError("Should not call API on resume!")):
            s2 = run_batch(
                input_csv="sample_marketing_requests.csv",
                output_csv=str(tmp / "out.csv"),
                cases=["case_01", "case_02", "case_03"],
                resume=True,
                workers=1,
                traces_dir=tmp / "traces",
                usage_path=tmp / "usage.jsonl",
                failed_path=tmp / "failed.json",
                llm_client_override=gc,
            )
            assert s2["resumed_count"] == 3
            assert s2["verifier_passed"] == 3


def test_tolerant_json_parser_and_partial_batch_salvage_before_retry() -> None:
    broken_with_prefix = (
        "```json\n"
        '{"results":[\n'
        '  {"case_id":"case_430","creative_recommendations":[],"comparisons":[],"rationale":"Funded ad_101 cleanly.",},\n'
        '  {"case_id":"case_431","creative_recommendations":[],"comparisons":[],"rationale":"Funded ad_102 cleanly."},\n'
        '  {"case_id":"case_434","creative_recommendations":[],"rationale":"Truncated string without closing'
    )
    salvaged, complete = salvage_batch_results_json(broken_with_prefix, expected_case_ids=["case_430", "case_431", "case_434"])
    assert complete is False
    assert set(salvaged.keys()) == {"case_430", "case_431"}

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg = load_gemini_config(
            rpm_limit=120,
            max_retries=3,
            backoff_base_sec=0.01,
            cache_path=tmp / "cache.jsonl",
            usage_path=tmp / "usage.jsonl",
            enable_multimodal=False,
        )
        gc = GeminiClient(config=cfg, mode="llm", api_key="AQ." + "DummyTestKey1234567890")
        seen_batches: list[list[str]] = []

        def fake_partial_then_tail(model_name: str, sys_p: str, usr_p: str, media_parts=None, response_json_schema=None):
            assert response_json_schema == BATCH_RESPONSE_SCHEMA
            payload = json.loads(usr_p)
            cids = [c["case_id"] for c in payload["cases"]]
            seen_batches.append(cids)
            if len(seen_batches) == 1:
                assert cids == ["case_430", "case_431", "case_434"]
                return broken_with_prefix, 500, 120, 0, 0
            assert cids == ["case_434"]
            return json.dumps(
                {"results": [{"case_id": "case_434", "creative_recommendations": [], "comparisons": [], "rationale": "Tail completed cleanly."}]}
            ), 210, 60, 0, 0

        batch_payload = {
            "shared_campaigns": {"campaign_1": "Title A", "campaign_2": "Title B"},
            "shared_creatives": {"ad_1": {"ad_id": "ad_1"}, "ad_2": {"ad_id": "ad_2"}},
            "cases": [
                {"case_id": "case_430", "campaign_id": "campaign_1", "creative_ids": ["ad_1"]},
                {"case_id": "case_431", "campaign_id": "campaign_1", "creative_ids": ["ad_1"]},
                {"case_id": "case_434", "campaign_id": "campaign_2", "creative_ids": ["ad_2"]},
            ],
        }
        with patch.object(gc, "_call_api_raw", side_effect=fake_partial_then_tail):
            resp = gc.generate_batch_json(
                "sys",
                batch_payload,
                case_ids=["case_430", "case_431", "case_434"],
                is_complex=False,
                response_json_schema=BATCH_RESPONSE_SCHEMA,
            )

        assert [r["case_id"] for r in resp.parsed["results"]] == ["case_430", "case_431", "case_434"]
        assert seen_batches == [["case_430", "case_431", "case_434"], ["case_434"]]
        usage_rows = [json.loads(ln) for ln in (tmp / "usage.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(usage_rows) == 2
        assert usage_rows[0]["input_tokens"] == 500 and usage_rows[1]["input_tokens"] == 210


def test_retry_fallbacks_enforces_max_5_and_preserves_passing_traces() -> None:
    tb = ToolBox()
    orch_ref = CampaignOrchestrator(toolbox=tb, save_traces=False)
    target_cids = ["case_01", "case_02", "case_03", "case_04", "case_05", "case_06", "case_07", "case_08"]
    passing_cids = {"case_02", "case_03"}

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tr_dir = tmp / "traces"
        tr_dir.mkdir(parents=True, exist_ok=True)
        preserved_raw: dict[str, str] = {}
        for cid in target_cids:
            tr = orch_ref.solve_case(cid, verifier_fn=verify_case_plan)
            if cid not in passing_cids:
                tr["llm_fallback"] = True
                tr["llm_used"] = False
            raw_s = json.dumps(tr, indent=2, ensure_ascii=False)
            (tr_dir / f"{cid}.json").write_text(raw_s, encoding="utf-8")
            if cid in passing_cids:
                preserved_raw[cid] = raw_s

        cfg = load_gemini_config(
            rpm_limit=120,
            batch_size=12,
            strong_batch_size=10,
            max_retries=2,
            backoff_base_sec=0.01,
            cache_path=tmp / "c.jsonl",
            usage_path=tmp / "u.jsonl",
            enable_multimodal=False,
        )
        gc = GeminiClient(config=cfg, mode="llm", api_key="AQ." + "DummyTestKey1234567890")
        seen_batch_sizes: list[int] = []
        seen_cids: set[str] = set()

        def fake_retry_api(model_name: str, sys_p: str, usr_p: str, media_parts=None, response_json_schema=None):
            assert response_json_schema == BATCH_RESPONSE_SCHEMA
            payload = json.loads(usr_p)
            cases_in = payload["cases"]
            seen_batch_sizes.append(len(cases_in))
            out = []
            for item in cases_in:
                c = item["case_id"]
                seen_cids.add(c)
                ctx = orch_ref.prepare_case_context(c)
                out.append(
                    {
                        "case_id": c,
                        "creative_recommendations": ctx["baseline"]["creative_recommendations"],
                        "comparisons": ctx["baseline"]["comparisons"],
                        "rationale": ctx["baseline"]["rationale"],
                    }
                )
            return json.dumps({"results": out}), 300, 100, 0, 0

        with patch.object(gc, "_call_api_raw", side_effect=fake_retry_api):
            summary = run_batch(
                input_csv="sample_marketing_requests.csv",
                output_csv=str(tmp / "out.csv"),
                cases=target_cids,
                resume=True,
                retry_fallbacks=True,
                batch_size=12,
                strong_batch_size=10,
                workers=1,
                traces_dir=tr_dir,
                usage_path=tmp / "u.jsonl",
                failed_path=tmp / "failed.json",
                llm_client_override=gc,
            )

        assert summary["resumed_count"] == 2
        assert summary["fallback_count"] == 0
        assert summary["verifier_passed"] == len(target_cids)
        assert max(seen_batch_sizes) <= 5
        assert seen_cids == (set(target_cids) - passing_cids)
        for cid, before_s in preserved_raw.items():
            assert (tr_dir / f"{cid}.json").read_text(encoding="utf-8") == before_s
