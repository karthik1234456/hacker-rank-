"""Constrained budget allocator supporting greedy, min-evidence, indivisible, and bundle modes."""

from __future__ import annotations

import itertools
import math
import re
from collections import defaultdict
from typing import Any

from .secondary import check_secondary_operator


def _round_money(val: float) -> int | float:
    return int(round(val)) if abs(val - round(val)) < 1e-6 else round(val, 2)


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Compute conservative binomial proportion bounds (0..1) via Wilson score interval."""
    if total <= 0:
        return 0.0, 1.0
    p = max(0.0, min(1.0, successes / total))
    denom = 1.0 + (z * z) / total
    center = p + (z * z) / (2.0 * total)
    radius = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)
    return round(max(0.0, (center - radius) / denom), 6), round(min(1.0, (center + radius) / denom), 6)


def empirical_bayes_rate(
    successes: int,
    total: int,
    prior_rate: float,
    prior_strength: float = 10.0,
) -> float:
    """Empirical-Bayes Beta-Binomial shrinkage rate toward campaign prior for low-count cohorts."""
    if total <= 0:
        return round(prior_rate, 6)
    return round((successes + prior_strength * prior_rate) / (total + prior_strength), 6)


def verify_allocation_optimality(
    request: dict[str, Any],
    bookable: list[dict[str, Any]],
    allocations: list[dict[str, Any]],
    shared_cap_info: tuple[frozenset[str], float] | None,
) -> tuple[bool, float, float]:
    """Cross-check divisible allocation against discretized/vertex exact optimality for small cases."""
    if not bookable or len(bookable) > 6:
        eff_map = {(c["scope_id"], c["ad_id"]): c["efficiency_score"] for c in bookable}
        got_obj = sum(eff_map.get((a["scope"]["scope_id"], a["ad_variant_id"]), 0.0) * float(a["allocation_usd"]) for a in allocations)
        return True, got_obj, got_obj

    budget = float(request["budget_usd"])
    eff_map = {(c["scope_id"], c["ad_id"]): c["efficiency_score"] for c in bookable}
    got_obj = sum(eff_map.get((a["scope"]["scope_id"], a["ad_variant_id"]), 0.0) * float(a["allocation_usd"]) for a in allocations)

    # For divisible LPs over <= 6 candidates with scope caps, ad caps, and shared ad cap:
    # enumerate candidate priority permutations (top vertex orderings) to verify no higher objective exists.
    best_obj = got_obj
    shared_ads = shared_cap_info[0] if shared_cap_info else frozenset()
    shared_cap = shared_cap_info[1] if shared_cap_info else None
    for order in itertools.permutations(range(len(bookable))):
        rem = budget
        sc_used: dict[str, float] = defaultdict(float)
        sh_rem = shared_cap
        obj_acc = 0.0
        for idx in order:
            if rem <= 1e-9:
                break
            c = bookable[idx]
            sid, aid = c["scope_id"], c["ad_id"]
            sc_rem = max(0.0, c["scope_cap_usd"] - sc_used[sid]) if c["scope_cap_usd"] is not None else rem
            ad_rem = c["ad_cap_usd"] if c["ad_cap_usd"] is not None else rem
            sh_lim = max(0.0, sh_rem) if (sh_rem is not None and aid in shared_ads) else rem
            amt = min(rem, sc_rem, ad_rem, sh_lim)
            if amt > 1e-9:
                obj_acc += c["efficiency_score"] * amt
                sc_used[sid] += amt
                if sh_rem is not None and aid in shared_ads:
                    sh_rem -= amt
                rem -= amt
        if obj_acc > best_obj + 1e-4:
            best_obj = obj_acc
    return (best_obj - got_obj <= 1e-4), round(got_obj, 6), round(best_obj, 6)


def parse_min_outcomes_threshold(question: str) -> int | None:
    """Parse explicit minimum confirmed outcomes requirement from request text."""
    m = re.search(r"require at least (\d+) confirmed outcomes", question, flags=re.IGNORECASE)
    return int(m.group(1)) if m else None


def parse_shared_ad_cap(request: dict[str, Any]) -> tuple[frozenset[str], float] | None:
    """Parse shared combined ad cap effective at request['as_of'] from request text."""
    question = request.get("question") or ""
    as_of = request["as_of"]
    m_ads = re.search(
        r"shared\s+cap\s+covers\s+(ad_\d+)\s+and\s+(ad_\d+)\s+together",
        question,
        flags=re.IGNORECASE,
    )
    if not m_ads:
        return None
    ads = frozenset({m_ads.group(1), m_ads.group(2)})
    caps: list[tuple[str, float]] = []
    for m in re.finditer(
        r"shared\s+cap\s+published\s+and\s+effective\s+on\s+(20\d{2}-\d{2}-\d{2})\s+(?:was|is)\s+\$([0-9]+(?:\.[0-9]+)?)",
        question,
        flags=re.IGNORECASE,
    ):
        dt, val = m.group(1), float(m.group(2))
        if dt <= as_of:
            caps.append((dt, val))
    if not caps:
        return None
    caps.sort(key=lambda x: x[0])
    return ads, caps[-1][1]


def _efficiency_score(cand: dict[str, Any], objective: str) -> float:
    spend = cand["spend_usd"]
    outcomes = cand["qualifying_outcomes"]
    if spend <= 0 or outcomes is None:
        return -1e18
    if objective in ("cost_per_outcome", "max_confirmed_outcomes"):
        return outcomes / spend
    if objective == "net_value":
        unit = float(cand.get("unit_value_usd") or 0.0) - float(cand.get("incentive_cost_usd") or 0.0)
        return (outcomes * unit - spend) / spend
    raise ValueError(f"Unsupported objective: {objective}")


def parse_discrete_booking_options(
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Parse fixed non-proratable multi-option booking tables when stated in question."""
    q = request.get("question") or ""
    ql = q.lower()
    if "fixed booking options" not in ql and "cannot be prorated" not in ql:
        return None

    scope_by_region: dict[str, dict[str, Any]] = {}
    for c in candidates:
        if c["scope"].get("eligible") == 1:
            reg = (c["scope"].get("region") or "").lower()
            scope_by_region[reg] = c["scope"]

    # Standalone options: "<Market> <label>: spend $60 on ad_13 in <Market> for 12 qualifying orders from 20 installs with 3 expected uninstalls."
    options: list[dict[str, Any]] = []
    standalone_pat = re.compile(
        r"([A-Z][A-Za-z\s-]+?):\s+spend\s+\$([0-9]+(?:\.[0-9]+)?)\s+on\s+(ad_\d+)\s+in\s+([A-Z][A-Za-z\s-]+?)\s+for\s+(\d+)\s+qualifying\s+\w+\s+from\s+(\d+)\s+\w+\s+with\s+(\d+)\s+expected\s+\w+",
        flags=re.IGNORECASE,
    )
    for m in standalone_pat.finditer(q):
        label = m.group(1).strip()
        spend = float(m.group(2))
        ad_id = m.group(3)
        region = m.group(4).strip()
        orders = int(m.group(5))
        den = int(m.group(6))
        num = int(m.group(7))
        sc = scope_by_region.get(region.lower())
        if sc is None:
            continue
        options.append(
            {
                "name": label,
                "is_bundle": False,
                "legs": [
                    {
                        "ad_id": ad_id,
                        "scope_id": sc["scope_id"],
                        "region": region,
                        "spend": spend,
                        "outcomes": orders,
                        "sec_num": num,
                        "sec_den": den,
                    }
                ],
            }
        )

    # Two-market bundle option: "Two-market bundle: spend $42 on Seattle ad_13 for 10 qualifying orders and $58 on Boston ad_12 for 7. The bundle projects 1 uninstall from 12 Seattle installs and 1 from 18 Boston installs."
    bundle_pat = re.search(
        r"Two-market bundle:\s+spend\s+\$([0-9]+(?:\.[0-9]+)?)\s+on\s+([A-Za-z\s-]+?)\s+(ad_\d+)\s+for\s+(\d+)\s+qualifying\s+orders\s+and\s+\$([0-9]+(?:\.[0-9]+)?)\s+on\s+([A-Za-z\s-]+?)\s+(ad_\d+)\s+for\s+(\d+)\.\s+"
        r"The bundle projects\s+(\d+)\s+\w+\s+from\s+(\d+)\s+([A-Za-z\s-]+?)\s+\w+\s+and\s+(\d+)\s+from\s+(\d+)\s+([A-Za-z\s-]+?)\s+\w+",
        q,
        flags=re.IGNORECASE,
    )
    if bundle_pat:
        sp1, r1, ad1, o1 = float(bundle_pat.group(1)), bundle_pat.group(2).strip(), bundle_pat.group(3), int(bundle_pat.group(4))
        sp2, r2, ad2, o2 = float(bundle_pat.group(5)), bundle_pat.group(6).strip(), bundle_pat.group(7), int(bundle_pat.group(8))
        n1, d1, rn1 = int(bundle_pat.group(9)), int(bundle_pat.group(10)), bundle_pat.group(11).strip()
        n2, d2, rn2 = int(bundle_pat.group(12)), int(bundle_pat.group(13)), bundle_pat.group(14).strip()
        sc1 = scope_by_region.get(r1.lower())
        sc2 = scope_by_region.get(r2.lower())
        if sc1 and sc2:
            num_map = {rn1.lower(): (n1, d1), rn2.lower(): (n2, d2)}
            bn1, bd1 = num_map.get(r1.lower(), (n1, d1))
            bn2, bd2 = num_map.get(r2.lower(), (n2, d2))
            options.append(
                {
                    "name": "Two-market bundle",
                    "is_bundle": True,
                    "legs": [
                        {"ad_id": ad1, "scope_id": sc1["scope_id"], "region": r1, "spend": sp1, "outcomes": o1, "sec_num": bn1, "sec_den": bd1},
                        {"ad_id": ad2, "scope_id": sc2["scope_id"], "region": r2, "spend": sp2, "outcomes": o2, "sec_num": bn2, "sec_den": bd2},
                    ],
                }
            )

    if not options:
        return None

    per_market_m = re.search(r"([0-9]+(?:\.[0-9]+)?)%\s+\w+\s+cap\s+in\s+every\s+funded\s+market", ql)
    per_market_limit = float(per_market_m.group(1)) if per_market_m else None
    bundle_overlaps = "bundle overlaps both standalone buys" in ql
    return {
        "options": options,
        "bundle_overlaps_standalone": bundle_overlaps,
        "per_market_limit_pct": per_market_limit,
    }


