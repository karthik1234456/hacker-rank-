"""Proposed A/B test cost, balance headroom/shortfall, user capacity, and deadline planner."""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from typing import Any


def _round_money(val: float) -> int | float:
    return int(round(val)) if abs(val - round(val)) < 1e-6 else round(val, 2)


def _parse_date_flexible(text: str, default_year: int) -> date | None:
    if re.match(r"^20\d{2}-\d{2}-\d{2}$", text.strip()):
        return date.fromisoformat(text.strip())
    months = {
        "january": 1, "february": 2, "march": 3, "april": 4,
        "may": 5, "june": 6, "july": 7, "august": 8,
        "september": 9, "october": 10, "november": 11, "december": 12,
    }
    parts = text.strip().split()
    if len(parts) == 2 and parts[0].lower() in months and parts[1].isdigit():
        return date(default_year, months[parts[0].lower()], int(parts[1]))
    return None


def _evaluate_multi_slot_quotes(
    request: dict[str, Any],
    combined_text: str,
    unallocated_budget_usd: float,
) -> dict[str, Any] | None:
    if "standard costs $" not in combined_text.lower() or "accelerated costs $" not in combined_text.lower():
        return None

    start_m = re.search(r"Start\s+(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})", combined_text)
    if not start_m:
        return None
    start_dt = _parse_date_flexible(start_m.group(1), int(request["as_of"][:4]))
    if start_dt is None:
        return None

    rev_m = re.search(r"allow\s+(?:two|(\d+))\s+(?:more\s+)?days\s+after\s+delivery", combined_text, re.I)
    rev_days = int(rev_m.group(1)) if (rev_m and rev_m.group(1)) else 2

    target_m = re.search(r"(?:by|before)\s+(?:the\s+)?(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})", request["question"])
    target_dt = _parse_date_flexible(target_m.group(1), int(request["as_of"][:4])) if target_m else None

    std_m = re.search(
        r"Standard costs \$([0-9]+) total,\s+needs (\d+) assigned users per arm,\s+has (\d+) available per arm in total,\s+and delivers (\d+) per arm per day",
        combined_text,
    )
    acc_m = re.search(
        r"Accelerated costs \$([0-9]+) total,\s+needs (\d+) per arm,\s+can deliver (\d+) per arm per day,\s+and has (\d+) approved unique users per arm",
        combined_text,
    )
    slots: list[dict[str, Any]] = []
    for name, m in (("Standard", std_m), ("Accelerated", acc_m)):
        if not m:
            continue
        cost = float(m.group(1))
        need = int(m.group(2))
        if name == "Standard":
            avail_users, pace = int(m.group(3)), int(m.group(4))
        else:
            pace, avail_users = int(m.group(3)), int(m.group(4))
        del_days = math.ceil(need / pace)
        settle_dt = start_dt + timedelta(days=del_days + rev_days)
        fits_budget = unallocated_budget_usd + 1e-9 >= cost
        fits_users = avail_users >= need
        fits_dl = (settle_dt <= target_dt) if target_dt else True
        slots.append(
            {
                "name": name,
                "cost_usd": _round_money(cost),
                "needed_per_arm": need,
                "available_users_per_arm": avail_users,
                "delivery_days": del_days,
                "review_days": rev_days,
                "settles_on": settle_dt.isoformat(),
                "fits_budget": fits_budget,
                "fits_users": fits_users,
                "fits_deadline_only": fits_dl,
                "feasible": fits_budget and fits_users and fits_dl,
            }
        )

    if not slots:
        return None
    feasible = [s for s in slots if s["feasible"]]
    chosen = max(feasible, key=lambda s: s["needed_per_arm"]) if feasible else slots[-1]
    out: dict[str, Any] = {
        "mode": "multi_slot",
        "chosen_slot": chosen,
        "all_slots": slots,
        "estimated_cost_usd": chosen["cost_usd"],
        "available_for_test_usd": _round_money(unallocated_budget_usd),
        "fits_budget": bool(chosen["fits_budget"]),
        "settles_on": chosen["settles_on"],
        "headroom_or_shortfall_usd": _round_money(unallocated_budget_usd - float(chosen["cost_usd"])),
    }
    if target_dt is not None:
        out["target_deadline"] = target_dt.isoformat()
        out["fits_deadline"] = bool(chosen["fits_deadline_only"] and chosen["fits_users"])
    return out


