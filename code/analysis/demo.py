"""Demo CLI printing candidate rankings, metrics, allocations, and AB/test diagnostics."""

from __future__ import annotations

import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from analysis import (
    analyze_case_ab_tests,
    build_candidate_evaluations,
    build_decision_metrics,
    evaluate_candidates_and_allocate,
    plan_proposed_test,
)
from tools import ToolBox


def run_case_analysis(case_id: str) -> dict:
    tb = ToolBox()
    req = tb.get_request(case_id)
    if req is None:
        raise ValueError(f"Unknown case_id: {case_id}")
    raw_cands = build_candidate_evaluations(tb, req)
    allocs, unalloc, evaluated, solver_diag = evaluate_candidates_and_allocate(req, raw_cands)
    active_lims = [c["active_limit"] for c in evaluated if c.get("active_limit") is not None]
    ab_analysis = analyze_case_ab_tests(tb, req)
    test_plan = plan_proposed_test(req, float(unalloc), active_lims)

    ranking = [
        {
            "scope_id": c["scope_id"],
            "ad_id": c["ad_id"],
            "eligible": c["scope"].get("eligible") == 1,
            "is_bookable": c["is_bookable"],
            "block_reasons": c["block_reasons"],
            "spend_usd": c["spend_usd"],
            "qualifying_outcomes": c["qualifying_outcomes"],
            "primary": c["primary"],
            "secondary": c["secondary"],
            "efficiency_score": round(c["efficiency_score"], 6) if c["efficiency_score"] > -1e12 else None,
        }
        for c in sorted(evaluated, key=lambda x: (-x["efficiency_score"], x["scope_id"], x["ad_id"]))
    ]
    return {
        "case_id": case_id,
        "objective": req["objective"],
        "budget_usd": req["budget_usd"],
        "solver": solver_diag,
        "allocations": allocs,
        "unallocated_budget_usd": unalloc,
        "candidate_ranking": ranking,
        "decision_metrics": build_decision_metrics(evaluated),
        "ab_comparisons": ab_analysis,
        "proposed_test_plan": test_plan,
    }


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    case_id = args[0] if args else "case_01"
    print(json.dumps(run_case_analysis(case_id), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