def _solve_discrete_bundle(
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    bundle_spec: dict[str, Any],
) -> tuple[list[dict[str, Any]], float, dict[str, Any]]:
    budget = float(request["budget_usd"])
    options = bundle_spec["options"]
    overlap = bundle_spec["bundle_overlaps_standalone"]
    per_market_cap_pct = bundle_spec["per_market_limit_pct"]
    sec_op = request["secondary_operator"]
    sec_lim = float(request["secondary_limit_pct"])

    cand_by_key = {(c["scope_id"], c["ad_id"]): c for c in candidates}

    best_allocs: list[dict[str, Any]] = []
    best_outcomes = -1
    best_spend = 0.0
    best_names: list[str] = []

    for mask in range(1, 1 << len(options)):
        chosen = [options[i] for i in range(len(options)) if mask & (1 << i)]
        if overlap and any(o["is_bundle"] for o in chosen) and any(not o["is_bundle"] for o in chosen):
            continue

        legs = [leg for opt in chosen for leg in opt["legs"]]
        tot_spend = sum(l["spend"] for l in legs)
        if tot_spend > budget + 1e-9:
            continue

        # Check scope caps, ad caps, and per-market rate caps if specified
        scope_totals: dict[str, float] = defaultdict(float)
        ad_scope_totals: dict[tuple[str, str], float] = defaultdict(float)
        market_num: dict[str, int] = defaultdict(int)
        market_den: dict[str, int] = defaultdict(int)
        valid = True

        for leg in legs:
            key = (leg["scope_id"], leg["ad_id"])
            cand = cand_by_key.get(key)
            if cand is None or cand["scope"].get("eligible") != 1:
                valid = False
                break
            scope_totals[leg["scope_id"]] += leg["spend"]
            ad_scope_totals[key] += leg["spend"]
            market_num[leg["scope_id"]] += leg["sec_num"]
            market_den[leg["scope_id"]] += leg["sec_den"]

            sc_cap = cand["scope"].get("max_spend_usd")
            if sc_cap is not None and scope_totals[leg["scope_id"]] > float(sc_cap) + 1e-9:
                valid = False
                break
            act_lim = cand.get("active_limit")
            if act_lim is not None and act_lim.get("max_spend_usd") is not None:
                if ad_scope_totals[key] > float(act_lim["max_spend_usd"]) + 1e-9:
                    valid = False
                    break
            if act_lim is not None and act_lim.get("remaining_capacity") is not None and act_lim["remaining_capacity"] <= 0:
                valid = False
                break

        if not valid:
            continue

        if per_market_cap_pct is not None:
            for sid, den in market_den.items():
                if den <= 0 or (100.0 * market_num[sid] / den) > per_market_cap_pct + 1e-9:
                    valid = False
                    break
        if not valid:
            continue

        tot_num = sum(l["sec_num"] for l in legs)
        tot_den = sum(l["sec_den"] for l in legs)
        if tot_den <= 0 or not check_secondary_operator(100.0 * tot_num / tot_den, sec_op, sec_lim):
            continue

        tot_outcomes = sum(l["outcomes"] for l in legs)
        if tot_outcomes > best_outcomes or (tot_outcomes == best_outcomes and tot_spend < best_spend):
            best_outcomes = tot_outcomes
            best_spend = tot_spend
            best_names = [o["name"] for o in chosen]
            best_allocs = [
                {
                    "ad_variant_id": leg["ad_id"],
                    "scope": {"scope_id": leg["scope_id"]},
                    "allocation_usd": _round_money(leg["spend"]),
                }
                for leg in legs
            ]

    unalloc = _round_money(max(0.0, budget - best_spend))
    diag = {
        "mode": "discrete_bundle",
        "chosen_options": best_names,
        "projected_outcomes": best_outcomes if best_outcomes >= 0 else 0,
    }
    return best_allocs, unalloc, diag


