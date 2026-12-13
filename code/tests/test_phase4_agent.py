"""Phase 4 tests for CampaignOrchestrator, tool-using trace generation, and LLM usage logging."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignOrchestrator, LLMClient


def test_orchestrator_runs_five_samples_and_saves_traces() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        orch = CampaignOrchestrator(
            llm_client=LLMClient(mode="deterministic"),
            traces_dir=Path(tmpdir) / "traces",
            save_traces=True,
        )
        for cid in ("case_01", "case_30", "case_32", "case_33", "case_636"):
            res = orch.solve_case(cid)
            trace_file = Path(tmpdir) / "traces" / f"{cid}.json"
            assert trace_file.exists()
            saved = json.loads(trace_file.read_text(encoding="utf-8"))
            assert saved["case_id"] == cid
            assert len(saved["steps"]) >= 4
            plan = res["final_plan"]
            assert isinstance(plan["allocations"], list)
            assert isinstance(plan["decision_metrics"], list)
            assert isinstance(plan["creative_recommendations"], list)
            assert isinstance(plan["comparisons"], list)
            assert isinstance(plan["evidence_refs"], list) and len(plan["evidence_refs"]) >= 1
            assert isinstance(plan["rationale"], str) and len(plan["rationale"]) > 20


def test_scored_edge_cases_fixed_synthesizer() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        orch = CampaignOrchestrator(
            llm_client=LLMClient(mode="deterministic"),
            traces_dir=Path(tmpdir) / "traces",
            save_traces=True,
        )
        # case_50: must propose test with estimated_cost=50, available=51, fits_budget=True, fits_deadline=True
        p50 = orch.solve_case("case_50")["final_plan"]
        assert len(p50["comparisons"]) == 1
        assert p50["comparisons"][0]["status"] == "proposed"
        assert p50["comparisons"][0]["estimated_cost_usd"] == 50
        assert p50["comparisons"][0]["fits_budget"] is True
        assert p50["comparisons"][0]["fits_deadline"] is True

        # case_55: zero-outcome follow-up must target ad_46 (NOT ad_47)
        p55 = orch.solve_case("case_55")["final_plan"]
        assert p55["creative_recommendations"][0]["ad_variant_id"] == "ad_46"
        assert "ad_46" in p55["comparisons"][0]["arms"][0]

        # case_68: peer benchmark request must inspect New Balance ad_95 and cite a grounded idea
        p68 = orch.solve_case("case_68")["final_plan"]
        assert len(p68["creative_recommendations"]) == 1
        assert p68["creative_recommendations"][0]["source_id"] == "ad_95"

        # case_275: new still-image brief -> ad_variant_id is None, cites Ford Pro UK
        p275 = orch.solve_case("case_275")["final_plan"]
        assert len(p275["creative_recommendations"]) == 1
        assert p275["creative_recommendations"][0]["ad_variant_id"] is None
        assert "Kangoo E-Tech" in p275["creative_recommendations"][0]["proposed_change"]


def test_llm_tool_client_caching_and_usage_jsonl_logging() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cache_p = tmp / "llm_cache.jsonl"
        usage_p = tmp / "usage.jsonl"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy-test-key"}, clear=False):
            client = LLMClient(mode="llm", provider="gemini", cache_path=cache_p, usage_path=usage_p)
            good_json = json.dumps(
                {
                    "rationale": "Allocate $55 to Boston text ad_12 and $110 to Seattle video ad_13 within 10% uninstall ceiling at cutoff 2026-06-05.",
                    "creative_recommendations": [
                        {
                            "ad_variant_id": "ad_13",
                            "element": "video opening",
                            "reference": "00:03–00:04",
                            "proposed_change": "Open with the Order ahead phone shot.",
                        }
                    ],
                    "comparisons": [],
                }
            )
            with patch.object(client, "_dispatch_http", return_value=(good_json, 200, 80, 0)) as m_http:
                orch = CampaignOrchestrator(llm_client=client, traces_dir=tmp / "traces")
                r1 = orch.solve_case("case_01")
                assert r1["llm_used"] is True
                assert m_http.call_count == 1
                # Second call hits disk cache (0 additional HTTP calls)
                r2 = orch.solve_case("case_01")
                assert r2["llm_used"] is True
                assert m_http.call_count == 1

            usage_lines = [json.loads(ln) for ln in usage_p.read_text(encoding="utf-8").splitlines() if ln.strip()]
            assert len(usage_lines) == 2
            assert usage_lines[0]["from_cache"] is False and usage_lines[0]["input_tokens"] == 200
            assert usage_lines[1]["from_cache"] is True and usage_lines[1]["estimated_cost_usd"] == 0.0
