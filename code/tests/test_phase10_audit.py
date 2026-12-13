"""Phase 10 score-maximizing audit tests: 10A traps, 10C verifier integrity, 10D uncertainty & LP optimality, 10F robustness, 10G negative tests."""

from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import urllib.error
from pathlib import Path
from unittest.mock import patch

CODE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignOrchestrator, LLMClient  # noqa: E402
from analysis import (  # noqa: E402
    build_candidate_evaluations,
    empirical_bayes_rate,
    evaluate_candidates_and_allocate,
    parse_shared_ad_cap,
    verify_allocation_optimality,
    wilson_interval,
)
from evaluation.run_eval import RawDataset, run_negative_tests  # noqa: E402
from run import run_batch  # noqa: E402
from tools import ToolBox, evaluate_creative_clearance  # noqa: E402
from verify import verify_case_plan  # noqa: E402


def test_10c_verifier_citation_comparison_and_metric_integrity() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)
    res = orch.solve_case("case_01", verifier_fn=verify_case_plan)
    assert res["verification"]["passed"] is True

    req = tb.get_request("case_01")
    assert req is not None
    cands = build_candidate_evaluations(tb, req)
    base = res["final_plan"]

    # 1. Decision metric recomputation mismatch
    bad_dm = json.loads(json.dumps(base))
    for item in bad_dm["decision_metrics"]:
        if item["primary"]["value"] is not None:
            item["primary"]["value"] = float(item["primary"]["value"]) + 99.0
            break
    v1 = verify_case_plan(tb, req, cands, bad_dm)
    assert not v1["passed"] and any(e["code"] == "METRIC_VALUE_MISMATCH" for e in v1["errors"])

    # 2. Trivial evidence ref note
    bad_ev = {**base, "evidence_refs": base["evidence_refs"] + [{"source_id": "case_01", "detail": "ok"}]}
    v2 = verify_case_plan(tb, req, cands, bad_ev)
    assert not v2["passed"] and any(e["code"] == "TRIVIAL_EVIDENCE_DETAIL" for e in v2["errors"])

    # 3. Proposed comparison missing secondary metric or held_fixed control
    bad_cmp = json.loads(json.dumps(base))
    for cp in bad_cmp["comparisons"]:
        if cp["status"] == "proposed":
            cp["held_fixed"] = ["placement"]
            cp["decision_rule"] = "Switch if cheaper."
    v3 = verify_case_plan(tb, req, cands, bad_cmp)
    assert not v3["passed"] and any(e["code"] == "COMP_MISSING_HELD_FIXED" for e in v3["errors"])
    assert any(e["code"] == "COMP_MISSING_SECONDARY_RULE" for e in v3["errors"])

    # 4. Generic creative advice caught
    bad_crec = {
        **base,
        "creative_recommendations": [
            {
                "ad_variant_id": "ad_13",
                "element": "primary copy",
                "reference": "Order ahead in the app",
                "proposed_change": "Test a single isolated edit on ad_13 addressing (truncated prompt...)",
                "source_id": "ad_13",
            }
        ],
    }
    v4 = verify_case_plan(tb, req, cands, bad_crec)
    assert not v4["passed"] and any(e["code"] == "GENERIC_CREATIVE_ADVICE" for e in v4["errors"])

    # 5. Fabricated still-image reference caught against asset/catalog
    bad_vis = {
        **base,
        "creative_recommendations": [
            {
                "ad_variant_id": "ad_13",
                "element": "storefront image crop",
                "reference": "Purple unicorn spaceship billboard watermark",
                "proposed_change": "Remove the watermark from the still image.",
                "source_id": "ad_13",
            }
        ],
    }
    v5 = verify_case_plan(tb, req, cands, bad_vis)
    assert not v5["passed"] and any(e["code"] == "CREATIVE_ASSET_MISMATCH" for e in v5["errors"])


def test_ab_strict_three_controls_and_dynamic_creative_brief() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)

    # Strict 3-control AB isolation: ab-test_241 & ab-test_579 vary presentation+destination and omit offer
    for cid in ("case_241", "case_579"):
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["verification"]["passed"] is True
        ab_cmps = [c for c in res["final_plan"]["comparisons"] if c["status"] == "analyzed"]
        assert ab_cmps and "confounded" in ab_cmps[0]["finding"].lower()

    # Dynamic data-driven new brief & crop recommendations pass verifier cleanly
    for cid in ("case_275", "case_638"):
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["verification"]["passed"] is True, f"{cid}: {res['verification']['errors']}"
        assert len(res["final_plan"]["creative_recommendations"]) >= 1


