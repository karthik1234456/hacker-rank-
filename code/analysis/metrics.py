"""Funnel, primary-metric, and active-limit resolution from raw tool outputs."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from tools import ToolBox


def _round_money(val: float) -> int | float:
    return int(round(val)) if abs(val - round(val)) < 1e-6 else round(val, 2)


def parse_ad_unit_values_from_question(question: str, as_of: str | None = None) -> dict[str, float]:
    """Extract per-ad signed contribution values from request text, honoring effective dates."""
    # Check if question specifies dated terms ("effective on YYYY-MM-DD")
    date_m = re.search(r"effective on (20\d{2}-\d{2}-\d{2})", question, flags=re.IGNORECASE)
    if date_m and as_of is not None and date_m.group(1) > as_of:
        return {}

    out: dict[str, float] = {}
    for m in re.finditer(
        r"\$([0-9]+(?:\.[0-9]+)?)\s*(?:per\s+[\w\s-]{1,40}?)?\bfor\s+(ad_\d+)\b",
        question,
        flags=re.IGNORECASE,
    ):
        out[m.group(2)] = float(m.group(1))
    for m in re.finditer(
        r"\b(ad_\d+)\b[^$.\n]{0,30}\$([0-9]+(?:\.[0-9]+)?)",
        question,
        flags=re.IGNORECASE,
    ):
        out.setdefault(m.group(1), float(m.group(2)))
    return out


def parse_limit_contribution(reason: str) -> float | None:
    """Extract signed contribution per qualifying order from an ad_limit reason."""
    m = re.search(
        r"Contribution is \$([0-9]+(?:\.[0-9]+)?)\s+per qualifying",
        reason,
        flags=re.IGNORECASE,
    )
    return float(m.group(1)) if m else None


def is_indivisible_limit(reason: str) -> bool:
    low = reason.lower()
    return (
        "indivisible booking" in low
        or "full-budget" in low
        or "no partial placement" in low
        or "full block price" in low
        or "for this reservation only" in low
    )


def extract_indivisible_price(limit: dict[str, Any]) -> float | None:
    if limit.get("max_spend_usd") is not None:
        return float(limit["max_spend_usd"])
    reason = limit.get("reason") or ""
    for pat in (
        r"\$([0-9]+(?:\.[0-9]+)?)\s+total",
        r"full\s+\$([0-9]+(?:\.[0-9]+)?)\s+booking",
    ):
        m = re.search(pat, reason, flags=re.IGNORECASE)
        if m:
            return float(m.group(1))
    return None


def resolve_active_limit(
    limits: list[dict[str, Any]],
    as_of: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return latest effective limit (`reported_on <= as_of` and `effective_on <= as_of`)."""
    visible = [l for l in limits if l["reported_on"] <= as_of]
    active = [l for l in visible if l["effective_on"] <= as_of]
    visible.sort(key=lambda l: (l["reported_on"], l["effective_on"], l["limit_id"]))
    active.sort(key=lambda l: (l["reported_on"], l["effective_on"], l["limit_id"]))
    return (active[-1] if active else None), visible


def resolve_latest_delivery_outcome(
    outcome_rows: list[dict[str, Any]],
    success_event: str,
    as_of: str,
) -> tuple[dict[str, Any] | None, int | None, str]:
    """Pick the latest non-decoy outcome-stage report for success_event as of cutoff."""
    candidates = [
        r
        for r in outcome_rows
        if r["stage"] == "outcome"
        and r["event"] == success_event
        and r["reported_on"] <= as_of
        and not r.get("is_operational_decoy", False)
    ]
    if not candidates:
        return None, None, "unavailable"
    candidates.sort(key=lambda r: (r["reported_on"], r["report_id"]))
    latest = candidates[-1]
    if latest["count"] is None or (latest.get("settles_on") is not None and latest["settles_on"] > as_of):
        return latest, None, "pending"
    if latest.get("is_partial_window"):
        return latest, latest["count"], "partial_window"
    return latest, latest["count"], "confirmed"


