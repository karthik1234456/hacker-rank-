"""Phase 6-8 end-to-end tests: creative gates, request precision, batch runner, and evaluator."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignOrchestrator, LLMClient
from evaluation.run_eval import run_evaluation
from run import run_batch
from tools import ToolBox
from usage_report import generate_usage_report
from verify import verify_case_plan


CREATIVE_GATE_EXPECTED: dict[str, list[str]] = {
    "case_71": ["ad_200"],
    "case_192": ["ad_201"],
    "case_78": ["ad_219"],
    "case_588": ["ad_218"],
    "case_86": ["ad_208"],
    "case_397": ["ad_209"],
    "case_93": ["ad_214"],
    "case_454": ["ad_215"],
    "case_101": ["ad_102"],
    "case_513": [],
    "case_103": ["ad_55"],
    "case_75": ["ad_54"],
    "case_126": ["ad_199"],
    "case_228": ["ad_198"],
    "case_127": ["ad_196"],
    "case_612": ["ad_197"],
    "case_162": ["ad_75"],
    "case_625": ["ad_76"],
    "case_188": ["ad_34"],
    "case_303": ["ad_33"],
    "case_216": ["ad_195"],
    "case_456": ["ad_194"],
    "case_236": ["ad_13"],
    "case_570": ["ad_12"],
    "case_237": ["ad_23"],
    "case_614": ["ad_21"],
    "case_241": ["ad_211"],
    "case_579": ["ad_210"],
    "case_246": ["ad_206"],
    "case_379": ["ad_207"],
    "case_249": ["ad_192"],
    "case_394": ["ad_193"],
    "case_305": ["ad_213"],
    "case_409": ["ad_212"],
    "case_376": ["ad_205"],
    "case_536": ["ad_204"],
    "case_388": ["ad_216"],
    "case_455": ["ad_217"],
    "case_391": ["ad_221"],
    "case_435": ["ad_220"],
    "case_627": ["ad_203"],
    "case_268": ["ad_202"],
    "case_638": ["ad_188"],
    "case_639": [],
    "case_61": ["ad_64"],
    "case_257": ["ad_63"],
    "case_64": ["ad_132"],
    "case_572": ["ad_131"],
    "case_132": ["ad_09"],
    "case_516": ["ad_11"],
    "case_157": ["ad_98"],
    "case_242": ["ad_97"],
    "case_171": ["ad_68"],
    "case_581": ["ad_67"],
    "case_267": ["ad_47"],
    "case_276": ["ad_46"],
    "case_304": ["ad_124"],
    "case_610": ["ad_123"],
    "case_326": ["ad_61"],
    "case_599": ["ad_58"],
    "case_407": ["ad_51"],
    "case_451": ["ad_50"],
    "case_452": ["ad_72"],
    "case_595": ["ad_71"],
}


def test_all_64_creative_visual_and_window_gates() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)
    for cid, expected_ads in CREATIVE_GATE_EXPECTED.items():
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["verification"]["passed"] is True, f"{cid}: {res['verification']['errors']}"
        got_ads = [a["ad_variant_id"] for a in res["final_plan"]["allocations"]]
        assert sorted(got_ads) == sorted(expected_ads), f"{cid}: exp={expected_ads}, got={got_ads}"


def test_shared_cap_and_operational_decoy_special_cases() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)
    expected = {
        "case_63": ({"ad_28": 131}, 14),
        "case_82": ({"ad_135": 72, "ad_136": 38}, 15),
        "case_323": ({"ad_05": 120}, 0),
        "case_164": ({"ad_01": 120}, 0),
    }
    for cid, (exp_map, exp_unalloc) in expected.items():
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["verification"]["passed"] is True, f"{cid}: {res['verification']['errors']}"
        plan = res["final_plan"]
        got_map = {a["ad_variant_id"]: a["allocation_usd"] for a in plan["allocations"]}
        assert got_map == exp_map, f"{cid}: {got_map} != {exp_map}"
        assert plan["unallocated_budget_usd"] == exp_unalloc


def test_phase8_intent_precision_and_creative_inspection_traces() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)

    # Substring traps ("stress-test", "cutoff", "test-mode", "test whether") must NOT emit video opening recs
    for cid in ("case_08", "case_12", "case_24", "case_28"):
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["final_plan"]["creative_recommendations"] == [], f"{cid} emitted unexpected creative_recommendations"
        assert res["final_plan"]["comparisons"] == [], f"{cid} emitted unexpected comparisons"

    # case_30 asks for a testable copy sentence -> proposed comparison + primary copy recommendation
    res30 = orch.solve_case("case_30", verifier_fn=verify_case_plan)
    assert [c["status"] for c in res30["final_plan"]["comparisons"]] == ["proposed"]
    assert len(res30["final_plan"]["creative_recommendations"]) == 1

    # case_32 & case_636 cite creative copy/visual -> trace MUST include inspect_creative
    for cid in ("case_32", "case_636"):
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        tools = [s.get("tool", "") for s in res["steps"]]
        assert any("inspect_creative" in t for t in tools), f"{cid} missing inspect_creative tool step: {tools}"


def test_batch_runner_and_evaluator_on_37_samples() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        out_csv = tmp / "sample_output_gen.csv"
        eval_md = tmp / "sample_eval.md"
        traces_dir = tmp / "traces"

        summary = run_batch(
            input_csv="sample_marketing_requests.csv",
            output_csv=str(out_csv),
            mode="deterministic",
            workers=4,
            fresh=True,
            traces_dir=traces_dir,
            usage_path=tmp / "usage.jsonl",
            failed_path=tmp / "failed.json",
        )
        assert summary["total_requests"] == 37
        assert summary["written_rows"] == 37
        assert summary["verifier_passed"] == 37
        assert summary["failures"] == []

        # Check LF line endings, header, and compact valid JSON cells
        raw_bytes = out_csv.read_bytes()
        assert b"\r\n" not in raw_bytes
        rows = list(csv.DictReader(out_csv.open(encoding="utf-8")))
        assert len(rows) == 37
        for row in rows:
            for col in (
                "allocations_json",
                "decision_metrics_json",
                "creative_recommendations_json",
                "comparisons_json",
                "evidence_refs_json",
            ):
                assert "\n" not in row[col]
                json.loads(row[col])

        eval_results, sample_cmp = run_evaluation(
            input_csv="sample_marketing_requests.csv",
            output_csv=str(out_csv),
            report_path=str(eval_md),
            traces_dir=str(traces_dir),
            compare_sample=True,
        )
        assert len(eval_results) == 37
        assert all(r.verdict == "PASS" for r in eval_results)
        assert sample_cmp is not None
        assert sample_cmp["alloc_match"] == 37
        assert sample_cmp["metric_match"] == 37
        assert sample_cmp["comp_status_match"] == 37
        assert sample_cmp["creative_presence_match"] == 37
        assert sample_cmp["evidence_mean_recall"] >= 0.99
        assert eval_md.exists()


def test_usage_report_empty_and_populated() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        empty_u = tmp / "empty.jsonl"
        rep1 = tmp / "r1.md"
        s1 = generate_usage_report(usage_path=empty_u, report_path=rep1, total_requests=500)
        assert s1["total_calls"] == 0
        assert s1["estimated_cost_usd"] == 0.0
        assert "Offline Deterministic Execution Note" in rep1.read_text(encoding="utf-8")

        pop_u = tmp / "pop.jsonl"
        pop_u.write_text(
            json.dumps({
                "case_id": "case_01",
                "call_kind": "synthesis",
                "provider": "gemini",
                "model": "gemini-2.5-flash",
                "input_tokens": 1000,
                "cached_tokens": 200,
                "output_tokens": 250,
                "estimated_cost_usd": 0.000871,
                "from_cache": False,
            }) + "\n",
            encoding="utf-8",
        )
        rep2 = tmp / "r2.md"
        s2 = generate_usage_report(usage_path=pop_u, report_path=rep2, total_requests=500)
        assert s2["total_calls"] == 1
        assert s2["total_tokens"] == 1250
        assert "gemini-2.5-flash" in rep2.read_text(encoding="utf-8")
