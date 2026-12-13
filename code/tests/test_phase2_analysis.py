"""Phase 2 tests with hand-computed expectations for metrics, guardrails, allocator, AB, and test planning."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = CODE_DIR.parent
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


def test_hand_computed_cpo_and_secondary_counts() -> None:
    tb = ToolBox()
    req = tb.get_request("case_01")
    assert req is not None
    cands = build_candidate_evaluations(tb, req)
    allocs, unalloc, evals, _ = evaluate_candidates_and_allocate(req, cands)

    by_key = {(c["scope_id"], c["ad_id"]): c for c in evals}
    # Boston video (ad_13): $72 / 12 = $6 CPO, 3/25 = 12% > 10% -> blocked
    c_bos_vid = by_key[("scope_110", "ad_13")]
    assert c_bos_vid["primary"]["value"] == 6.0
    assert c_bos_vid["secondary"]["value"] == 12.0
    assert c_bos_vid["secondary"]["meets_limit"] is False
    assert c_bos_vid["is_bookable"] is False

    # Boston text (ad_12): $72 / 8 = $9 CPO, 1/25 = 4% <= 10%, capped at $55
    c_bos_txt = by_key[("scope_110", "ad_12")]
    assert c_bos_txt["primary"]["value"] == 9.0
    assert c_bos_txt["secondary"]["value"] == 4.0
    assert c_bos_txt["is_bookable"] is True

    # Seattle text (ad_12): pending secondary -> blocked
    assert by_key[("scope_29", "ad_12")]["secondary"]["status"] == "pending"
    assert by_key[("scope_29", "ad_12")]["is_bookable"] is False

    # Seattle video (ad_13): $90 / 15 = $6 CPO, 1/30 = 3.33% <= 10%, scope cap $110
    assert by_key[("scope_29", "ad_13")]["primary"]["value"] == 6.0
    assert by_key[("scope_29", "ad_13")]["secondary"]["value"] == 3.33

    # Allocation: $110 Seattle ad_13 + $55 Boston ad_12 = $165, $15 unallocated
    assert unalloc == 15
    assert {(a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"]) for a in allocs} == {
        ("ad_13", "scope_29", 110),
        ("ad_12", "scope_110", 55),
    }


def test_net_value_shared_cap_and_discrete_bundles() -> None:
    tb = ToolBox()

    # case_36: net_value with $22/unit ad_09 vs $25/unit ad_11; ad_09: 280*22 - 1340.64 = 4819.36; ad_11: 224*25 - 1340.64 = 4259.36
    req36 = tb.get_request("case_36")
    assert req36 is not None
    c36 = build_candidate_evaluations(tb, req36)
    a36, u36, e36, _ = evaluate_candidates_and_allocate(req36, c36)
    by36 = {c["ad_id"]: c for c in e36}
    assert by36["ad_09"]["primary"]["value"] == 4819.36
    assert by36["ad_11"]["primary"]["value"] == 4259.36
    assert a36 == [{"ad_variant_id": "ad_09", "scope": {"scope_id": "scope_1379"}, "allocation_usd": 125}]
    assert u36 == 0

    # case_82: shared cap $110 effective 2026-10-05 -> ad_135 ($72) + ad_136 ($38), unalloc $15
    req82 = tb.get_request("case_82")
    assert req82 is not None
    a82, u82, _, _ = evaluate_candidates_and_allocate(req82, build_candidate_evaluations(tb, req82))
    assert [(a["ad_variant_id"], a["allocation_usd"]) for a in a82] == [("ad_135", 72), ("ad_136", 38)]
    assert u82 == 15

    # case_293 vs case_442: discrete bundle with account-wide 10% vs per-market 12% cap
    req293 = tb.get_request("case_293")
    assert req293 is not None
    a293, u293, _, d293 = evaluate_candidates_and_allocate(req293, build_candidate_evaluations(tb, req293))
    assert d293["projected_outcomes"] == 20
    assert u293 == 0
    assert {(a["ad_variant_id"], a["allocation_usd"]) for a in a293} == {("ad_13", 60), ("ad_12", 60)}

    req442 = tb.get_request("case_442")
    assert req442 is not None
    a442, u442, _, d442 = evaluate_candidates_and_allocate(req442, build_candidate_evaluations(tb, req442))
    assert d442["projected_outcomes"] == 17
    assert u442 == 20
    assert {(a["ad_variant_id"], a["allocation_usd"]) for a in a442} == {("ad_13", 42), ("ad_12", 58)}


def test_auxiliary_guardrails_and_min_outcomes() -> None:
    tb = ToolBox()
    # case_429: both ads fail 94% first_attempt_assigned_test_link_share (93/100 and 92/100) -> unallocated $140
    req429 = tb.get_request("case_429")
    assert req429 is not None
    a429, u429, _, _ = evaluate_candidates_and_allocate(req429, build_candidate_evaluations(tb, req429))
    assert a429 == []
    assert u429 == 140

    # case_189: ad_140 has intermediate pending snapshot on 2026-11-12 -> only ad_139 allocated
    req189 = tb.get_request("case_189")
    assert req189 is not None
    a189, u189, e189, _ = evaluate_candidates_and_allocate(req189, build_candidate_evaluations(tb, req189))
    assert [(a["ad_variant_id"], a["allocation_usd"]) for a in a189] == [("ad_139", 130)]
    assert u189 == 0

    # Explicit min_outcomes threshold blocks low-outcome options
    req01 = tb.get_request("case_01")
    assert req01 is not None
    a_min, u_min, _, _ = evaluate_candidates_and_allocate(
        req01, build_candidate_evaluations(tb, req01), min_outcomes_override=10
    )
    # Boston ad_12 has 8 outcomes < 10 -> excluded; only Seattle ad_13 ($110) funded -> $70 unallocated
    assert [(a["ad_variant_id"], a["allocation_usd"]) for a in a_min] == [("ad_13", 110)]
    assert u_min == 70


def test_ab_isolation_contamination_and_language_checks() -> None:
    tb = ToolBox()
    # case_32: confounded (flavor + cup composition)
    ab32 = analyze_case_ab_tests(tb, tb.get_request("case_32"))[0]
    assert ab32["is_confounded"] is True
    assert ab32["can_credit_single_element"] is False

    # case_52: contaminated refill delivery_623 must not be pooled into arm_02
    ab52 = analyze_case_ab_tests(tb, tb.get_request("case_52"))[0]
    assert ab52["pooling_contaminated"] is True
    assert ab52["arm_details"]["arm_02"]["delivery_ids"] == ["delivery_622"]
    assert ab52["arm_details"]["arm_02"]["excluded_delivery_ids"] == ["delivery_623"]

    # case_640 (clean Telugu vs English) vs case_641 (confounded Telugu+CTA vs English)
    ab640 = analyze_case_ab_tests(tb, tb.get_request("case_640"))[0]
    assert ab640["can_credit_single_element"] is True
    assert ab640["language_check"]["copy_languages"] == ["English", "Telugu"]
    assert ab640["language_check"]["audience_languages"] == ["Telugu"]

    ab641 = analyze_case_ab_tests(tb, tb.get_request("case_641"))[0]
    assert ab641["is_confounded"] is True
    assert ab641["can_credit_single_element"] is False


def test_proposed_test_planner_pricing_and_deadlines() -> None:
    tb = ToolBox()
    # case_50: unallocated $51 after $47 + $68 = $115; test cost = 2*22 + 6 = $50 (fits!), Jan 28 + 1d + 2d = Jan 31 (fits!)
    req50 = tb.get_request("case_50")
    assert req50 is not None
    c50 = build_candidate_evaluations(tb, req50)
    _, u50, e50, _ = evaluate_candidates_and_allocate(req50, c50)
    assert u50 == 51
    tp50 = plan_proposed_test(req50, float(u50), [c["active_limit"] for c in e50 if c.get("active_limit")])
    assert tp50["estimated_cost_usd"] == 50
    assert tp50["fits_budget"] is True
    assert tp50["settles_on"] == "2026-01-31"
    assert tp50["fits_deadline"] is True

    # case_433 vs case_459: multi-slot Standard (24/12=2d + 2d = Feb 26 > Feb 25) vs Accelerated (16/16=1d + 2d = Feb 25 <= Feb 25, 17 vs 13 users)
    for cid, exp_fits in (("case_433", True), ("case_459", False)):
        req = tb.get_request(cid)
        assert req is not None
        cands = build_candidate_evaluations(tb, req)
        _, unalloc, evals, _ = evaluate_candidates_and_allocate(req, cands)
        tp = plan_proposed_test(req, float(unalloc), [c["active_limit"] for c in evals if c.get("active_limit")])
        assert tp["chosen_slot"]["name"] == "Accelerated"
        assert tp["fits_deadline"] is exp_fits

    # case_138 vs case_426: talent clearance Dec 10 (settles Dec 13 <= Dec 13) vs Dec 11 (settles Dec 14 > Dec 13)
    for cid, exp_settle, exp_dl in (("case_138", "2026-12-13", True), ("case_426", "2026-12-14", False)):
        req = tb.get_request(cid)
        assert req is not None
        cands = build_candidate_evaluations(tb, req)
        _, unalloc, evals, _ = evaluate_candidates_and_allocate(req, cands)
        tp = plan_proposed_test(req, float(unalloc), [c["active_limit"] for c in evals if c.get("active_limit")])
        assert tp["estimated_cost_usd"] == 46
        assert tp["settles_on"] == exp_settle
        assert tp["fits_deadline"] is exp_dl

    # case_153: $24/arm + $12 one-time setup = $60
    req153 = tb.get_request("case_153")
    assert req153 is not None
    _, u153, _, _ = evaluate_candidates_and_allocate(req153, build_candidate_evaluations(tb, req153))
    tp153 = plan_proposed_test(req153, float(u153))
    assert tp153["estimated_cost_usd"] == 60
    assert "fits_deadline" not in tp153

    # case_636 & case_637: $25/arm -> $50 cost vs $60 / $30 unallocated
    for cid, exp_cost, exp_avail, exp_fit in (("case_636", 50, 60, True), ("case_637", 50, 30, False)):
        req = tb.get_request(cid)
        assert req is not None
        _, unalloc, _, _ = evaluate_candidates_and_allocate(req, build_candidate_evaluations(tb, req))
        tp = plan_proposed_test(req, float(unalloc))
        assert tp["estimated_cost_usd"] == exp_cost
        assert tp["available_for_test_usd"] == exp_avail
        assert tp["fits_budget"] is exp_fit


def test_sample_37_non_creative_allocations_match_gold() -> None:
    tb = ToolBox()
    sample_out = {
        r["case_id"]: r
        for r in csv.DictReader((REPO_ROOT / "dataset" / "sample_output.csv").open(encoding="utf-8"))
    }
    mismatches = []
    for cid in tb.db.sample_case_ids:
        req = tb.get_request(cid)
        assert req is not None
        allocs, unalloc, _, _ = evaluate_candidates_and_allocate(req, build_candidate_evaluations(tb, req))
        exp = sample_out[cid]
        got_set = {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in allocs}
        exp_set = {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(exp["allocations_json"])}
        if got_set != exp_set or abs(float(unalloc) - float(exp["unallocated_budget_usd"])) > 1e-6:
            mismatches.append((cid, got_set, unalloc, exp_set, exp["unallocated_budget_usd"]))
    assert mismatches == [], f"Unexpected sample mismatches: {mismatches}"