def test_10d_wilson_shrinkage_and_optimality_oracle() -> None:
    lo, hi = wilson_interval(1, 30)
    assert 0.0 < lo < 0.0334 < hi < 0.25
    eb = empirical_bayes_rate(1, 10, prior_rate=0.05, prior_strength=10.0)
    assert abs(eb - 0.075) < 1e-6

    tb = ToolBox()
    for cid in ("case_01", "case_82", "case_293", "case_442"):
        req = tb.get_request(cid)
        assert req is not None
        cands = build_candidate_evaluations(tb, req)
        for c in cands:
            vsegs = [s for d in c["deliveries"] for s in tb.get_video_segments(delivery_id=d["delivery_id"], as_of=req["as_of"])]
            clr, br, _ = evaluate_creative_clearance(req, c["ad"], c["active_limit"], vsegs)
            c["creative_cleared"] = clr
            c["creative_block_reasons"] = br
        allocs, unalloc, evaluated, diag = evaluate_candidates_and_allocate(req, cands)
        if diag["mode"] == "divisible_greedy":
            assert diag["optimality_verified"] is True
            bookable = [c for c in evaluated if c["is_bookable"]]
            ok, got_obj, best_obj = verify_allocation_optimality(req, bookable, allocs, parse_shared_ad_cap(req))
            assert ok and abs(got_obj - best_obj) < 1e-6
            assert all("uncertainty" in c for c in evaluated)


def test_10f_edge_cases_retry_backoff_and_resume_skip() -> None:
    tb = ToolBox()
    # Edge cases: zero budget/eligible blocked (case_34, case_639), contradictory/indivisible over-budget, missing outcome
    req_zero_budget = tb.get_request("case_34")
    assert req_zero_budget is not None
    cands = build_candidate_evaluations(tb, req_zero_budget)
    allocs, unalloc, _, diag = evaluate_candidates_and_allocate(req_zero_budget, cands)
    assert allocs == [] and unalloc == 0 and diag["mode"] == "zero_budget"

    # Zero eligible scopes synthetic
    synth_req = {**req_zero_budget, "budget_usd": 100.0}
    inelig_cands = [{**c, "scope": {**c["scope"], "eligible": 0}} for c in cands]
    allocs2, unalloc2, _, diag2 = evaluate_candidates_and_allocate(synth_req, inelig_cands)
    assert allocs2 == [] and unalloc2 == 100 and diag2["mode"] == "no_bookable_candidates"

    # Budget smaller than indivisible block price
    req_indiv = tb.get_request("case_63")
    assert req_indiv is not None
    cands_indiv = build_candidate_evaluations(tb, req_indiv)
    tiny_req = {**req_indiv, "budget_usd": 10.0}
    allocs3, unalloc3, _, _ = evaluate_candidates_and_allocate(tiny_req, cands_indiv)
    assert allocs3 == [] and unalloc3 == 10

    # Contradictory limits / zero remaining capacity
    contra_cands = [{**c, "active_limit": {"limit_id": "x", "max_spend_usd": 50.0, "remaining_capacity": 0}} for c in cands]
    allocs4, unalloc4, _, _ = evaluate_candidates_and_allocate(synth_req, contra_cands)
    assert allocs4 == [] and unalloc4 == 100

    # LLMClient retry with backoff succeeds on 2nd attempt after 503
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy-key"}, clear=False):
            client = LLMClient(mode="llm", provider="gemini", cache_path=td_p / "c.jsonl", usage_path=td_p / "u.jsonl", max_retries=2)
            http_503 = urllib.error.HTTPError("https://example.com", 503, "Busy", hdrs={}, fp=None)  # type: ignore[arg-type]
            with patch("agent.llm_client.time.sleep") as sleep_mock:
                with patch.object(client, "_dispatch_http", side_effect=[http_503, ('{"ok":true}', 10, 5, 0)]):
                    resp = client.generate_json("sys", "usr", case_id="case_01")
                    assert resp.parsed == {"ok": True}
                    sleep_mock.assert_called_once()

        # Resume skips already completed cases without calling orchestrator again
        t_dir = td_p / "traces"
        out_csv = td_p / "out.csv"
        run_batch(
            input_csv="sample_marketing_requests.csv",
            output_csv=str(out_csv),
            cases=["case_01", "case_02"],
            fresh=True,
            traces_dir=t_dir,
            usage_path=td_p / "u.jsonl",
            failed_path=td_p / "f.json",
        )
        with patch("run.CampaignOrchestrator.solve_case", side_effect=AssertionError("Should not rerun passed cases on resume!")):
            s2 = run_batch(
                input_csv="sample_marketing_requests.csv",
                output_csv=str(out_csv),
                cases=["case_01", "case_02"],
                resume=True,
                traces_dir=t_dir,
                usage_path=td_p / "u.jsonl",
                failed_path=td_p / "f.json",
            )
            assert s2["written_rows"] == 2 and s2["verifier_passed"] == 2


