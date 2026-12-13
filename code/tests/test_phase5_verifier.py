"""Phase 5 tests for deterministic verifier, machine-readable errors, repair loop, and 37 sample verification."""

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
from analysis import build_candidate_evaluations
from tools import ToolBox
from verify import verify_case_plan


def test_verifier_catches_all_constraint_violations() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)
    res = orch.solve_case("case_01", verifier_fn=verify_case_plan)
    assert res["verification"]["passed"] is True

    req = tb.get_request("case_01")
    assert req is not None
    cands = build_candidate_evaluations(tb, req)
    base = res["final_plan"]

    # 1. Budget mismatch
    bad_budget = {**base, "unallocated_budget_usd": 999.0}
    v_b = verify_case_plan(tb, req, cands, bad_budget)
    assert not v_b["passed"] and any(e["code"] == "BUDGET_MISMATCH" for e in v_b["errors"])

    # 2. Unknown evidence_ref ID
    bad_ref = {**base, "evidence_refs": base["evidence_refs"] + [{"source_id": "outcome-report_fake_999", "detail": "fake"}]}
    v_r = verify_case_plan(tb, req, cands, bad_ref)
    assert not v_r["passed"] and any(e["code"] == "UNKNOWN_SOURCE_ID" for e in v_r["errors"])

    # 3. Timestamp exceeding video length
    bad_ts = {
        **base,
        "creative_recommendations": [
            {"ad_variant_id": "ad_13", "element": "video opening", "reference": "00:55–01:10", "proposed_change": "Bad timestamp"}
        ],
    }
    v_ts = verify_case_plan(tb, req, cands, bad_ts)
    assert not v_ts["passed"] and any(e["code"] == "TIMESTAMP_EXCEEDS_VIDEO" for e in v_ts["errors"])

    # 4. Non-existent copy citation
    bad_copy = {
        **base,
        "creative_recommendations": [
            {"ad_variant_id": "ad_13", "element": "opening copy line", "reference": "Completely fabricated sentence not in ad", "proposed_change": "Edit copy", "source_id": "ad_13"}
        ],
    }
    v_cp = verify_case_plan(tb, req, cands, bad_copy)
    assert not v_cp["passed"] and any(e["code"] == "COPY_LINE_NOT_IN_AD" for e in v_cp["errors"])


def test_llm_repair_pass_fixes_invalid_citation_or_falls_back() -> None:
    tb = ToolBox()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy-key"}, clear=False):
            client = LLMClient(mode="llm", provider="gemini", cache_path=tmp / "c.jsonl", usage_path=tmp / "u.jsonl")
            bad_then_good = [
                (json.dumps({
                    "rationale": "Test rationale for case_01 with valid length.",
                    "creative_recommendations": [{"ad_variant_id": "ad_13", "element": "video opening", "reference": "05:00–05:10", "proposed_change": "Invalid timestamp"}],
                    "comparisons": [],
                }), 100, 30, 0),
                (json.dumps({
                    "rationale": "Use Boston text ad_12 ($55) and Seattle video ad_13 ($110), leaving $15 unallocated under 10% uninstall ceiling at cutoff 2026-06-05.",
                    "creative_recommendations": [{"ad_variant_id": "ad_13", "element": "video opening", "reference": "00:03–00:04", "proposed_change": "Open with phone shot"}],
                    "comparisons": [],
                }), 120, 40, 0),
            ]
            # First call fails verifier inside LLM overlay -> triggers baseline fallback -> passes verifier
            with patch.object(client, "_dispatch_http", side_effect=bad_then_good):
                orch = CampaignOrchestrator(toolbox=tb, llm_client=client, traces_dir=tmp / "traces")
                res = orch.solve_case("case_01", verifier_fn=verify_case_plan)
                assert res["verification"]["passed"] is True


def test_all_37_samples_verify_clean() -> None:
    tb = ToolBox()
    with tempfile.TemporaryDirectory() as tmpdir:
        orch = CampaignOrchestrator(
            toolbox=tb,
            llm_client=LLMClient(mode="deterministic"),
            traces_dir=Path(tmpdir) / "traces",
        )
        failures = []
        for cid in tb.db.sample_case_ids:
            res = orch.solve_case(cid, verifier_fn=verify_case_plan)
            if not res["verification"]["passed"]:
                failures.append((cid, res["verification"]["errors"]))
        assert failures == [], f"Sample verifier failures: {failures}"