def compute_placement_funnel_and_primary(
    request: dict[str, Any],
    scope: dict[str, Any],
    deliveries: list[dict[str, Any]],
    outcomes_by_delivery: dict[str, list[dict[str, Any]]],
    active_limit: dict[str, Any] | None,
    decoy_reports: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute raw funnel totals, outcome status, and primary metric for one (scope, ad)."""
    as_of = request["as_of"]
    success_event = request["success_event"]
    objective = request["objective"]

    total_spend = round(sum(float(d["spend_usd"]) for d in deliveries), 2)
    impressions = sum(int(d["impressions"]) for d in deliveries)
    clicks = sum(int(d["clicks"]) for d in deliveries)
    interactions = sum(int(d["interactions"] or 0) for d in deliveries)
    video_starts_vals = [d["video_starts"] for d in deliveries if d.get("video_starts") is not None]
    video_starts = sum(int(v) for v in video_starts_vals) if video_starts_vals else None

    funnel_events: dict[str, int | None] = {}
    selected_outcome_reports: list[dict[str, Any]] = []
    out_statuses: list[str] = []
    out_counts: list[int] = []

    for d in deliveries:
        did = d["delivery_id"]
        rows = outcomes_by_delivery.get(did, [])
        # Collect latest funnel-stage snapshots
        by_ev: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            if r["stage"] == "funnel" and r["reported_on"] <= as_of and not r.get("is_operational_decoy"):
                by_ev[r["event"]].append(r)
        for ev, ev_rows in by_ev.items():
            ev_rows.sort(key=lambda x: (x["reported_on"], x["report_id"]))
            latest_f = ev_rows[-1]
            if latest_f["count"] is not None:
                prev = funnel_events.get(ev)
                funnel_events[ev] = (prev or 0) + int(latest_f["count"])
            else:
                funnel_events.setdefault(ev, None)

        orep, ocount, ostatus = resolve_latest_delivery_outcome(rows, success_event, as_of)
        if orep is not None:
            selected_outcome_reports.append(orep)
        out_statuses.append(ostatus)
        if ocount is not None:
            out_counts.append(ocount)

    if out_statuses and all(st == "confirmed" for st in out_statuses):
        outcome_status = "confirmed"
        qualifying_outcomes: int | None = sum(out_counts)
    elif "pending" in out_statuses:
        outcome_status = "pending"
        qualifying_outcomes = None
    elif "partial_window" in out_statuses:
        outcome_status = "partial_window"
        qualifying_outcomes = sum(out_counts) if len(out_counts) == len(out_statuses) else None
    else:
        outcome_status = "unavailable"
        qualifying_outcomes = None

    # Resolve unit value & indivisible block economics
    ad_id = deliveries[0]["ad_id"]
    q_unit_values = parse_ad_unit_values_from_question(request["question"], as_of=as_of)
    unit_val = request.get("outcome_value_usd")
    if ad_id in q_unit_values:
        unit_val = q_unit_values[ad_id]
    incentive = float(request.get("incentive_cost_usd") or 0.0)

    indivisible = False
    indivisible_price: float | None = None
    if active_limit is not None:
        lim_contrib = parse_limit_contribution(active_limit.get("reason") or "")
        if lim_contrib is not None:
            unit_val = lim_contrib
        if is_indivisible_limit(active_limit.get("reason") or ""):
            indivisible = True
            indivisible_price = extract_indivisible_price(active_limit)

    primary = _build_primary_metric(
        objective=objective,
        spend_usd=total_spend,
        qualifying_outcomes=qualifying_outcomes,
        outcome_status=outcome_status,
        unit_val=unit_val,
        incentive=incentive,
    )

    projected_outcomes: int | None = None
    projected_net_value: float | None = None
    if (
        indivisible
        and indivisible_price is not None
        and total_spend > 0
        and qualifying_outcomes is not None
        and outcome_status == "confirmed"
    ):
        projected_outcomes = math.floor(indivisible_price * (qualifying_outcomes / total_spend))
        if objective == "net_value" and unit_val is not None:
            projected_net_value = round(projected_outcomes * (unit_val - incentive) - indivisible_price, 2)

    return {
        "ad_id": ad_id,
        "scope_id": scope["scope_id"],
        "spend_usd": total_spend,
        "qualifying_outcomes": qualifying_outcomes,
        "outcome_status": outcome_status,
        "primary": primary,
        "funnel": {
            "impressions": impressions,
            "clicks": clicks,
            "ctr_pct": round(100.0 * clicks / impressions, 3) if impressions > 0 else None,
            "interactions": interactions,
            "video_starts": video_starts,
            "funnel_events": funnel_events,
            "qualifying_outcomes": qualifying_outcomes,
        },
        "unit_value_usd": unit_val,
        "incentive_cost_usd": incentive,
        "is_indivisible_block": indivisible,
        "indivisible_price_usd": indivisible_price,
        "projected_outcomes": projected_outcomes,
        "projected_net_value_usd": projected_net_value,
        "selected_outcome_reports": selected_outcome_reports,
        "operational_decoy_reports": decoy_reports or [],
    }


def _build_primary_metric(
    objective: str,
    spend_usd: float,
    qualifying_outcomes: int | None,
    outcome_status: str,
    unit_val: float | None,
    incentive: float,
) -> dict[str, Any]:
    if objective == "cost_per_outcome":
        if outcome_status == "confirmed" and qualifying_outcomes is not None and qualifying_outcomes > 0:
            return {
                "name": "cost_per_outcome",
                "value": round(spend_usd / qualifying_outcomes, 2),
                "unit": "USD",
                "status": "confirmed",
            }
        if outcome_status == "confirmed" and qualifying_outcomes == 0:
            return {"name": "cost_per_outcome", "value": None, "unit": "USD", "status": "unavailable"}
        return {"name": "cost_per_outcome", "value": None, "unit": "USD", "status": outcome_status}

    if objective == "max_confirmed_outcomes":
        return {
            "name": "max_confirmed_outcomes",
            "value": qualifying_outcomes if outcome_status == "confirmed" else None,
            "unit": "count",
            "status": outcome_status,
        }

    if objective == "net_value":
        if outcome_status == "confirmed" and qualifying_outcomes is not None and unit_val is not None:
            val = round(qualifying_outcomes * (unit_val - incentive) - spend_usd, 2)
            return {"name": "net_value", "value": val, "unit": "USD", "status": "confirmed"}
        st = outcome_status if outcome_status != "confirmed" else "unavailable"
        return {"name": "net_value", "value": None, "unit": "USD", "status": st}

    raise ValueError(f"Unsupported objective: {objective}")


def build_candidate_evaluations(toolbox: ToolBox, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Gather deterministic metrics and secondary guardrails for every (scope, ad) in a case."""
    from .secondary import evaluate_secondary_guardrail

    as_of = request["as_of"]
    scopes = toolbox.get_scopes(request["case_id"])
    candidates: list[dict[str, Any]] = []

    for scope in scopes:
        dels = toolbox.query_delivery(scope_id=scope["scope_id"], as_of=as_of)
        by_ad: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for d in dels:
            by_ad[d["ad_id"]].append(d)

        for ad_id in sorted(by_ad.keys()):
            ad_dels = sorted(by_ad[ad_id], key=lambda x: (x["delivery_date"], x["delivery_id"]))
            ad_meta = toolbox.db.ads_by_id.get(ad_id, {})

            all_lims = toolbox.get_ad_limits(ad_id=ad_id, scope_id=scope["scope_id"], as_of=as_of)
            active_limit, visible_limits = resolve_active_limit(all_lims, as_of)

            outcomes_by_del: dict[str, list[dict[str, Any]]] = {}
            decoy_reports: list[dict[str, Any]] = []
            sec_by_del: dict[str, list[dict[str, Any]]] = {}
            for d in ad_dels:
                did = d["delivery_id"]
                all_outs = toolbox.get_outcomes(
                    as_of=as_of,
                    delivery_id=did,
                    include_funnel=True,
                    include_operational_decoys=True,
                )
                outcomes_by_del[did] = [r for r in all_outs if not r.get("is_operational_decoy")]
                decoy_reports.extend(r for r in all_outs if r.get("is_operational_decoy"))
                sec_by_del[did] = toolbox.get_secondary(as_of=as_of, delivery_id=did)

            metric_info = compute_placement_funnel_and_primary(
                request=request,
                scope=scope,
                deliveries=ad_dels,
                outcomes_by_delivery=outcomes_by_del,
                active_limit=active_limit,
                decoy_reports=decoy_reports,
            )
            sec_info = evaluate_secondary_guardrail(
                request=request,
                deliveries=ad_dels,
                secondary_by_delivery=sec_by_del,
            )

            candidates.append(
                {
                    **metric_info,
                    "scope": scope,
                    "ad": dict(ad_meta) if ad_meta else None,
                    "ad_source": ad_meta.get("ad_source", "campaign"),
                    "deliveries": ad_dels,
                    "active_limit": active_limit,
                    "visible_limits": visible_limits,
                    "secondary_eval": sec_info,
                    "secondary": sec_info["secondary_metric"],
                    "creative_cleared": True,
                    "creative_block_reasons": [],
                }
            )
    return candidates


def build_decision_metrics(
    candidates: list[dict[str, Any]],
    eligible_only: bool = True,
    include_counts: bool = True,
) -> list[dict[str, Any]]:
    """Serialize candidate metrics into the output decision_metrics_json format."""
    rows: list[dict[str, Any]] = []
    for c in candidates:
        if eligible_only and c["scope"].get("eligible") != 1:
            continue
        sec = dict(c["secondary"])
        if not include_counts:
            sec.pop("numerator", None)
            sec.pop("denominator", None)
        rows.append(
            {
                "ad_variant_id": c["ad_id"],
                "scope": {"scope_id": c["scope_id"]},
                "spend_usd": _round_money(c["spend_usd"]),
                "qualifying_outcomes": c["qualifying_outcomes"],
                "primary": dict(c["primary"]),
                "secondary": sec,
            }
        )
    return rows