def plan_proposed_test(
    request: dict[str, Any],
    unallocated_budget_usd: float,
    active_limits: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute cost, budget balance fit/shortfall, and timing feasibility for a proposed test."""
    limits = active_limits or []
    combined = "\n".join([request.get("question") or ""] + [l.get("reason") or "" for l in limits])

    multi = _evaluate_multi_slot_quotes(request, combined, unallocated_budget_usd)
    if multi is not None:
        return multi

    per_arm_cost: float | None = None
    for pat in (
        r"(?:requires\s+(?:at\s+least\s+)?)?\$([0-9]+(?:\.[0-9]+)?)\s+(?:of\s+media\s+)?(?:for\s+each|per)\s+arm",
        r"agreed\s+media\s+floor\s+is\s+\$([0-9]+(?:\.[0-9]+)?)\s+for\s+each\s+arm",
        r"media\s+is\s+\$([0-9]+(?:\.[0-9]+)?)\s+per\s+arm",
        r"\$([0-9]+(?:\.[0-9]+)?)-per-arm",
    ):
        m = re.search(pat, combined, flags=re.IGNORECASE)
        if m:
            per_arm_cost = float(m.group(1))
            break

    setup_fee = 0.0
    for pat in (
        r"one-time\s+\$([0-9]+(?:\.[0-9]+)?)\s+(?:setup|readout)",
        r"(?:experiment\s+readout\s+)?setup\s+is\s+\$([0-9]+(?:\.[0-9]+)?)\s+once",
        r"setup\s+fee\s+of\s+\$([0-9]+(?:\.[0-9]+)?)",
    ):
        m = re.search(pat, combined, flags=re.IGNORECASE)
        if m:
            setup_fee = float(m.group(1))
            break

    result: dict[str, Any] = {
        "mode": "single_quote" if per_arm_cost is not None else "unpriced",
        "available_for_test_usd": _round_money(unallocated_budget_usd),
    }
    if per_arm_cost is not None:
        est_cost = 2.0 * per_arm_cost + setup_fee
        result["per_arm_cost_usd"] = _round_money(per_arm_cost)
        result["setup_fee_usd"] = _round_money(setup_fee)
        result["estimated_cost_usd"] = _round_money(est_cost)
        result["fits_budget"] = unallocated_budget_usd + 1e-9 >= est_cost
        result["headroom_or_shortfall_usd"] = _round_money(unallocated_budget_usd - est_cost)
        result["affordable_per_arm_usd"] = _round_money(max(0.0, (unallocated_budget_usd - setup_fee) / 2.0))

    # Timing calculation when start date, delivery pace, and review lag are provided
    start_m = re.search(
        r"(?:test\s+slot\s+is|begins|start(?:\s+date)?(?:\s+is)?)\s+(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})",
        combined,
    )
    need_m = re.search(
        r"(?:(?:each\s+arm\s+must\s+(?:book|take))|(?:takes|book))\s+(\d+)\s+(?:distinct|unique)\s+eligible\s+\w+(?:\s+per\s+arm)?",
        combined,
        re.I,
    )
    avail_m = re.search(r"with\s+(\d+)\s+available\s+per\s+arm", combined, re.I)
    pace_m = re.search(r"(\d+)\s+(?:assigned\s+)?(?:per\s+arm\s+)?(?:per|each)\s+day", combined, re.I)
    rev_m = re.search(r"allow\s+(?:two|(\d+))\s+(?:more\s+)?days\s+after\s+delivery", combined, re.I)

    if start_m and need_m and pace_m and rev_m:
        start_dt = _parse_date_flexible(start_m.group(1), int(request["as_of"][:4]))
        if start_dt is not None:
            needed = int(need_m.group(1))
            daily = int(pace_m.group(1))
            review_days = int(rev_m.group(1)) if rev_m.group(1) else 2
            avail_users = int(avail_m.group(1)) if avail_m else needed
            delivery_days = math.ceil(needed / daily)
            settle_dt = start_dt + timedelta(days=delivery_days + review_days)
            result["delivery_days"] = delivery_days
            result["review_days"] = review_days
            result["settles_on"] = settle_dt.isoformat()
            result["fits_users"] = avail_users >= needed

            target_m = re.search(
                r"(?:(?:by|before)\s+(?:the\s+)?|review\s+is\s+on\s+)(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})",
                request.get("question") or "",
            )
            if target_m:
                target_dt = _parse_date_flexible(target_m.group(1), int(request["as_of"][:4]))
                if target_dt is not None:
                    result["target_deadline"] = target_dt.isoformat()
                    result["fits_deadline"] = (settle_dt <= target_dt) and (avail_users >= needed)

    return result
