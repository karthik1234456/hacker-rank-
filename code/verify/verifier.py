"""Deterministic hard-constraint verifier implementing every check in PRD Section 4."""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

_CODE_DIR = Path(__file__).resolve().parent.parent
if str(_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(_CODE_DIR))

from analysis import parse_discrete_booking_options, parse_shared_ad_cap
from analysis.secondary import check_secondary_operator
from tools import ToolBox, describe_creative_frames, inspect_creative


def _err(code: str, field: str, message: str) -> dict[str, str]:
    return {"code": code, "field": field, "message": message}


def _parse_ts_range_seconds(reference: str) -> tuple[float, float] | None:
    m = re.search(r"(\d{2}):(\d{2}(?:\.\d+)?)\s*[–-]\s*(\d{2}):(\d{2}(?:\.\d+)?)", reference)
    if not m:
        return None
    t0 = int(m.group(1)) * 60.0 + float(m.group(2))
    t1 = int(m.group(3)) * 60.0 + float(m.group(4))
    return t0, t1


def _norm_ws(text: str) -> str:
    return " ".join(text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').split()).lower()


def verify_case_plan(
    toolbox: ToolBox,
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    plan: dict[str, Any],
    expected_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify budget, caps, eligibility, secondary guardrails, cutoff, JSON schema, and creative citations."""
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    db = toolbox.db
    as_of = request["as_of"]
    budget = float(request["budget_usd"])

    by_key: dict[tuple[str, str], dict[str, Any]] = {
        (c["scope_id"], c["ad_id"]): c for c in candidates
    }
    case_scope_ids = {s["scope_id"] for s in toolbox.get_scopes(request["case_id"])}
    case_del_ids = {d["delivery_id"] for c in candidates for d in c.get("deliveries", [])}
    campaign_ad_ids = {a["ad_id"] for a in db.ads_by_campaign.get(request["campaign_id"], [])}
    peer_ad_ids = {p["ad_id"] for p in db.ads_by_id.values() if p.get("ad_source") == "peer"}
    known_ad_ids = campaign_ad_ids | peer_ad_ids
    case_ab_ids = {
        ab["comparison_id"]
        for c in candidates
        for d in c.get("deliveries", [])
        for ab in db.ab_tests_by_delivery.get(d["delivery_id"], [])
        if ab["reported_on"] <= as_of
    }
    vis_by_ad: dict[str, str] = dict((expected_contract or {}).get("vision_summary_by_ad") or {})

    if expected_contract and expected_contract.get("llm_changed_allocations"):
        errors.append(
            _err(
                "LLM_ALLOCATION_OVERRIDE_ATTEMPT",
                "allocations_json",
                "LLM output attempted to alter deterministic locked allocations.",
            )
        )

    # 1. Budget & unallocated math + allocation schema & hard constraints
    allocs = plan.get("allocations")
    unalloc = plan.get("unallocated_budget_usd")
    if not isinstance(allocs, list):
        errors.append(_err("SCHEMA_ALLOCATIONS_TYPE", "allocations_json", "allocations must be a list"))
        allocs = []
    if not isinstance(unalloc, (int, float)):
        errors.append(_err("SCHEMA_UNALLOCATED_TYPE", "unallocated_budget_usd", "unallocated_budget_usd must be numeric"))
        unalloc = -1.0

    alloc_sum = 0.0
    scope_totals: dict[str, float] = defaultdict(float)
    shared_cap_info = parse_shared_ad_cap(request)
    shared_total = 0.0
    bundle_spec = parse_discrete_booking_options(request, candidates)

    for idx, a in enumerate(allocs):
        if not isinstance(a, dict):
            errors.append(_err("SCHEMA_ALLOC_ITEM", f"allocations_json[{idx}]", "Allocation entry must be a dict"))
            continue
        ad_id = a.get("ad_variant_id")
        scope_obj = a.get("scope")
        amt = a.get("allocation_usd")
        if not isinstance(ad_id, str) or not isinstance(scope_obj, dict) or not isinstance(scope_obj.get("scope_id"), str) or not isinstance(amt, (int, float)):
            errors.append(_err("SCHEMA_ALLOC_FIELDS", f"allocations_json[{idx}]", "Missing required allocation fields"))
            continue
        sid = scope_obj["scope_id"]
        amt_f = float(amt)
        alloc_sum += amt_f
        if amt_f <= 0:
            errors.append(_err("NON_POSITIVE_ALLOCATION", f"allocations_json[{idx}]", f"Non-positive allocation {amt_f} for ({sid}, {ad_id})"))
            continue

        cand = by_key.get((sid, ad_id))
        if cand is None:
            # Discrete bundle options (e.g. case_293) may specify an ad inside an eligible scope without historical deliveries
            sc = db.scopes_by_id.get(sid)
            ad_meta = db.ads_by_id.get(ad_id)
            if bundle_spec is None or sc is None or sc.get("case_id") != request["case_id"] or sc.get("eligible") != 1 or not ad_meta or ad_meta.get("ad_source") == "peer":
                errors.append(_err("UNKNOWN_PLACEMENT", f"allocations_json[{idx}]", f"Placement ({sid}, {ad_id}) not in eligible case deliveries"))
                continue
        else:
            if cand["scope"].get("eligible") != 1:
                errors.append(_err("INELIGIBLE_SCOPE", f"allocations_json[{idx}]", f"Scope {sid} is ineligible"))
            if cand.get("ad_source") == "peer":
                errors.append(_err("PEER_AD_FUNDED", f"allocations_json[{idx}]", f"Peer ad {ad_id} cannot be funded"))
            if not cand.get("creative_cleared", True):
                errors.append(_err("CREATIVE_GATE_FAILED", f"allocations_json[{idx}]", f"Creative clearance failed for ({sid}, {ad_id}): {cand.get('creative_block_reasons')}"))
            if cand.get("ad_cap_usd") is not None and amt_f > float(cand["ad_cap_usd"]) + 1e-6:
                errors.append(_err("AD_CAP_EXCEEDED", f"allocations_json[{idx}]", f"Allocation {amt_f} exceeds ad cap {cand['ad_cap_usd']}"))
            act_lim = cand.get("active_limit")
            if act_lim is not None and act_lim.get("remaining_capacity") is not None and int(act_lim["remaining_capacity"]) <= 0:
                errors.append(_err("NO_REMAINING_CAPACITY", f"allocations_json[{idx}]", f"No remaining capacity on ({sid}, {ad_id})"))
            if bundle_spec is None:
                if not cand["secondary_eval"]["passes_all"]:
                    errors.append(_err("SECONDARY_GUARDRAIL", f"allocations_json[{idx}]", f"({sid}, {ad_id}) fails secondary guardrail ({cand['secondary_eval']['verdict']})"))
                if not cand.get("is_bookable", True):
                    errors.append(_err("PLACEMENT_BLOCKED", f"allocations_json[{idx}]", f"Placement ({sid}, {ad_id}) is blocked: {cand.get('block_reasons')}"))

        scope_totals[sid] += amt_f
        if shared_cap_info and ad_id in shared_cap_info[0]:
            shared_total += amt_f

    if alloc_sum < -1e-6 or float(unalloc) < -1e-6:
        errors.append(_err("NEGATIVE_BUDGET", "unallocated_budget_usd", f"Negative budget value: alloc={alloc_sum}, unalloc={unalloc}"))
    if abs((alloc_sum + float(unalloc)) - budget) > 1e-4:
        errors.append(_err("BUDGET_MISMATCH", "unallocated_budget_usd", f"sum(allocations)={alloc_sum} + unalloc={unalloc} != budget={budget}"))

    for sid, tot in scope_totals.items():
        sc = db.scopes_by_id.get(sid)
        if sc and sc.get("max_spend_usd") is not None and tot > float(sc["max_spend_usd"]) + 1e-6:
            errors.append(_err("SCOPE_CAP_EXCEEDED", "allocations_json", f"Scope {sid} total {tot} exceeds cap {sc['max_spend_usd']}"))

    if shared_cap_info and shared_total > shared_cap_info[1] + 1e-6:
        errors.append(_err("SHARED_CAP_EXCEEDED", "allocations_json", f"Shared ad cap exceeded: {shared_total} > {shared_cap_info[1]}"))

    # Discrete bundle rollout-level secondary check
    if bundle_spec is not None and allocs:
        selected_legs = []
        for a in allocs:
            for opt in bundle_spec["options"]:
                for leg in opt["legs"]:
                    if leg["ad_id"] == a["ad_variant_id"] and leg["scope_id"] == a["scope"]["scope_id"] and abs(leg["spend"] - float(a["allocation_usd"])) < 1e-6:
                        selected_legs.append(leg)
                        break
        if selected_legs:
            tnum = sum(l["sec_num"] for l in selected_legs)
            tden = sum(l["sec_den"] for l in selected_legs)
            if tden <= 0 or not check_secondary_operator(100.0 * tnum / tden, request["secondary_operator"], float(request["secondary_limit_pct"])):
                errors.append(_err("BUNDLE_SECONDARY_FAILED", "allocations_json", f"Bundle combined secondary {tnum}/{tden} fails guardrail"))

    # 2. decision_metrics_json schema & recomputation against candidate evidence (10C)
    dm = plan.get("decision_metrics")
    if not isinstance(dm, list):
        errors.append(_err("SCHEMA_DECISION_METRICS", "decision_metrics_json", "decision_metrics must be a list"))
    else:
        for idx, item in enumerate(dm):
            if not isinstance(item, dict) or "primary" not in item or "secondary" not in item or "scope" not in item:
                errors.append(_err("SCHEMA_DM_ITEM", f"decision_metrics_json[{idx}]", "Missing primary/secondary/scope"))
                continue
            sid = item.get("scope", {}).get("scope_id")
            aid = item.get("ad_variant_id")
            cand = by_key.get((sid, aid))
            if cand is not None:
                exp_p = cand.get("primary", {})
                exp_s = cand.get("secondary", {})
                got_p = item.get("primary", {})
                got_s = item.get("secondary", {})
                if got_p.get("status") != exp_p.get("status") or got_s.get("status") != exp_s.get("status"):
                    errors.append(_err("METRIC_STATUS_MISMATCH", f"decision_metrics_json[{idx}]", f"Status mismatch for ({sid}, {aid})"))
                if exp_p.get("value") is not None and got_p.get("value") is not None:
                    if abs(float(got_p["value"]) - float(exp_p["value"])) > 0.02:
                        errors.append(_err("METRIC_VALUE_MISMATCH", f"decision_metrics_json[{idx}]", f"Primary value mismatch for ({sid}, {aid})"))
                if exp_s.get("value") is not None and got_s.get("value") is not None:
                    if abs(float(got_s["value"]) - float(exp_s["value"])) > 0.02:
                        errors.append(_err("METRIC_VALUE_MISMATCH", f"decision_metrics_json[{idx}]", f"Secondary value mismatch for ({sid}, {aid})"))

    # 3. comparisons_json schema, cutoff & claim integrity (10C)
    cmps = plan.get("comparisons")
    if not isinstance(cmps, list):
        errors.append(_err("SCHEMA_COMPARISONS", "comparisons_json", "comparisons must be a list"))
    else:
        for idx, c in enumerate(cmps):
            if not isinstance(c, dict):
                errors.append(_err("SCHEMA_COMP_ITEM", f"comparisons_json[{idx}]", "Comparison entry must be an object"))
                continue
            st = c.get("status")
            for lf in ("arms", "varied", "held_fixed"):
                if not isinstance(c.get(lf), list) or not all(isinstance(x, str) for x in c.get(lf, [])):
                    errors.append(_err("SCHEMA_COMP_LIST", f"comparisons_json[{idx}].{lf}", f"{lf} must be a list of strings"))
            arms_list = c.get("arms") or []
            if len(arms_list) < 2:
                errors.append(_err("COMP_ARMS_COUNT", f"comparisons_json[{idx}]", "Comparison must name both arms (>= 2)"))
            if st == "analyzed":
                cid = c.get("comparison_id")
                rows = db.ab_tests_by_id.get(cid or "", [])
                if not rows:
                    errors.append(_err("UNKNOWN_AB_TEST", f"comparisons_json[{idx}]", f"Unknown comparison_id {cid!r}"))
                elif any(r["reported_on"] > as_of for r in rows):
                    errors.append(_err("POST_CUTOFF_AB_TEST", f"comparisons_json[{idx}]", f"AB test {cid} has rows after {as_of}"))
                finding = str(c.get("finding") or "")
                if not finding:
                    errors.append(_err("MISSING_AB_FINDING", f"comparisons_json[{idx}]", "Analyzed comparison requires non-empty finding"))
                else:
                    fl = finding.lower()
                    if any(str(arm).lower() not in fl for arm in arms_list[:2]):
                        errors.append(_err("COMP_MISSING_ARM_IN_FINDING", f"comparisons_json[{idx}]", "Analyzed comparison finding must name both arms"))
                    ab_meta = expected_contract.get("ab_credit_map", {}) if expected_contract else {}
                    if cid in ab_meta and not ab_meta[cid]:
                        if any(p in fl for p in ("cleanly isolates", "credit single element", "single element caused")):
                            errors.append(_err("FALSE_AB_ISOLATION_CLAIM", f"comparisons_json[{idx}]", f"{cid} cannot isolate a single element due to confounding/contamination"))
            elif st == "proposed":
                if c.get("comparison_id") is not None:
                    errors.append(_err("PROPOSED_COMP_ID_NOT_NULL", f"comparisons_json[{idx}]", "Proposed comparison_id must be null"))
                if not (c.get("varied") or []):
                    errors.append(_err("COMP_MISSING_VARIED", f"comparisons_json[{idx}]", "Proposed comparison must specify varied element"))
                hf_join = " ".join(c.get("held_fixed") or []).lower()
                if not all(req_k in hf_join for req_k in ("audience", "placement", "offer")):
                    errors.append(_err("COMP_MISSING_HELD_FIXED", f"comparisons_json[{idx}]", "Proposed comparison held_fixed must include audience, placement, and offer"))
                drule = str(c.get("decision_rule") or "")
                if not drule:
                    errors.append(_err("MISSING_DECISION_RULE", f"comparisons_json[{idx}]", "Proposed comparison requires decision_rule"))
                elif request["secondary_metric"].lower() not in drule.lower():
                    errors.append(_err("COMP_MISSING_SECONDARY_RULE", f"comparisons_json[{idx}]", "decision_rule must specify secondary guardrail condition"))
                if c.get("estimated_cost_usd") is not None and c.get("available_for_test_usd") is not None and "fits_budget" in c:
                    exp_fit = float(c["available_for_test_usd"]) + 1e-6 >= float(c["estimated_cost_usd"])
                    if bool(c["fits_budget"]) != exp_fit:
                        errors.append(_err("TEST_BUDGET_FIT_MISMATCH", f"comparisons_json[{idx}]", "fits_budget contradicts cost vs available balance"))
            else:
                errors.append(_err("INVALID_COMP_STATUS", f"comparisons_json[{idx}]", f"Invalid comparison status {st!r}"))

    # 4. creative_recommendations_json schema & real citation verification
    crecs = plan.get("creative_recommendations")
    if not isinstance(crecs, list):
        errors.append(_err("SCHEMA_CREATIVE_RECS", "creative_recommendations_json", "creative_recommendations must be a list"))
    else:
        for idx, rec in enumerate(crecs):
            if not isinstance(rec, dict) or not rec.get("element") or not rec.get("proposed_change"):
                errors.append(_err("SCHEMA_CREATIVE_ITEM", f"creative_recommendations_json[{idx}]", "Missing element or proposed_change"))
                continue
            if "addressing (" in str(rec.get("proposed_change", "")):
                errors.append(_err("GENERIC_CREATIVE_ADVICE", f"creative_recommendations_json[{idx}]", "Creative proposed_change must be concrete, not generic question echo"))
            ad_id = rec.get("ad_variant_id")
            if ad_id is not None:
                if ad_id not in db.ads_by_id:
                    errors.append(_err("UNKNOWN_CREATIVE_AD", f"creative_recommendations_json[{idx}]", f"Unknown ad_variant_id {ad_id!r}"))
                elif ad_id not in campaign_ad_ids:
                    errors.append(_err("CROSS_CAMPAIGN_AD", f"creative_recommendations_json[{idx}]", f"Ad {ad_id} does not belong to {request['campaign_id']}"))

            src_id = rec.get("source_id")
            if src_id is not None:
                valid_src = (
                    src_id in db.ads_by_id
                    or src_id == request["campaign_id"]
                    or (src_id in db.video_segments_by_id and db.video_segments_by_id[src_id]["reported_on"] <= as_of)
                )
                if not valid_src:
                    errors.append(_err("INVALID_CREATIVE_SOURCE", f"creative_recommendations_json[{idx}]", f"Invalid or post-cutoff creative source_id {src_id!r}"))

            ref = rec.get("reference")
            if isinstance(ref, str) and ref.strip() and ad_id and ad_id in db.ads_by_id:
                ts_pair = _parse_ts_range_seconds(ref)
                if ts_pair is not None:
                    t0, t1 = ts_pair
                    if t0 < 0 or t1 <= t0:
                        errors.append(_err("INVALID_TIMESTAMP_RANGE", f"creative_recommendations_json[{idx}]", f"Invalid timestamp range {ref!r}"))
                    else:
                        # Check against video duration / video_segments bounds
                        cinfo = inspect_creative(ad_id, toolbox=toolbox, extract_frames=False)
                        max_seg_end = max((s["segment_end_ms"] / 1000.0 for s in db.video_segments_by_delivery.get(
                            next((d["delivery_id"] for c in candidates if c["ad_id"] == ad_id for d in c["deliveries"]), ""), []
                        )), default=None)
                        dur_limit = cinfo.get("duration_seconds") or max_seg_end
                        if dur_limit is None and (db.ads_by_id[ad_id].get("media_path") or "").endswith(".mp4"):
                            import cv2
                            mp = db.dataset_dir / db.ads_by_id[ad_id]["media_path"].splitlines()[0].strip()
                            if mp.exists():
                                cap = cv2.VideoCapture(str(mp))
                                fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                                cnt = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                                cap.release()
                                if fps > 0 and cnt > 0:
                                    dur_limit = cnt / fps
                        if dur_limit is not None and t1 > dur_limit + 0.5:
                            errors.append(_err("TIMESTAMP_EXCEEDS_VIDEO", f"creative_recommendations_json[{idx}]", f"Timestamp {ref} exceeds video length {dur_limit:.2f}s"))

                # Verify copy citations when element explicitly cites copy text and source_id is the ad itself
                el_low = rec["element"].lower()
                if src_id == ad_id and any(w in el_low for w in ("copy", "sentence", "headline", "caption")) and ts_pair is None:
                    ad_copy_norm = _norm_ws(db.ads_by_id[ad_id].get("ad_copy") or "")
                    ref_norm = _norm_ws(ref)
                    if len(ref_norm) >= 12 and ref_norm not in ad_copy_norm:
                        errors.append(_err("COPY_LINE_NOT_IN_AD", f"creative_recommendations_json[{idx}]", f"Cited copy {ref!r} not found in {ad_id}"))
            if isinstance(ref, str) and len(ref.strip()) >= 12:
                check_ad_id = src_id if (isinstance(src_id, str) and src_id in db.ads_by_id) else (ad_id if (isinstance(ad_id, str) and ad_id in db.ads_by_id) else None)
                if check_ad_id and _parse_ts_range_seconds(ref) is None and not (src_id == ad_id and any(w in str(rec.get("element", "")).lower() for w in ("copy", "sentence", "headline", "caption"))):
                    cinfo = inspect_creative(check_ad_id, toolbox=toolbox, extract_frames=False)
                    cdesc = describe_creative_frames(cinfo, question=request.get("question"))
                    asset_text = " ".join([
                        str(db.ads_by_id[check_ad_id].get("ad_copy") or ""),
                        str(db.ads_by_id[check_ad_id].get("brand") or ""),
                        str(db.ads_by_id[check_ad_id].get("cta") or ""),
                        str(cdesc.get("summary") or ""),
                        str(vis_by_ad.get(check_ad_id) or ""),
                    ]).lower()
                    ref_tokens = [w for w in re.findall(r"[a-z0-9]{4,}", ref.lower()) if w not in {"with", "from", "that", "this", "image", "height", "creative", "opening", "line", "frame", "still", "card", "shot"}]
                    if ref_tokens and not any(tok in asset_text for tok in ref_tokens):
                        errors.append(_err("CREATIVE_ASSET_MISMATCH", f"creative_recommendations_json[{idx}]", f"Creative reference {ref!r} lacks grounded overlap with asset {check_ad_id}"))

    # 4b. Contract alignment checks (required creative recs / proposed test / analyzed AB presence)
    if expected_contract is not None and isinstance(crecs, list):
        exp_has_crec = expected_contract.get("require_creative_rec")
        if exp_has_crec is True and not crecs:
            errors.append(_err("MISSING_CREATIVE_REC", "creative_recommendations_json", "Case requires a grounded creative recommendation"))
        elif exp_has_crec is False and crecs:
            errors.append(_err("UNEXPECTED_CREATIVE_REC", "creative_recommendations_json", "Case does not ask for creative recommendations"))
        exp_ts_ranges = expected_contract.get("expected_ts_ranges") or []
        if exp_ts_ranges and crecs:
            got_ts = _parse_ts_range_seconds(str(crecs[0].get("reference") or ""))
            if got_ts is None or not any(min(got_ts[1], e1) > max(got_ts[0], e0) for e0, e1 in exp_ts_ranges):
                errors.append(_err("MISSING_REQUIRED_VIDEO_TIMESTAMP", "creative_recommendations_json[0]", "Creative recommendation must cite an overlapping verified video timestamp range"))
        exp_crec_ads = expected_contract.get("expected_crec_ad_ids")
        if exp_crec_ads is not None and crecs:
            if crecs[0].get("ad_variant_id") not in exp_crec_ads:
                errors.append(_err("CREATIVE_AD_TARGET_MISMATCH", "creative_recommendations_json[0]", f"Expected ad_variant_id in {exp_crec_ads!r}, got {crecs[0].get('ad_variant_id')!r}"))
    if expected_contract is not None and isinstance(cmps, list):
        exp_prop = expected_contract.get("require_proposed_test")
        has_prop = any(isinstance(c, dict) and c.get("status") == "proposed" for c in cmps)
        if exp_prop is True and not has_prop:
            errors.append(_err("MISSING_PROPOSED_TEST", "comparisons_json", "Request requires a proposed A/B comparison"))
        elif exp_prop is False and has_prop:
            errors.append(_err("UNEXPECTED_PROPOSED_TEST", "comparisons_json", "Case should not propose a redundant/unrequested A/B test"))
        exp_ab_ids = set(expected_contract.get("analyzed_ab_ids") or [])
        got_ab_ids = {c.get("comparison_id") for c in cmps if isinstance(c, dict) and c.get("status") == "analyzed"}
        if exp_ab_ids and not exp_ab_ids.issubset(got_ab_ids):
            errors.append(_err("MISSING_ANALYZED_AB_TEST", "comparisons_json", f"Missing visible analyzed AB test(s): {sorted(exp_ab_ids - got_ab_ids)}"))

    # 5. evidence_refs_json existence, scope ownership, and cutoff compliance
    refs = plan.get("evidence_refs")
    if not isinstance(refs, list) or not refs:
        errors.append(_err("EMPTY_EVIDENCE_REFS", "evidence_refs_json", "evidence_refs_json must be a non-empty list"))
    else:
        for idx, ref in enumerate(refs):
            if not isinstance(ref, dict) or not ref.get("source_id") or not ref.get("detail"):
                errors.append(_err("MALFORMED_EVIDENCE_REF", f"evidence_refs_json[{idx}]", "Each evidence ref needs source_id and detail"))
                continue
            if len(str(ref["detail"]).strip()) < 8:
                errors.append(_err("TRIVIAL_EVIDENCE_DETAIL", f"evidence_refs_json[{idx}]", "Evidence ref detail must describe what it supports"))
            sid = str(ref["source_id"])
            if sid == request["case_id"] or sid == request["campaign_id"]:
                continue
            if sid in db.scopes_by_id:
                sc = db.scopes_by_id[sid]
                if sc.get("case_id") is not None and sc["case_id"] != request["case_id"]:
                    errors.append(_err("FOREIGN_SCOPE_REF", f"evidence_refs_json[{idx}]", f"Scope {sid} belongs to {sc['case_id']}"))
            elif sid in db.deliveries_by_id:
                d = db.deliveries_by_id[sid]
                if d["delivery_date"] > as_of:
                    errors.append(_err("POST_CUTOFF_DELIVERY", f"evidence_refs_json[{idx}]", f"Delivery {sid} date {d['delivery_date']} > {as_of}"))
                d_ad = db.ads_by_id.get(d["ad_id"])
                if sid not in case_del_ids and d["scope_id"] not in case_scope_ids and (not d_ad or d_ad["campaign_id"] != request["campaign_id"]):
                    errors.append(_err("UNRELATED_DELIVERY_REF", f"evidence_refs_json[{idx}]", f"Delivery {sid} unrelated to case/campaign"))
            elif sid in db.outcomes_by_id:
                rep = db.outcomes_by_id[sid]
                if rep["reported_on"] > as_of:
                    errors.append(_err("POST_CUTOFF_OUTCOME", f"evidence_refs_json[{idx}]", f"Outcome {sid} reported {rep['reported_on']} > {as_of}"))
            elif sid in db.secondary_by_id:
                srep = db.secondary_by_id[sid]
                if srep["reported_on"] > as_of:
                    errors.append(_err("POST_CUTOFF_SECONDARY", f"evidence_refs_json[{idx}]", f"Secondary {sid} reported {srep['reported_on']} > {as_of}"))
            elif sid in db.limits_by_id:
                lim = db.limits_by_id[sid]
                if lim["reported_on"] > as_of or lim["effective_on"] > as_of:
                    errors.append(_err("INACTIVE_LIMIT_REF", f"evidence_refs_json[{idx}]", f"Limit {sid} not active at {as_of} (rep={lim['reported_on']}, eff={lim['effective_on']})"))
            elif sid in db.ab_tests_by_id:
                if any(r["reported_on"] > as_of for r in db.ab_tests_by_id[sid]):
                    errors.append(_err("POST_CUTOFF_AB_REF", f"evidence_refs_json[{idx}]", f"AB test {sid} post-cutoff"))
            elif sid in db.video_segments_by_id:
                if db.video_segments_by_id[sid]["reported_on"] > as_of:
                    errors.append(_err("POST_CUTOFF_VIDEO_REF", f"evidence_refs_json[{idx}]", f"Video segment {sid} post-cutoff"))
            elif sid in db.ads_by_id:
                if sid not in campaign_ad_ids:
                    errors.append(_err("FOREIGN_AD_REF", f"evidence_refs_json[{idx}]", f"Ad {sid} not in {request['campaign_id']}"))
            else:
                errors.append(_err("UNKNOWN_SOURCE_ID", f"evidence_refs_json[{idx}]", f"Unknown source_id {sid!r}"))

    # 6. Rationale non-empty, entity citation validity & contradiction guards
    rat = plan.get("rationale")
    if not isinstance(rat, str) or not rat.strip():
        errors.append(_err("EMPTY_RATIONALE", "rationale", "Rationale must be non-empty"))
    else:
        rl = rat.lower()
        if float(unalloc) > 0 and budget > 0:
            if not any(w in rl for w in ("unallocated", "reserve", "cap", "pending", "unavailable", "limit", "leave", "remaining", "shortfall", "budget", "hold")):
                errors.append(_err("MISSING_RESERVE_EXPLANATION", "rationale", "Rationale must explain unallocated budget or missing/blocked evidence"))
            if any(p in rl for p in ("no unallocated budget", "entire budget is allocated")) or re.search(r"\bzero unallocated\b|\$0(?:\.00)?\s+unallocated\b", rl):
                errors.append(_err("RATIONALE_CONTRADICTS_UNALLOCATED", "rationale", f"Rationale claims zero unallocated budget when ${unalloc:g} remains unallocated"))
        if allocs:
            funded_ads = [str(a["ad_variant_id"]) for a in allocs if isinstance(a, dict) and a.get("ad_variant_id")]
            if funded_ads and not any(ad_s in rat for ad_s in funded_ads):
                errors.append(_err("RATIONALE_OMITS_FUNDED_AD", "rationale", f"Rationale must reference funded ad(s) {funded_ads}"))
        if expected_contract and expected_contract.get("ab_credit_map"):
            if any(not ok for ok in expected_contract["ab_credit_map"].values()):
                if any(p in rl for p in ("cleanly isolates", "credit single element", "single element caused")):
                    errors.append(_err("FALSE_AB_ISOLATION_CLAIM", "rationale", "Rationale claims single-element AB isolation on confounded/contaminated test"))

        # Reject invented / cross-campaign ad, scope, or AB IDs in drafted prose
        text_blobs = [rat]
        for c in (cmps if isinstance(cmps, list) else []):
            if isinstance(c, dict):
                text_blobs.append(str(c.get("finding") or ""))
                text_blobs.append(str(c.get("decision_rule") or ""))
        for rec in (crecs if isinstance(crecs, list) else []):
            if isinstance(rec, dict):
                text_blobs.append(str(rec.get("proposed_change") or ""))
                text_blobs.append(str(rec.get("reason") or ""))
        combined_text = "\n".join(text_blobs)
        for bad_ad in re.findall(r"\bad_\d+\b", combined_text):
            if bad_ad not in known_ad_ids:
                errors.append(_err("UNKNOWN_AD_CITATION", "rationale", f"Text cites {bad_ad} which does not exist in campaign/peer assets"))
        for bad_sc in re.findall(r"\bscope_\d+\b", combined_text):
            if bad_sc not in case_scope_ids:
                errors.append(_err("UNKNOWN_SCOPE_CITATION", "rationale", f"Text cites {bad_sc} outside case scopes"))
        for bad_ab in re.findall(r"\bab[-_]test_\d+\b", combined_text):
            if case_ab_ids and bad_ab not in case_ab_ids:
                errors.append(_err("UNKNOWN_AB_CITATION", "rationale", f"Text cites {bad_ab} outside case AB tests"))

    return {
        "case_id": request["case_id"],
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
    }