def test_10g_evaluator_negative_tests_and_independence() -> None:
    import ast
    eval_src = (CODE_DIR / "evaluation" / "run_eval.py").read_text(encoding="utf-8")
    tree = ast.parse(eval_src)
    imported_tops = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_tops.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_tops.add(node.module.split(".")[0])
    assert not (imported_tops & {"db", "tools", "analysis", "agent", "verify", "run"}), f"Evaluator circular import: {imported_tops}"

    raw = RawDataset.load(REPO_ROOT / "dataset")
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        out_csv = td_p / "s.csv"
        t_dir = td_p / "traces"
        run_batch(
            input_csv="marketing_requests.csv",
            output_csv=str(out_csv),
            cases=["case_36"],
            fresh=True,
            traces_dir=t_dir,
            usage_path=td_p / "u.jsonl",
            failed_path=td_p / "f.json",
        )
        req36 = next(r for r in csv.DictReader((REPO_ROOT / "dataset" / "marketing_requests.csv").open(encoding="utf-8")) if r["case_id"] == "case_36")
        row36 = next(csv.DictReader(out_csv.open(encoding="utf-8")))
        neg_results = run_negative_tests(raw, req36, row36, t_dir, td_p / "neg.md")
        assert len(neg_results) == 7
        for c in neg_results:
            assert c["verdict"] == "FAIL", f"{c['name']} was not FAIL: {c}"
            assert c["expected_issue"] in c["issues"], f"{c['name']} missing {c['expected_issue']}: {c['issues']}"


def test_media_catalog_100pct_and_disk_io_verified() -> None:
    from tools import describe_creative_frames, inspect_creative

    tb = ToolBox()
    cat = json.loads((CODE_DIR / "cache" / "media_catalog.json").read_text(encoding="utf-8"))
    assets = cat.get("assets", {})
    windows = cat.get("video_windows", {})
    used_media = sorted({p.strip() for a in tb.db.ads_by_id.values() for p in (a.get("media_path") or "").splitlines() if p.strip()})
    missing = [m for m in used_media if m not in assets and not any(k.startswith(f"{m}|") for k in windows)]
    assert missing == [], f"Uncataloged media paths: {missing}"

    # Verify real disk decode for image and video even when extract_frames=False
    img_info = inspect_creative("ad_71", toolbox=tb, extract_frames=False)
    assert img_info["media_verified"] is True
    assert img_info["media_stats"][0]["width"] > 0 and img_info["media_stats"][0]["height"] > 0
    img_desc = describe_creative_frames(img_info)
    assert img_desc["media_verified"] is True

    vid_info = inspect_creative("ad_14", toolbox=tb, extract_frames=False)
    assert vid_info["media_verified"] is True
    assert vid_info["media_stats"][0]["duration_seconds"] > 5.0
    assert len(vid_info["media_stats"][0]["sampled_timestamps_s"]) >= 3


def test_synthesis_grounding_and_conditional_reruns() -> None:
    tb = ToolBox()
    orch = CampaignOrchestrator(toolbox=tb, llm_client=LLMClient(mode="deterministic"), save_traces=False)

    # case_46 must explain delivery_1963 benchmark non-usability
    p46 = orch.solve_case("case_46", verifier_fn=verify_case_plan)
    assert p46["verification"]["passed"]
    assert "delivery_1963" in p46["final_plan"]["rationale"]

    # case_237 & case_303 must emit keep-visible creative recs
    for cid in ("case_237", "case_303"):
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["verification"]["passed"]
        assert len(res["final_plan"]["creative_recommendations"]) >= 1

    # case_412 has clean AB test -> conditional rerun skips redundant proposed test
    p412 = orch.solve_case("case_412", verifier_fn=verify_case_plan)
    assert p412["verification"]["passed"]
    assert [c["status"] for c in p412["final_plan"]["comparisons"]] == ["analyzed"]

    # case_52 & case_596 have contaminated AB tests -> propose clean rerun
    for cid in ("case_52", "case_596"):
        res = orch.solve_case(cid, verifier_fn=verify_case_plan)
        assert res["verification"]["passed"]
        assert sorted(c["status"] for c in res["final_plan"]["comparisons"]) == ["analyzed", "proposed"]
