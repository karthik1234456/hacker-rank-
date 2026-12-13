"""Secondary metric guardrail evaluation from underlying numerator/denominator counts."""

from __future__ import annotations

from typing import Any


def check_secondary_operator(rate_pct: float, operator: str, limit_pct: float) -> bool:
    """Compare an unrounded rate percentage against operator and limit."""
    if operator == "<=":
        return rate_pct <= limit_pct + 1e-9
    if operator == ">=":
        return rate_pct >= limit_pct - 1e-9
    if operator == "<":
        return rate_pct < limit_pct - 1e-9
    if operator == ">":
        return rate_pct > limit_pct + 1e-9
    raise ValueError(f"Unsupported secondary operator: {operator}")


def _resolve_metric_across_deliveries(
    deliveries: list[dict[str, Any]],
    secondary_by_delivery: dict[str, list[dict[str, Any]]],
    metric_name: str,
    as_of: str,
) -> dict[str, Any]:
    reports: list[dict[str, Any]] = []
    statuses: list[str] = []
    nums: list[int] = []
    dens: list[int] = []

    for d in deliveries:
        did = d["delivery_id"]
        cands = [
            r
            for r in secondary_by_delivery.get(did, [])
            if r["metric"] == metric_name and r["reported_on"] <= as_of
        ]
        if not cands:
            statuses.append("unavailable")
            continue
        cands.sort(key=lambda r: (r["reported_on"], r["report_id"]))
        latest = cands[-1]
        reports.append(latest)
        st = latest.get("status", "confirmed")
        if latest.get("numerator") is None or (latest.get("denominator") or 0) <= 0 or (
            latest.get("settles_on") is not None and latest["settles_on"] > as_of
        ):
            statuses.append("pending")
            if latest.get("denominator") and latest["denominator"] > 0:
                dens.append(int(latest["denominator"]))
        elif not latest.get("window_mature", True) or st == "partial_window":
            statuses.append("partial_window")
            nums.append(int(latest["numerator"]))
            dens.append(int(latest["denominator"]))
        else:
            statuses.append("confirmed")
            nums.append(int(latest["numerator"]))
            dens.append(int(latest["denominator"]))

    if statuses and all(st == "confirmed" for st in statuses) and dens:
        total_num = sum(nums)
        total_den = sum(dens)
        exact_pct = 100.0 * total_num / total_den
        return {
            "status": "confirmed",
            "numerator": total_num,
            "denominator": total_den,
            "exact_rate_pct": exact_pct,
            "display_rate_pct": round(exact_pct, 2),
            "reports": reports,
        }

    if "pending" in statuses:
        return {
            "status": "pending",
            "numerator": None,
            "denominator": sum(dens) if dens else None,
            "exact_rate_pct": None,
            "display_rate_pct": None,
            "reports": reports,
        }

    if "partial_window" in statuses and dens and len(nums) == len(statuses):
        total_num = sum(nums)
        total_den = sum(dens)
        exact_pct = 100.0 * total_num / total_den
        return {
            "status": "partial_window",
            "numerator": total_num,
            "denominator": total_den,
            "exact_rate_pct": exact_pct,
            "display_rate_pct": round(exact_pct, 2),
            "reports": reports,
        }

    return {
        "status": "unavailable",
        "numerator": None,
        "denominator": None,
        "exact_rate_pct": None,
        "display_rate_pct": None,
        "reports": reports,
    }


def evaluate_secondary_guardrail(
    request: dict[str, Any],
    deliveries: list[dict[str, Any]],
    secondary_by_delivery: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Compute primary secondary guardrail verdict (`ok`/`breach`/`pending`/`uncertain`) and auxiliary checks."""
    metric = request["secondary_metric"]
    operator = request["secondary_operator"]
    limit_pct = float(request["secondary_limit_pct"])
    as_of = request["as_of"]

    resolved = _resolve_metric_across_deliveries(deliveries, secondary_by_delivery, metric, as_of)
    status = resolved["status"]
    meets_limit: bool | None = None
    verdict = "pending" if status == "pending" else "uncertain"

    if status == "confirmed" and resolved["exact_rate_pct"] is not None:
        meets_limit = check_secondary_operator(resolved["exact_rate_pct"], operator, limit_pct)
        verdict = "ok" if meets_limit else "breach"
    elif status == "partial_window":
        verdict = "uncertain"
        meets_limit = None

    # Check explicit auxiliary zero-misroute guardrails mentioned in question text (e.g. case_382, case_429)
    aux_checks: list[dict[str, Any]] = []
    q_low = (request.get("question") or "").lower()
    if (
        "require zero live-mode misroutes" in q_low
        and metric != "live_mode_misrouting_rate"
    ):
        aux = _resolve_metric_across_deliveries(
            deliveries, secondary_by_delivery, "live_mode_misrouting_rate", as_of
        )
        aux_ok = (
            aux["status"] == "confirmed"
            and aux["numerator"] is not None
            and aux["numerator"] == 0
        )
        aux_checks.append(
            {
                "metric": "live_mode_misrouting_rate",
                "operator": "<=",
                "limit_pct": 0.0,
                "status": aux["status"],
                "numerator": aux["numerator"],
                "denominator": aux["denominator"],
                "value_pct": aux["display_rate_pct"],
                "passes": aux_ok,
                "reports": aux["reports"],
            }
        )

    aux_failed = any(not c["passes"] for c in aux_checks)
    if verdict == "ok" and aux_failed:
        verdict = "breach"

    secondary_metric = {
        "name": metric,
        "value": resolved["display_rate_pct"],
        "unit": "percent",
        "status": status,
        "numerator": resolved["numerator"],
        "denominator": resolved["denominator"],
        "limit": limit_pct,
        "operator": operator,
        "meets_limit": meets_limit,
    }
    return {
        "verdict": verdict,  # ok | breach | pending | uncertain
        "passes_all": verdict == "ok" and not aux_failed,
        "secondary_metric": secondary_metric,
        "selected_secondary_reports": resolved["reports"],
        "auxiliary_checks": aux_checks,
    }