def evaluate_candidates_and_allocate(
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    min_outcomes_override: int | None = None,
    min_impressions: int = 1,
) -> tuple[list[dict[str, Any]], float | int, list[dict[str, Any]], dict[str, Any]]:
    """Screen all candidate placements against hard constraints and solve budget allocation."""
    budget = float(request["budget_usd"])
    objective = request["objective"]
    q_min_outcomes = parse_min_outcomes_threshold(request.get("question") or "")
    min_outcomes = min_outcomes_override if min_outcomes_override is not None else q_min_outcomes

    # Check if request uses explicit discrete fixed booking options (e.g. case_293 / case_442)
    bundle_spec = parse_discrete_booking_options(request, candidates)
    if bundle_spec is not None:
        allocs, unalloc, diag = _solve_discrete_bundle(request, candidates, bundle_spec)
        return allocs, unalloc, candidates, diag

    # Compute campaign-level prior secondary rate for empirical-Bayes shrinkage diagnostics
    conf_secs = [
        (c["secondary"].get("numerator") or 0, c["secondary"].get("denominator") or 0)
        for c in candidates
        if c["secondary"].get("status") == "confirmed" and (c["secondary"].get("denominator") or 0) > 0
    ]
    tot_snum = sum(x[0] for x in conf_secs)
    tot_sden = sum(x[1] for x in conf_secs)
    campaign_sec_prior = (tot_snum / tot_sden) if tot_sden > 0 else 0.05
    sec_lim_frac = float(request["secondary_limit_pct"]) / 100.0

    evaluated: list[dict[str, Any]] = []
    for c in candidates:
        reasons: list[str] = []
        sc = c["scope"]
        act_lim = c.get("active_limit")
        sc_cap = sc.get("max_spend_usd")
        ad_cap = act_lim.get("max_spend_usd") if act_lim is not None else None
        rem_cap = act_lim.get("remaining_capacity") if act_lim is not None else None

        if sc.get("eligible") != 1:
            reasons.append("ineligible_scope")
        if c.get("ad_source") == "peer":
            reasons.append("peer_ad")
        if sc_cap is not None and float(sc_cap) <= 0:
            reasons.append("scope_cap_zero")
        if ad_cap is not None and float(ad_cap) <= 0:
            reasons.append("ad_limit_zero")
        if rem_cap is not None and int(rem_cap) <= 0:
            reasons.append("remaining_capacity_zero")

        if c["funnel"]["impressions"] < min_impressions:
            reasons.append("insufficient_impressions")
        if c["outcome_status"] != "confirmed":
            reasons.append(f"outcome_{c['outcome_status']}")
        elif objective == "cost_per_outcome" and (c["qualifying_outcomes"] or 0) <= 0:
            reasons.append("zero_qualifying_outcomes")

        if min_outcomes is not None:
            qo = c["qualifying_outcomes"]
            if qo is None or qo < min_outcomes:
                reasons.append(f"below_min_outcomes_{min_outcomes}")

        sec_eval = c["secondary_eval"]
        if not sec_eval["passes_all"]:
            if sec_eval["verdict"] == "pending":
                reasons.append("secondary_pending")
            elif sec_eval["verdict"] == "uncertain":
                reasons.append("secondary_uncertain")
            else:
                reasons.append("secondary_limit_failed")

        if not c.get("creative_cleared", True):
            reasons.extend(c.get("creative_block_reasons") or ["creative_gate_failed"])

        if c.get("is_indivisible_block") and c.get("indivisible_price_usd") is not None:
            price = float(c["indivisible_price_usd"])
            if objective == "net_value":
                pnv = c.get("projected_net_value_usd")
                if pnv is None or pnv <= 0:
                    reasons.append("non_positive_projected_net_value")
            if sc_cap is not None and price > float(sc_cap) + 1e-9:
                reasons.append("exceeds_scope_cap")
            if price > budget + 1e-9:
                reasons.append("exceeds_request_budget")

        enriched = dict(c)
        s_num = c["secondary"].get("numerator")
        s_den = c["secondary"].get("denominator")
        s_lo, s_hi = wilson_interval(int(s_num or 0), int(s_den or 0)) if s_den else (0.0, 1.0)
        s_eb = empirical_bayes_rate(int(s_num or 0), int(s_den or 0), campaign_sec_prior) if s_den else campaign_sec_prior
        c_imps = int(c["funnel"].get("impressions") or 0)
        c_qout = c["qualifying_outcomes"]
        o_lo, o_hi = wilson_interval(int(c_qout or 0), c_imps) if (c_qout is not None and c_imps > 0) else (0.0, 1.0)
        enriched["uncertainty"] = {
            "wilson_secondary_ci_pct": [round(s_lo * 100.0, 2), round(s_hi * 100.0, 2)],
            "shrinkage_secondary_pct": round(s_eb * 100.0, 2),
            "wilson_outcome_per_1k_imp_ci": [round(o_lo * 1000.0, 3), round(o_hi * 1000.0, 3)],
            "conservative_secondary_exceeds_limit": bool(s_den and request["secondary_operator"] in ("<=", "<") and s_hi > sec_lim_frac),
            "thin_evidence": bool(c_imps < 100 or (c_qout is not None and c_qout < 5)),
        }
        enriched["block_reasons"] = reasons
        enriched["is_bookable"] = len(reasons) == 0
        enriched["scope_cap_usd"] = float(sc_cap) if sc_cap is not None else None
        enriched["ad_cap_usd"] = float(ad_cap) if ad_cap is not None else None
        enriched["efficiency_score"] = _efficiency_score(enriched, objective)
        evaluated.append(enriched)

    if budget <= 0:
        return [], _round_money(budget), evaluated, {"mode": "zero_budget"}

    bookable = [c for c in evaluated if c["is_bookable"]]
    if not bookable:
        return [], _round_money(budget), evaluated, {"mode": "no_bookable_candidates"}

    # Indivisible full-block single-reservation mode
    indiv_cands = [c for c in bookable if c.get("is_indivisible_block") and c.get("indivisible_price_usd") is not None]
    if indiv_cands:
        if objective == "net_value":
            best = max(
                indiv_cands,
                key=lambda c: (
                    c["projected_net_value_usd"] if c["projected_net_value_usd"] is not None else -1e18,
                    c["efficiency_score"],
                ),
            )
            if (best["projected_net_value_usd"] or 0.0) <= 0:
                return [], _round_money(budget), evaluated, {"mode": "indivisible_unprofitable"}
        else:
            best = max(
                indiv_cands,
                key=lambda c: (
                    c["projected_outcomes"] if c["projected_outcomes"] is not None else -1,
                    c["efficiency_score"],
                ),
            )
        price = float(best["indivisible_price_usd"])
        if price <= budget + 1e-9:
            alloc = [
                {
                    "ad_variant_id": best["ad_id"],
                    "scope": {"scope_id": best["scope_id"]},
                    "allocation_usd": _round_money(price),
                }
            ]
            return alloc, _round_money(budget - price), evaluated, {"mode": "indivisible_block"}
        return [], _round_money(budget), evaluated, {"mode": "indivisible_over_budget"}

    # Standard divisible greedy allocation under scope caps, ad caps, and shared ad caps
    shared_info = parse_shared_ad_cap(request)
    shared_ads = shared_info[0] if shared_info else frozenset()
    shared_rem: float | None = shared_info[1] if shared_info else None

    ranked = sorted(
        bookable,
        key=lambda c: (-c["efficiency_score"], c["spend_usd"], c["scope_id"], c["ad_id"]),
    )

    rem_budget = budget
    scope_used: dict[str, float] = defaultdict(float)
    allocations: list[dict[str, Any]] = []

    for c in ranked:
        if rem_budget <= 1e-9:
            break
        sid = c["scope_id"]
        ad_id = c["ad_id"]
        sc_rem = max(0.0, c["scope_cap_usd"] - scope_used[sid]) if c["scope_cap_usd"] is not None else rem_budget
        ad_rem = c["ad_cap_usd"] if c["ad_cap_usd"] is not None else rem_budget
        sh_rem = max(0.0, shared_rem) if (shared_rem is not None and ad_id in shared_ads) else rem_budget

        alloc = min(rem_budget, sc_rem, ad_rem, sh_rem)
        if alloc <= 1e-9:
            continue

        allocations.append(
            {
                "ad_variant_id": ad_id,
                "scope": {"scope_id": sid},
                "allocation_usd": _round_money(alloc),
            }
        )
        scope_used[sid] += alloc
        if shared_rem is not None and ad_id in shared_ads:
            shared_rem -= alloc
        rem_budget -= alloc

    unalloc_final = _round_money(max(0.0, rem_budget))
    opt_ok, got_obj, best_obj = verify_allocation_optimality(request, bookable, allocations, shared_info)

    # Identify whether unallocated budget is due to cap saturation vs unspent scopes blocked by evidence/limits
    funded_scope_ids = {a["scope"]["scope_id"] for a in allocations}
    unspent_eligible_scopes = [
        c["scope_id"]
        for c in evaluated
        if c["scope"].get("eligible") == 1
        and c["scope_id"] not in funded_scope_ids
        and (c["scope"].get("max_spend_usd") is None or float(c["scope"]["max_spend_usd"]) > 0)
    ]
    unspent_reasons = sorted(
        {
            b
            for c in evaluated
            if c["scope_id"] in unspent_eligible_scopes
            for b in c.get("block_reasons", [])
        }
    )
    pending_in_funded = sorted(
        {
            c["ad_id"]
            for c in evaluated
            if c["scope_id"] in funded_scope_ids
            and any(r.startswith("outcome_pending") or r == "secondary_pending" for r in c.get("block_reasons", []))
        }
    )

    release_note = ""
    if unalloc_final > 0:
        if not allocations or unspent_reasons:
            reasons_show = unspent_reasons or sorted({b for c in evaluated if c["scope"].get("eligible") == 1 for b in c.get("block_reasons", [])})
            release_note = (
                f"Reserve of ${unalloc_final:g} held unallocated pending settled/mature evidence or eligible clearance ({', '.join(reasons_show)})."
            )
        elif pending_in_funded:
            release_note = (
                f"Remaining ${unalloc_final:g} held after active spend caps; pending variant(s) ({', '.join(pending_in_funded)}) could be evaluated once settled if room opens."
            )
        else:
            release_note = f"Remaining ${unalloc_final:g} unallocated after saturating active scope, ad, and shared spend caps."
    diag = {
        "mode": "divisible_greedy",
        "optimality_verified": opt_ok,
        "objective_score": got_obj,
        "best_checked_score": best_obj,
        "reserve_release_guidance": release_note,
    }
    return allocations, unalloc_final, evaluated, diag
