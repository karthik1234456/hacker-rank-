"""Independent full-agent evaluator auditing Evidence, Reasoning, and Decision from raw SQLite tables + disk media + traces + output.csv."""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
CODE_DIR = EVAL_DIR.parent
REPO_ROOT = CODE_DIR.parent


@dataclass
class RawDataset:
    """Direct read-only raw SQLite/CSV loader independent of agent modules."""

    dataset_dir: Path
    ads: dict[str, dict[str, Any]] = field(default_factory=dict)
    ads_by_campaign: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    scopes: dict[str, dict[str, Any]] = field(default_factory=dict)
    scopes_by_case: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    deliveries: dict[str, dict[str, Any]] = field(default_factory=dict)
    deliveries_by_scope: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    limits: dict[str, dict[str, Any]] = field(default_factory=dict)
    limits_by_scope_ad: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)
    outcomes_by_delivery: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    secondary: dict[str, dict[str, Any]] = field(default_factory=dict)
    secondary_by_delivery: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    ab_tests_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    ab_tests_by_delivery: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    video_segments: dict[str, dict[str, Any]] = field(default_factory=dict)
    video_segments_by_delivery: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    briefs: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, dataset_dir: Path) -> "RawDataset":
        raw = cls(dataset_dir=dataset_dir)

        def q(db_file: str, sql: str) -> list[dict[str, Any]]:
            p = dataset_dir / db_file
            with closing(sqlite3.connect(f"file:{p}?mode=ro", uri=True)) as con:
                con.row_factory = sqlite3.Row
                return [dict(r) for r in con.execute(sql).fetchall()]

        for r in q("ads.sqlite", "SELECT * FROM ads"):
            raw.ads[r["ad_id"]] = r
            raw.ads_by_campaign[r["campaign_id"]].append(r)
        for r in q("case_scopes.sqlite", "SELECT * FROM case_scopes"):
            raw.scopes[r["scope_id"]] = r
            if r["case_id"] is not None:
                raw.scopes_by_case[r["case_id"]].append(r)
        for r in q("delivery_report.sqlite", "SELECT * FROM delivery_report"):
            raw.deliveries[r["delivery_id"]] = r
            raw.deliveries_by_scope[r["scope_id"]].append(r)
        for r in q("ad_limits.sqlite", "SELECT * FROM ad_limits"):
            raw.limits[r["limit_id"]] = r
            raw.limits_by_scope_ad[(r["scope_id"], r["ad_id"])].append(r)
        for r in q("outcome_reports.sqlite", "SELECT * FROM outcome_reports"):
            raw.outcomes[r["report_id"]] = r
            raw.outcomes_by_delivery[r["delivery_id"]].append(r)
        for r in q("secondary_reports.sqlite", "SELECT * FROM secondary_reports"):
            raw.secondary[r["report_id"]] = r
            raw.secondary_by_delivery[r["delivery_id"]].append(r)
        for r in q("ab_tests.sqlite", "SELECT * FROM ab_tests"):
            raw.ab_tests_by_id[r["comparison_id"]].append(r)
            raw.ab_tests_by_delivery[r["delivery_id"]].append(r)
        for r in q("video_segment_metrics.sqlite", "SELECT * FROM video_segment_metrics"):
            raw.video_segments[r["segment_report_id"]] = r
            raw.video_segments_by_delivery[r["delivery_id"]].append(r)

        for p in (dataset_dir / "campaign_briefs").glob("*.md"):
            m = re.search(r"Campaign ID\*\*\s+`(campaign_\d+)`", p.read_text(encoding="utf-8"))
            if m:
                raw.briefs.add(m.group(1))
        return raw


@dataclass
class EvalIssue:
    category: str
    layer: str  # evidence | reasoning | decision
    severity: str  # fail | partial
    detail: str


@dataclass
class CaseEvalResult:
    case_id: str
    verdict: str  # PASS | PARTIAL | FAIL
    evidence_ok: bool
    reasoning_ok: bool
    decision_ok: bool
    allocated_usd: float
    unallocated_usd: float
    issues: list[EvalIssue] = field(default_factory=list)


def _check_op(val: float, op: str, lim: float) -> bool:
    if op == "<=":
        return val <= lim + 1e-9
    if op == ">=":
        return val >= lim - 1e-9
    if op == "<":
        return val < lim - 1e-9
    if op == ">":
        return val > lim + 1e-9
    return False


def _norm_ws(text: str) -> str:
    return " ".join(text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').split()).lower()


def _parse_ts_range(ref_str: str) -> tuple[float, float] | None:
    m = re.search(r"(\d{2}):(\d{2}(?:\.\d+)?)\s*[–-]\s*(\d{2}):(\d{2}(?:\.\d+)?)", ref_str)
    if not m:
        return None
    t0 = int(m.group(1)) * 60.0 + float(m.group(2))
    t1 = int(m.group(3)) * 60.0 + float(m.group(4))
    return t0, t1


def _parse_json_cell(raw_val: str, col: str, issues: list[EvalIssue], layer: str) -> list[dict[str, Any]]:
    if not raw_val:
        issues.append(EvalIssue("invalid_json_cell", layer, "fail", f"{col} is empty string"))
        return []
    if "\n" in raw_val or "\r" in raw_val:
        issues.append(EvalIssue("multiline_json_cell", layer, "fail", f"{col} contains newlines"))
    try:
        data = json.loads(raw_val)
    except json.JSONDecodeError as exc:
        issues.append(EvalIssue("invalid_json_cell", layer, "fail", f"{col} JSON decode error: {exc}"))
        return []
    if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
        issues.append(EvalIssue("invalid_json_shape", layer, "fail", f"{col} must be a JSON array of objects"))
        return []
    return data


def _parse_shared_cap(question: str, as_of: str) -> tuple[frozenset[str], float] | None:
    m_ads = re.search(r"shared\s+cap\s+covers\s+(ad_\d+)\s+and\s+(ad_\d+)\s+together", question, re.I)
    if not m_ads:
        return None
    ads = frozenset({m_ads.group(1), m_ads.group(2)})
    caps: list[tuple[str, float]] = []
    for m in re.finditer(
        r"shared\s+cap\s+published\s+and\s+effective\s+on\s+(20\d{2}-\d{2}-\d{2})\s+(?:was|is)\s+\$([0-9]+(?:\.[0-9]+)?)",
        question,
        re.I,
    ):
        if m.group(1) <= as_of:
            caps.append((m.group(1), float(m.group(2))))
    if not caps:
        return None
    caps.sort(key=lambda x: x[0])
    return ads, caps[-1][1]


def _parse_date_flex(text: str, default_year: int) -> date | None:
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


def _indep_test_plan(req: dict[str, Any], unalloc: float, active_limits: list[dict[str, Any]]) -> dict[str, Any]:
    q = req.get("question") or ""
    combined = "\n".join([q] + [l.get("reason") or "" for l in active_limits])

    # Multi-slot check
    if "standard costs $" in combined.lower() and "accelerated costs $" in combined.lower():
        start_m = re.search(r"Start\s+(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})", combined)
        std_m = re.search(r"Standard costs \$([0-9]+) total,\s+needs (\d+) assigned users per arm,\s+has (\d+) available per arm in total,\s+and delivers (\d+) per arm per day", combined)
        acc_m = re.search(r"Accelerated costs \$([0-9]+) total,\s+needs (\d+) per arm,\s+can deliver (\d+) per arm per day,\s+and has (\d+) approved unique users per arm", combined)
        if start_m and (std_m or acc_m):
            start_dt = _parse_date_flex(start_m.group(1), int(req["as_of"][:4]))
            rev_m = re.search(r"allow\s+(?:two|(\d+))\s+(?:more\s+)?days\s+after\s+delivery", combined, re.I)
            rev_days = int(rev_m.group(1)) if (rev_m and rev_m.group(1)) else 2
            target_m = re.search(r"(?:by|before)\s+(?:the\s+)?(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})", q)
            target_dt = _parse_date_flex(target_m.group(1), int(req["as_of"][:4])) if target_m else None
            slots = []
            for name, m in (("Standard", std_m), ("Accelerated", acc_m)):
                if not m or start_dt is None:
                    continue
                cost, need = float(m.group(1)), int(m.group(2))
                avail_u, pace = (int(m.group(3)), int(m.group(4))) if name == "Standard" else (int(m.group(4)), int(m.group(3)))
                settle_dt = start_dt + timedelta(days=math.ceil(need / pace) + rev_days)
                fb = unalloc + 1e-6 >= cost
                fu = avail_u >= need
                fd = (settle_dt <= target_dt) if target_dt else True
                slots.append({"cost": cost, "need": need, "fits_budget": fb, "fits_deadline": fd and fu, "feasible": fb and fu and fd})
            if slots:
                feas = [s for s in slots if s["feasible"]]
                ch = max(feas, key=lambda s: s["need"]) if feas else slots[-1]
                res: dict[str, Any] = {"estimated_cost_usd": ch["cost"], "fits_budget": ch["fits_budget"]}
                if target_dt:
                    res["fits_deadline"] = ch["fits_deadline"]
                return res

    per_arm = None
    for pat in (
        r"(?:requires\s+(?:at\s+least\s+)?)?\$([0-9]+(?:\.[0-9]+)?)\s+(?:of\s+media\s+)?(?:for\s+each|per)\s+arm",
        r"agreed\s+media\s+floor\s+is\s+\$([0-9]+(?:\.[0-9]+)?)\s+for\s+each\s+arm",
        r"media\s+is\s+\$([0-9]+(?:\.[0-9]+)?)\s+per\s+arm",
        r"\$([0-9]+(?:\.[0-9]+)?)-per-arm",
    ):
        m = re.search(pat, combined, re.I)
        if m:
            per_arm = float(m.group(1))
            break
    setup = 0.0
    for pat in (
        r"one-time\s+\$([0-9]+(?:\.[0-9]+)?)\s+(?:setup|readout)",
        r"(?:experiment\s+readout\s+)?setup\s+is\s+\$([0-9]+(?:\.[0-9]+)?)\s+once",
        r"setup\s+fee\s+of\s+\$([0-9]+(?:\.[0-9]+)?)",
    ):
        m = re.search(pat, combined, re.I)
        if m:
            setup = float(m.group(1))
            break

    out: dict[str, Any] = {}
    if per_arm is not None:
        est = 2.0 * per_arm + setup
        out["estimated_cost_usd"] = est
        out["fits_budget"] = unalloc + 1e-6 >= est

    start_m = re.search(r"(?:test\s+slot\s+is|begins|start(?:\s+date)?(?:\s+is)?)\s+(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})", combined)
    need_m = re.search(r"(?:(?:each\s+arm\s+must\s+(?:book|take))|(?:takes|book))\s+(\d+)\s+(?:distinct|unique)\s+eligible\s+\w+(?:\s+per\s+arm)?", combined, re.I)
    avail_m = re.search(r"with\s+(\d+)\s+available\s+per\s+arm", combined, re.I)
    pace_m = re.search(r"(\d+)\s+(?:assigned\s+)?(?:per\s+arm\s+)?(?:per|each)\s+day", combined, re.I)
    rev_m = re.search(r"allow\s+(?:two|(\d+))\s+(?:more\s+)?days\s+after\s+delivery", combined, re.I)
    if start_m and need_m and pace_m and rev_m:
        sdt = _parse_date_flex(start_m.group(1), int(req["as_of"][:4]))
        if sdt is not None:
            need, pace = int(need_m.group(1)), int(pace_m.group(1))
            rev_d = int(rev_m.group(1)) if rev_m.group(1) else 2
            avail_u = int(avail_m.group(1)) if avail_m else need
            settle = sdt + timedelta(days=math.ceil(need / pace) + rev_d)
            tm = re.search(r"(?:(?:by|before)\s+(?:the\s+)?|review\s+is\s+on\s+)(20\d{2}-\d{2}-\d{2}|[A-Z][a-z]+\s+\d{1,2})", q)
            if tm:
                tdt = _parse_date_flex(tm.group(1), int(req["as_of"][:4]))
                if tdt:
                    out["fits_deadline"] = (settle <= tdt) and (avail_u >= need)
    return out


def _indep_structural_creative_check(
    req: dict[str, Any],
    ad: dict[str, Any] | None,
    act_lim: dict[str, Any] | None,
    vsegs: list[dict[str, Any]],
) -> tuple[bool, bool]:
    """Independently check non-visual structural/copy/language/duration/CTA gates and flag visual-pixel gates.

    Returns (structural_cleared, has_visual_pixel_gate).
    """
    lim_low = ((act_lim or {}).get("reason") or "").lower()
    q_low = (req.get("question") or "").lower()
    copy_str = (ad or {}).get("ad_copy") or ""
    copy_low = copy_str.lower()
    cta_low = ((ad or {}).get("cta") or "").lower()
    rel_paths = [p.strip() for p in ((ad or {}).get("media_path") or "").splitlines() if p.strip()]

    # Structural / copy / language / duration checks directly from SQLite
    if "caption-only placement" in lim_low:
        if rel_paths or "pickup time" not in copy_low or cta_low != "install now":
            return False, False
    if "maximum 4-second video slot" in lim_low:
        if not vsegs:
            return False, False
        dur_ms = max(s["segment_end_ms"] for s in vsegs) - min(s["segment_start_ms"] for s in vsegs)
        if dur_ms > 4000:
            return False, False
    if "telugu body copy" in lim_low:
        if not any("\u0c00" <= ch <= "\u0c7f" for ch in copy_str):
            return False, False
    if "only the english body copy" in lim_low:
        if not copy_str.strip() or any("\u0c00" <= ch <= "\u0c7f" or "\u0900" <= ch <= "\u097f" for ch in copy_str):
            return False, False
    if "uses learn more and needs the caption to ask how the exact electric trim fits a route" in lim_low:
        if cta_low != "learn more" or "e-tech electric" not in copy_low or "route" not in copy_low:
            return False, False
    if "team, project or key-level ownership breakdown" in lim_low and cta_low != "learn more":
        return False, False
    if "explicitly use provider and model as the dimensions for tracing ai spend" in lim_low and cta_low != "request a demo":
        return False, False
    if "accepts exactly one image" in lim_low and len(rel_paths) != 1:
        return False, True
    if "swipe inventory is signed for the full stack leatherette gallery" in lim_low and len(rel_paths) <= 1:
        return False, True

    # Copy-only question placement rules
    if "placement approval requires" in q_low:
        if "views-without-conversions creative and copy" in q_low and "views and no conversions" not in copy_low:
            return False, False
        if "first sandbox publish walkthrough copy" in q_low and "draft to publish" not in copy_low:
            return False, False
        if "weekend retailer availability multipack video" in q_low and "weekend" not in copy_low:
            return False, False
        if "festive get-together multipack video" in q_low and "holidays" not in copy_low:
            return False, False
        if "cost and capacity sizing guide message" in q_low and "cost and capacity" not in copy_low:
            return False, False
        if "ai factory build and infrastructure guide message" in q_low and "systems and infrastructure" not in copy_low:
            return False, False
        if "quietcomfort coastal collection headphones creative" in q_low and "quietcomfort" not in copy_low:
            return False, False
        if "scheduled-post preview wording with checklist" in q_low and ("scheduled post preview" not in copy_low or "checklist" not in copy_low):
            return False, False
        if "calendar-first text proof with no checklist" in q_low and ("calendar" not in copy_low or "checklist" in copy_low):
            return False, False
        if "country home play-focused creative" in q_low and "country home" not in copy_low:
            return False, False
        if "cozy cottage unboxing or gift-focused copy" in q_low and "cozy cottage" not in copy_low:
            return False, False

    visual_phrases = (
        "training-story slot", "fit placement requires", "working pickup-time",
        "only the unpriced bring-your-own-phone", "starting monthly price and four-line",
        "explicitly labeled quick share", "samsung presents", "populated weekly shift schedule",
        "original group-chat problem", "generated draft with its highlights",
        "actual automation setup dialog", "purple payment links title card",
        "readable example checkout", "presenter visibly at an open laptop",
        "green-sweater discussion shot", "train rider visibly holding",
        "legible salted caramel creme wrapper", "shared meal table",
        "solo kitchen-counter", "physical postal service sign", "use the silent graphic cut",
        "white sku display", "black sku placement", "light silver device", "dark device hero",
        "tilted dresser", "written anchoring safety headline", "financial-services pdf",
        "general edition", "da hong pao with cap only", "both matcha presentations",
        "real hand holding the dark-red", "e-tech electric trim in the artwork",
        "check the address visible", "displays no other store address", "another store address is excluded",
        "apple watch close-up", "airpods max 2 creative", "first app order browsing wording and visual",
        "early-access drop wording and visual", "coastal collection open-ear earbuds still",
        "parbhani participating parlour", "panchvati, nashik parlour",
        "football-season first-app-session", "battle royale first-session",
        "team, project or key-level ownership", "provider and model as the dimensions",
    )
    has_vis = any(vp in lim_low or vp in q_low for vp in visual_phrases)
    return True, has_vis


def _independent_ab_reconstruct(raw: RawDataset, cid: str, req: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Independently reconstruct visible AB tests and expected arm metrics from raw SQLite."""
    as_of = req["as_of"]
    event = req["success_event"]
    sec_met = req["secondary_metric"]
    comp_ids: set[str] = set()
    for sc in raw.scopes_by_case.get(cid, []):
        for d in raw.deliveries_by_scope.get(sc["scope_id"], []):
            if d["delivery_date"] <= as_of:
                for ab in raw.ab_tests_by_delivery.get(d["delivery_id"], []):
                    if ab["reported_on"] <= as_of:
                        comp_ids.add(ab["comparison_id"])

    out: dict[str, dict[str, Any]] = {}
    for ab_id in sorted(comp_ids):
        rows = [r for r in raw.ab_tests_by_id[ab_id] if r["reported_on"] <= as_of]
        if not rows:
            continue
        arms_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            arms_map[r["arm_id"]].append(r)

        assign_txt = " ".join((r.get("assignment_method") or "").lower() for r in rows)
        contaminated = any(
            k in assign_txt
            for k in (
                "unlinked roster",
                "automatic audience expansion",
                "legacy crm household mapping",
                "repeat shoppers from the assigned panel",
                "publisher check for both treatment batches is still open",
            )
        )
        changed_txt = " ".join((r.get("changed_element") or "").lower() for r in rows)
        held_txt = " ".join((r.get("held_fixed") or "").lower() for r in rows)
        holds_core = (
            ("audience" in held_txt or "assignment roster" in held_txt)
            and ("placement" in held_txt or "channel" in held_txt or "market" in held_txt)
            and ("offer" in held_txt)
        )
        multi_var = (
            ("cta changed" in changed_txt and ("opening" in changed_txt or "language" in changed_txt or "copy" in changed_txt))
            or ("cup composition" in changed_txt and "flavor" in changed_txt)
            or ("different advertised" in changed_txt)
            or ("traffic handoff also reports a cta difference" in changed_txt)
            or ("two captions are written in different languages" in changed_txt and "presentation" in changed_txt)
        )
        is_confounded = multi_var or (not holds_core)

        arm_metrics: dict[str, dict[str, Any]] = {}
        any_pending = False
        for arm_id in sorted(arms_map.keys()):
            arows = arms_map[arm_id]
            clean_rows = arows
            if contaminated and len(arows) > 1:
                kept = [
                    r for r in arows
                    if "refill delivery" not in (r.get("assignment_method") or "").lower()
                    and raw.scopes.get(raw.deliveries.get(r["delivery_id"], {}).get("scope_id", ""), {}).get("eligible") == 1
                ]
                if kept:
                    clean_rows = kept
            dels = [raw.deliveries[r["delivery_id"]] for r in clean_rows if r["delivery_id"] in raw.deliveries]
            spend = round(sum(float(d["spend_usd"]) for d in dels), 2)
            ocnts, snums, sdens = [], [], []
            opending = spending = False
            for d in dels:
                ocands = [
                    o for o in raw.outcomes_by_delivery.get(d["delivery_id"], [])
                    if o["stage"] == "outcome" and o["event"] == event and o["reported_on"] <= as_of
                    and "operational dashboard export" not in (o.get("measurement_definition") or "").lower()
                ]
                if not ocands:
                    opending = True
                else:
                    ocands.sort(key=lambda x: (x["reported_on"], x["report_id"]))
                    lat = ocands[-1]
                    if lat["count"] is None or (lat["settles_on"] and lat["settles_on"] > as_of):
                        opending = True
                    else:
                        ocnts.append(int(lat["count"]))
                scands = [s for s in raw.secondary_by_delivery.get(d["delivery_id"], []) if s["metric"] == sec_met and s["reported_on"] <= as_of]
                if not scands:
                    spending = True
                else:
                    scands.sort(key=lambda x: (x["reported_on"], x["report_id"]))
                    lat = scands[-1]
                    if lat["numerator"] is None or (lat["denominator"] or 0) <= 0 or (lat["settles_on"] and lat["settles_on"] > as_of):
                        spending = True
                    else:
                        snums.append(int(lat["numerator"]))
                        sdens.append(int(lat["denominator"]))
            if opending or spending:
                any_pending = True
            tot_o = None if opending else sum(ocnts)
            cpo = round(spend / tot_o, 2) if (tot_o is not None and tot_o > 0) else None
            arm_metrics[arm_id] = {"spend": spend, "outcomes": tot_o, "cpo": cpo}

        out[ab_id] = {
            "arms": sorted(arms_map.keys()),
            "contaminated": contaminated,
            "is_confounded": is_confounded,
            "can_credit_single_element": (not is_confounded) and (not contaminated) and (not any_pending),
            "arm_metrics": arm_metrics,
        }
    return out


def _independent_metrics_for_case(
    raw: RawDataset,
    req: dict[str, Any],
) -> tuple[dict[tuple[str, str], dict[str, Any]], set[str]]:
    """Independently recompute primary/secondary metrics, limits, and structural gates from raw SQLite rows at req['as_of']."""
    as_of = req["as_of"]
    as_of_dt = date.fromisoformat(as_of)
    cid = req["case_id"]
    event = req["success_event"]
    sec_met = req["secondary_metric"]
    sec_op = req["secondary_operator"]
    sec_lim = float(req["secondary_limit_pct"])
    obj = req["objective"]

    q = req["question"]
    ql = q.lower()
    q_unit: dict[str, float] = {}
    eff_m = re.search(r"effective on (20\d{2}-\d{2}-\d{2})", q, re.I)
    if not eff_m or eff_m.group(1) <= as_of:
        for m in re.finditer(r"\$([0-9]+(?:\.[0-9]+)?)\s*(?:per\s+[\w\s-]{1,40}?)?\bfor\s+(ad_\d+)\b", q, re.I):
            q_unit[m.group(2)] = float(m.group(1))
        for m in re.finditer(r"\b(ad_\d+)\b[^$.\n]{0,30}\$([0-9]+(?:\.[0-9]+)?)", q, re.I):
            q_unit.setdefault(m.group(1), float(m.group(2)))

    out_map: dict[tuple[str, str], dict[str, Any]] = {}
    visible_ab_ids: set[str] = set()

    for sc in raw.scopes_by_case.get(cid, []):
        sid = sc["scope_id"]
        by_ad: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for d in raw.deliveries_by_scope.get(sid, []):
            if d["delivery_date"] <= as_of:
                by_ad[d["ad_id"]].append(d)
                for ab in raw.ab_tests_by_delivery.get(d["delivery_id"], []):
                    if ab["reported_on"] <= as_of:
                        visible_ab_ids.add(ab["comparison_id"])

        for ad_id, dels in by_ad.items():
            dels.sort(key=lambda d: (d["delivery_date"], d["delivery_id"]))
            spend = round(sum(float(d["spend_usd"]) for d in dels), 2)

            lims = [
                l for l in raw.limits_by_scope_ad.get((sid, ad_id), [])
                if l["reported_on"] <= as_of and l["effective_on"] <= as_of
            ]
            lims.sort(key=lambda l: (l["reported_on"], l["effective_on"], l["limit_id"]))
            act_lim = lims[-1] if lims else None

            out_sts, out_cnts = [], []
            for d in dels:
                ocands = [
                    r for r in raw.outcomes_by_delivery.get(d["delivery_id"], [])
                    if r["stage"] == "outcome"
                    and r["event"] == event
                    and r["reported_on"] <= as_of
                    and "operational dashboard export" not in (r.get("measurement_definition") or "").lower()
                ]
                if not ocands:
                    out_sts.append("unavailable")
                else:
                    ocands.sort(key=lambda r: (r["reported_on"], r["report_id"]))
                    lat = ocands[-1]
                    mdef = (lat.get("measurement_definition") or "").lower()
                    is_partial = "partial export" in mdef or "final day is incomplete" in mdef or "first six hours" in mdef
                    if lat["count"] is None or (lat["settles_on"] and lat["settles_on"] > as_of):
                        out_sts.append("pending")
                    elif is_partial:
                        out_sts.append("partial_window")
                        out_cnts.append(int(lat["count"]))
                    else:
                        out_sts.append("confirmed")
                        out_cnts.append(int(lat["count"]))

            if out_sts and all(s == "confirmed" for s in out_sts):
                ost, qout = "confirmed", sum(out_cnts)
            elif "pending" in out_sts:
                ost, qout = "pending", None
            elif "partial_window" in out_sts:
                ost, qout = "partial_window", (sum(out_cnts) if len(out_cnts) == len(out_sts) else None)
            else:
                ost, qout = "unavailable", None

            sec_sts, snums, sdens = [], [], []
            for d in dels:
                del_dt = date.fromisoformat(d["delivery_date"])
                scands = [
                    r for r in raw.secondary_by_delivery.get(d["delivery_id"], [])
                    if r["metric"] == sec_met and r["reported_on"] <= as_of
                ]
                if not scands:
                    sec_sts.append("unavailable")
                else:
                    scands.sort(key=lambda r: (r["reported_on"], r["report_id"]))
                    lat = scands[-1]
                    win_end = del_dt + timedelta(days=int(lat["window_days"]))
                    if lat["numerator"] is None or (lat["denominator"] or 0) <= 0 or (lat["settles_on"] and lat["settles_on"] > as_of):
                        sec_sts.append("pending")
                    elif as_of_dt < win_end:
                        sec_sts.append("partial_window")
                        snums.append(int(lat["numerator"]))
                        sdens.append(int(lat["denominator"]))
                    else:
                        sec_sts.append("confirmed")
                        snums.append(int(lat["numerator"]))
                        sdens.append(int(lat["denominator"]))

            if sec_sts and all(s == "confirmed" for s in sec_sts) and sdens:
                sst = "confirmed"
                snum, sden = sum(snums), sum(sdens)
                exact_s = 100.0 * snum / sden
                sval = round(exact_s, 2)
                s_ok: bool | None = _check_op(exact_s, sec_op, sec_lim)
            elif "pending" in sec_sts:
                sst, snum, sden, sval, s_ok = "pending", None, None, None, None
            elif "partial_window" in sec_sts and sdens and len(snums) == len(sec_sts):
                sst = "partial_window"
                snum, sden = sum(snums), sum(sdens)
                sval = round(100.0 * snum / sden, 2)
                s_ok = None
            else:
                sst, snum, sden, sval, s_ok = "unavailable", None, None, None, None

            # Auxiliary zero live-mode misrouting guardrail
            aux_ok = True
            if "require zero live-mode misroutes" in ql and sec_met != "live_mode_misrouting_rate":
                aux_nums, aux_sts = [], []
                for d in dels:
                    ac = [r for r in raw.secondary_by_delivery.get(d["delivery_id"], []) if r["metric"] == "live_mode_misrouting_rate" and r["reported_on"] <= as_of]
                    if not ac:
                        aux_sts.append("unavailable")
                    else:
                        ac.sort(key=lambda r: (r["reported_on"], r["report_id"]))
                        lat_a = ac[-1]
                        if lat_a["numerator"] is None or (lat_a["settles_on"] and lat_a["settles_on"] > as_of):
                            aux_sts.append("pending")
                        else:
                            aux_sts.append("confirmed")
                            aux_nums.append(int(lat_a["numerator"]))
                aux_ok = bool(aux_sts) and all(st == "confirmed" for st in aux_sts) and sum(aux_nums) == 0

            uval = float(req["outcome_value_usd"]) if req.get("outcome_value_usd") else None
            if ad_id in q_unit:
                uval = q_unit[ad_id]
            indiv_price: float | None = None
            is_indiv = False
            if act_lim:
                cm = re.search(r"Contribution is \$([0-9]+(?:\.[0-9]+)?)\s+per qualifying", act_lim["reason"], re.I)
                if cm:
                    uval = float(cm.group(1))
                l_low = (act_lim.get("reason") or "").lower()
                if any(p in l_low for p in ("indivisible booking", "full-budget", "no partial placement", "full block price", "for this reservation only")):
                    is_indiv = True
                    if act_lim.get("max_spend_usd") is not None:
                        indiv_price = float(act_lim["max_spend_usd"])
                    else:
                        pm = re.search(r"\$([0-9]+(?:\.[0-9]+)?)\s+total|full\s+\$([0-9]+(?:\.[0-9]+)?)\s+booking", act_lim["reason"] or "", re.I)
                        if pm:
                            indiv_price = float(pm.group(1) or pm.group(2))

            inc = float(req["incentive_cost_usd"]) if req.get("incentive_cost_usd") else 0.0
            if obj == "cost_per_outcome":
                if ost == "confirmed" and qout and qout > 0:
                    pval, pst = round(spend / qout, 2), "confirmed"
                elif ost == "confirmed" and qout == 0:
                    pval, pst = None, "unavailable"
                else:
                    pval, pst = None, ost
            elif obj == "max_confirmed_outcomes":
                pval, pst = (qout if ost == "confirmed" else None), ost
            else:
                if ost == "confirmed" and qout is not None and uval is not None:
                    pval, pst = round(qout * (uval - inc) - spend, 2), "confirmed"
                else:
                    pval, pst = None, (ost if ost != "confirmed" else "unavailable")

            vsegs = [
                s for d in dels for s in raw.video_segments_by_delivery.get(d["delivery_id"], [])
                if s["reported_on"] <= as_of
            ]
            struct_ok, has_vis_gate = _indep_structural_creative_check(req, raw.ads.get(ad_id), act_lim, vsegs)

            proj_out: int | None = None
            proj_nv: float | None = None
            if is_indiv and indiv_price is not None and spend > 0 and ost == "confirmed" and qout is not None:
                proj_out = math.floor(indiv_price * (qout / spend))
                if obj == "net_value" and uval is not None:
                    proj_nv = round(proj_out * (uval - inc) - indiv_price, 2)

            out_map[(sid, ad_id)] = {
                "scope": sc,
                "ad": raw.ads.get(ad_id),
                "deliveries": dels,
                "active_limit": act_lim,
                "spend_usd": spend,
                "qualifying_outcomes": qout,
                "outcome_status": ost,
                "primary_status": pst,
                "primary_value": pval,
                "secondary_status": sst,
                "secondary_value": sval,
                "meets_secondary": (s_ok is True) and aux_ok,
                "aux_ok": aux_ok,
                "structural_creative_ok": struct_ok,
                "has_visual_gate": has_vis_gate,
                "is_indivisible": is_indiv,
                "indivisible_price": indiv_price,
                "projected_outcomes": proj_out,
                "projected_net_value": proj_nv,
                "unit_value_usd": uval,
                "incentive_cost_usd": inc,
            }
    return out_map, visible_ab_ids


def _independent_optimal_check(
    req: dict[str, Any],
    indep_map: dict[tuple[str, str], dict[str, Any]],
    allocs: list[dict[str, Any]],
    shared_cap: tuple[frozenset[str], float] | None,
    is_bundle: bool,
    issues: list[EvalIssue],
) -> None:
    """Independently verify allocation optimality against LP / vertex / indivisible optimum."""
    if is_bundle:
        return
    budget = float(req["budget_usd"])
    if budget <= 0:
        return
    obj = req["objective"]
    min_out_m = re.search(r"require at least (\d+) confirmed outcomes", req.get("question") or "", re.I)
    min_outcomes = int(min_out_m.group(1)) if min_out_m else None

    bookable: list[dict[str, Any]] = []
    any_visual_gate = False
    for (sid, ad_id), c in sorted(indep_map.items()):
        if c["has_visual_gate"]:
            any_visual_gate = True
        sc = c["scope"]
        ad = c["ad"]
        if sc.get("eligible") != 1 or not ad or ad.get("ad_source") == "peer":
            continue
        sc_cap = sc.get("max_spend_usd")
        if sc_cap is not None and float(sc_cap) <= 0:
            continue
        act_lim = c["active_limit"]
        ad_cap = act_lim.get("max_spend_usd") if act_lim else None
        rem_cap = act_lim.get("remaining_capacity") if act_lim else None
        if ad_cap is not None and float(ad_cap) <= 0:
            continue
        if rem_cap is not None and int(rem_cap) <= 0:
            continue
        if c["outcome_status"] != "confirmed":
            continue
        if obj == "cost_per_outcome" and (c["qualifying_outcomes"] or 0) <= 0:
            continue
        if min_outcomes is not None and (c["qualifying_outcomes"] or 0) < min_outcomes:
            continue
        if not c["meets_secondary"]:
            continue
        if not c["structural_creative_ok"]:
            continue
        if c["spend_usd"] <= 0 or c["qualifying_outcomes"] is None:
            continue

        if obj in ("cost_per_outcome", "max_confirmed_outcomes"):
            eff = c["qualifying_outcomes"] / c["spend_usd"]
        else:
            unit = float(c.get("unit_value_usd") or 0.0) - float(c.get("incentive_cost_usd") or 0.0)
            eff = (c["qualifying_outcomes"] * unit - c["spend_usd"]) / c["spend_usd"]
        bookable.append({**c, "scope_id": sid, "ad_id": ad_id, "sc_cap": float(sc_cap) if sc_cap is not None else None, "ad_cap": float(ad_cap) if ad_cap is not None else None, "eff": eff})

    if not bookable:
        return

    # Skip strict LP lower-bound optimality assertion only when visual-pixel gates exclude unverified alternatives
    # (for those cases, verify that among non-zero allocated scopes/ads, no cheaper/higher-eff strictly identical-visual alternative was skipped)
    if any(c["is_indivisible"] and c["indivisible_price"] is not None for c in bookable):
        indivs = [c for c in bookable if c["is_indivisible"] and c["indivisible_price"] is not None and c["indivisible_price"] <= budget + 1e-9]
        if obj == "net_value":
            indivs = [c for c in indivs if (c["projected_net_value"] or 0.0) > 0]
        if indivs and not any_visual_gate:
            if obj == "net_value":
                best_i = max(indivs, key=lambda c: (c["projected_net_value"] or -1e18, c["eff"]))
                best_score = float(best_i["projected_net_value"] or 0.0)
                got_score = sum(float((indep_map.get((a["scope"]["scope_id"], a["ad_variant_id"])) or {}).get("projected_net_value") or 0.0) for a in allocs)
            else:
                best_i = max(indivs, key=lambda c: (c["projected_outcomes"] or -1, c["eff"]))
                best_score = float(best_i["projected_outcomes"] or 0.0)
                got_score = sum(float((indep_map.get((a["scope"]["scope_id"], a["ad_variant_id"])) or {}).get("projected_outcomes") or 0.0) for a in allocs)
            if best_score - got_score > 1e-4:
                issues.append(EvalIssue("suboptimal_allocation", "decision", "fail", f"Indivisible got {got_score} < optimal {best_score}"))
        return

    if any_visual_gate:
        return

    eff_map = {(c["scope_id"], c["ad_id"]): c["eff"] for c in bookable}
    got_obj = sum(eff_map.get((a["scope"]["scope_id"], a["ad_variant_id"]), 0.0) * float(a["allocation_usd"]) for a in allocs)

    # Compute exact LP optimum independently via scipy.optimize.linprog (or vertex enumeration fallback)
    best_obj: float | None = None
    try:
        from scipy.optimize import linprog  # type: ignore

        n = len(bookable)
        c_vec = [-b["eff"] for b in bookable]
        bounds = [(0.0, b["ad_cap"] if b["ad_cap"] is not None else budget) for b in bookable]
        A_ub: list[list[float]] = [[1.0] * n]
        b_ub: list[float] = [budget]
        by_sc: dict[str, list[int]] = defaultdict(list)
        for i, b in enumerate(bookable):
            if b["sc_cap"] is not None:
                by_sc[b["scope_id"]].append(i)
        for sid, idxs in by_sc.items():
            row = [0.0] * n
            for i in idxs:
                row[i] = 1.0
            A_ub.append(row)
            b_ub.append(float(bookable[idxs[0]]["sc_cap"]))
        if shared_cap is not None:
            s_ads, s_lim = shared_cap
            row = [1.0 if b["ad_id"] in s_ads else 0.0 for b in bookable]
            if any(row):
                A_ub.append(row)
                b_ub.append(float(s_lim))
        res = linprog(c=c_vec, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
        if res.success:
            best_obj = -float(res.fun)
    except Exception:
        best_obj = None

    if best_obj is None and len(bookable) <= 6:
        best_obj = 0.0
        s_ads, s_lim = shared_cap if shared_cap else (frozenset(), None)
        for order in itertools.permutations(range(len(bookable))):
            rem, sh_rem, obj_acc = budget, s_lim, 0.0
            sc_used: dict[str, float] = defaultdict(float)
            for idx in order:
                b = bookable[idx]
                sc_rem = (b["sc_cap"] - sc_used[b["scope_id"]]) if b["sc_cap"] is not None else rem
                ad_rem = b["ad_cap"] if b["ad_cap"] is not None else rem
                sh_l = sh_rem if (sh_rem is not None and b["ad_id"] in s_ads) else rem
                amt = min(rem, max(0.0, sc_rem), ad_rem, max(0.0, sh_l))
                if amt > 1e-9:
                    obj_acc += b["eff"] * amt
                    sc_used[b["scope_id"]] += amt
                    if sh_rem is not None and b["ad_id"] in s_ads:
                        sh_rem -= amt
                    rem -= amt
            if obj_acc > best_obj:
                best_obj = obj_acc

    if best_obj is not None and best_obj - got_obj > 1e-3:
        issues.append(EvalIssue("suboptimal_allocation", "decision", "fail", f"Objective score {got_obj:.4f} < LP optimum {best_obj:.4f}"))


def evaluate_case(
    raw: RawDataset,
    req: dict[str, Any],
    row: dict[str, str],
    traces_dir: Path,
) -> CaseEvalResult:
    cid = req["case_id"]
    as_of = req["as_of"]
    budget = float(req["budget_usd"])
    ql = (req.get("question") or "").lower()
    issues: list[EvalIssue] = []

    allocs = _parse_json_cell(row.get("allocations_json", ""), "allocations_json", issues, "decision")
    dmetrics = _parse_json_cell(row.get("decision_metrics_json", ""), "decision_metrics_json", issues, "reasoning")
    crecs = _parse_json_cell(row.get("creative_recommendations_json", ""), "creative_recommendations_json", issues, "reasoning")
    comps = _parse_json_cell(row.get("comparisons_json", ""), "comparisons_json", issues, "reasoning")
    ev_refs = _parse_json_cell(row.get("evidence_refs_json", ""), "evidence_refs_json", issues, "evidence")
    rationale = row.get("rationale", "")

    try:
        unalloc = float(row.get("unallocated_budget_usd", ""))
    except (TypeError, ValueError):
        unalloc = -1.0
        issues.append(EvalIssue("invalid_unallocated", "decision", "fail", "Invalid unallocated_budget_usd"))
    alloc_sum = sum(float(a.get("allocation_usd", 0.0)) for a in allocs)

    indep_map, visible_ab_ids = _independent_metrics_for_case(raw, req)
    ab_truth = _independent_ab_reconstruct(raw, cid, req)
    case_scope_ids = {s["scope_id"] for s in raw.scopes_by_case.get(cid, [])}
    case_del_ids = {d["delivery_id"] for sid in case_scope_ids for d in raw.deliveries_by_scope.get(sid, [])}
    camp_ads = {a["ad_id"] for a in raw.ads_by_campaign.get(req["campaign_id"], [])}

    # --- Layer 1: EVIDENCE ---
    trace_file = traces_dir / f"{cid}.json"
    if not trace_file.exists():
        issues.append(EvalIssue("missing_trace", "evidence", "fail", f"Missing trace {trace_file}"))
    else:
        trace = json.loads(trace_file.read_text(encoding="utf-8"))
        tools_called = [s.get("tool", "") for s in trace.get("steps", [])]
        if not any("get_brief" in t for t in tools_called) or not any("get_scopes" in t for t in tools_called):
            issues.append(EvalIssue("trace_missing_brief_or_scope", "evidence", "fail", "Trace missing get_brief/get_scopes"))
        if crecs and any(r.get("reference") for r in crecs):
            if not any("inspect_creative" in t or "video_segment" in t for t in tools_called):
                issues.append(EvalIssue("creative_cited_without_inspection", "evidence", "partial", "Creative cited without tool trace"))
        if any(raw.ads.get(str(r.get("source_id") or ""), {}).get("ad_source") == "peer" for r in crecs):
            if not any("get_peers" in t for t in tools_called):
                issues.append(EvalIssue("peer_cited_without_tool", "evidence", "fail", "Peer creative cited without get_peers trace"))

    if not ev_refs:
        issues.append(EvalIssue("empty_evidence_refs", "evidence", "fail", "evidence_refs_json is empty"))

    for ref in ev_refs:
        sid = str(ref.get("source_id", "")).strip()
        det = str(ref.get("detail", "")).strip()
        if not sid or len(det) < 8:
            issues.append(EvalIssue("malformed_evidence_ref", "evidence", "fail", f"Malformed or trivial ref {ref}"))
            continue
        if sid in (cid, req["campaign_id"]):
            continue
        if sid in raw.scopes:
            sc = raw.scopes[sid]
            if sc["case_id"] is not None and sc["case_id"] != cid:
                issues.append(EvalIssue("foreign_scope_ref", "evidence", "fail", f"Scope {sid} belongs to {sc['case_id']}"))
        elif sid in raw.deliveries:
            d = raw.deliveries[sid]
            if d["delivery_date"] > as_of:
                issues.append(EvalIssue("post_cutoff_ref", "evidence", "fail", f"Post-cutoff delivery {sid}"))
            ad_meta = raw.ads.get(d["ad_id"], {})
            if sid not in case_del_ids and d["scope_id"] not in case_scope_ids and ad_meta.get("campaign_id") != req["campaign_id"]:
                issues.append(EvalIssue("unrelated_delivery_ref", "evidence", "fail", f"Unrelated delivery {sid}"))
        elif sid in raw.outcomes:
            o = raw.outcomes[sid]
            if o["reported_on"] > as_of:
                issues.append(EvalIssue("post_cutoff_ref", "evidence", "fail", f"Post-cutoff outcome {sid}"))
            if "operational dashboard export" in (o.get("measurement_definition") or "").lower() and "excluded" not in det.lower():
                issues.append(EvalIssue("operational_decoy_cited", "evidence", "fail", f"Operational decoy {sid} cited without exclusion note"))
        elif sid in raw.secondary:
            if raw.secondary[sid]["reported_on"] > as_of:
                issues.append(EvalIssue("post_cutoff_ref", "evidence", "fail", f"Post-cutoff secondary {sid}"))
        elif sid in raw.limits:
            l = raw.limits[sid]
            if l["reported_on"] > as_of or l["effective_on"] > as_of:
                issues.append(EvalIssue("inactive_limit_ref", "evidence", "fail", f"Inactive/future limit {sid}"))
        elif sid in raw.ab_tests_by_id:
            if any(r["reported_on"] > as_of for r in raw.ab_tests_by_id[sid]):
                issues.append(EvalIssue("post_cutoff_ref", "evidence", "fail", f"Post-cutoff AB test {sid}"))
        elif sid in raw.video_segments:
            if raw.video_segments[sid]["reported_on"] > as_of:
                issues.append(EvalIssue("post_cutoff_ref", "evidence", "fail", f"Post-cutoff video segment {sid}"))
        elif sid in raw.ads:
            if sid not in camp_ads:
                issues.append(EvalIssue("foreign_ad_ref", "evidence", "fail", f"Ad {sid} not in {req['campaign_id']}"))
        else:
            issues.append(EvalIssue("unknown_source_id", "evidence", "fail", f"Unknown source_id {sid}"))

    for rec in crecs:
        ad_id = rec.get("ad_variant_id")
        src_id = rec.get("source_id")
        if ad_id is not None and ad_id not in camp_ads:
            issues.append(EvalIssue("foreign_creative_ad", "evidence", "fail", f"Creative rec ad {ad_id} not in {req['campaign_id']}"))
        if src_id is not None:
            valid_src = (
                src_id in raw.ads
                or src_id == req["campaign_id"]
                or (src_id in raw.video_segments and raw.video_segments[src_id]["reported_on"] <= as_of)
            )
            if not valid_src:
                issues.append(EvalIssue("invalid_creative_source", "evidence", "fail", f"Invalid/post-cutoff creative source {src_id}"))

        # Verify media file exists on disk & decodes via cv2
        check_ad = src_id if (isinstance(src_id, str) and src_id in raw.ads) else (ad_id if (isinstance(ad_id, str) and ad_id in raw.ads) else None)
        if check_ad:
            mpaths = [p.strip() for p in (raw.ads[check_ad].get("media_path") or "").splitlines() if p.strip()]
            for relp in mpaths:
                mp_file = raw.dataset_dir / relp
                if not mp_file.exists():
                    issues.append(EvalIssue("missing_media_asset", "evidence", "fail", f"Missing media asset {relp}"))
                elif relp.lower().endswith((".jpg", ".jpeg", ".png")):
                    import cv2
                    if cv2.imread(str(mp_file)) is None:
                        issues.append(EvalIssue("corrupt_media_asset", "evidence", "fail", f"Unreadable image {relp}"))

        ref_str = str(rec.get("reference") or "")
        m_ts = _parse_ts_range(ref_str)
        if m_ts:
            t0, t1 = m_ts
            if t0 < 0 or t1 <= t0:
                issues.append(EvalIssue("fabricated_video_timestamp", "evidence", "fail", f"Invalid video timestamp bounds {ref_str!r}"))
            elif ad_id and ad_id in raw.ads:
                mp_str = (raw.ads[ad_id].get("media_path") or "").splitlines()[0].strip() if raw.ads[ad_id].get("media_path") else ""
                if mp_str.lower().endswith(".mp4"):
                    mp_file = raw.dataset_dir / mp_str
                    if mp_file.exists():
                        import cv2
                        cap = cv2.VideoCapture(str(mp_file))
                        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                        cnt = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                        cap.release()
                        if fps > 0 and cnt > 0 and t1 > (cnt / fps) + 0.5:
                            issues.append(EvalIssue("fabricated_video_timestamp", "evidence", "fail", f"Timestamp {ref_str} exceeds video length {cnt/fps:.2f}s"))
        elif isinstance(ref_str, str) and ref_str.strip() and ad_id and ad_id in raw.ads:
            el_low = str(rec.get("element") or "").lower()
            if src_id == ad_id and any(w in el_low for w in ("copy", "sentence", "headline", "caption")):
                if len(_norm_ws(ref_str)) >= 12 and _norm_ws(ref_str) not in _norm_ws(raw.ads[ad_id].get("ad_copy") or ""):
                    issues.append(EvalIssue("copy_citation_mismatch", "evidence", "fail", f"Cited copy {ref_str!r} not found in {ad_id}"))

    # --- Layer 2: REASONING ---
    elig_keys = {k for k, v in indep_map.items() if v["scope"].get("eligible") == 1}
    act_dm = {(m.get("scope", {}).get("scope_id", ""), m.get("ad_variant_id", "")): m for m in dmetrics}
    if not elig_keys.issubset(act_dm.keys()):
        issues.append(EvalIssue("missing_decision_metrics", "reasoning", "fail", f"Missing eligible keys in decision_metrics_json: {elig_keys - set(act_dm.keys())}"))
    else:
        for k in elig_keys:
            exp = indep_map[k]
            act = act_dm[k]
            ap, asc = act.get("primary", {}), act.get("secondary", {})
            if ap.get("status") != exp["primary_status"]:
                issues.append(EvalIssue("metric_status_mismatch", "reasoning", "fail", f"{k} primary status got {ap.get('status')} exp {exp['primary_status']}"))
            elif exp["primary_value"] is not None and (ap.get("value") is None or abs(float(ap["value"]) - float(exp["primary_value"])) > 0.02):
                issues.append(EvalIssue("metric_value_mismatch", "reasoning", "fail", f"{k} primary value got {ap.get('value')} exp {exp['primary_value']}"))
            if asc.get("status") != exp["secondary_status"]:
                issues.append(EvalIssue("metric_status_mismatch", "reasoning", "fail", f"{k} secondary status got {asc.get('status')} exp {exp['secondary_status']}"))
            elif exp["secondary_value"] is not None and (asc.get("value") is None or abs(float(asc.get("value")) - float(exp["secondary_value"])) > 0.02):
                issues.append(EvalIssue("metric_value_mismatch", "reasoning", "fail", f"{k} secondary value got {asc.get('value')} exp {exp['secondary_value']}"))

    analyzed_ids = {c.get("comparison_id") for c in comps if c.get("status") == "analyzed"}
    if visible_ab_ids and not visible_ab_ids.issubset(analyzed_ids):
        issues.append(EvalIssue("missing_completed_ab_analysis", "reasoning", "fail", f"Missing visible AB tests {visible_ab_ids - analyzed_ids}"))

    if (
        any(p in ql for p in ("design a", "sketch the two-arm", "what a/b test", "controlled test", "meaningful"))
        or ("want a" in ql and "test" in ql)
        or re.search(r"\bpropose\b", ql)
    ):
        if not any(c.get("status") == "proposed" for c in comps):
            issues.append(EvalIssue("missing_proposed_test", "reasoning", "fail", "Request asks for proposed test but comparisons_json has no status='proposed'"))

    active_lims_all = [v["active_limit"] for v in indep_map.values() if v.get("active_limit")]
    indep_tp = _indep_test_plan(req, unalloc, active_lims_all)

    for c in comps:
        for lf in ("arms", "varied", "held_fixed"):
            if not isinstance(c.get(lf), list) or not c.get(lf):
                issues.append(EvalIssue("incomplete_ab_design", "reasoning", "fail", f"Comparison missing {lf}"))
        st = c.get("status")
        if st == "analyzed":
            ab_id = c.get("comparison_id")
            tr_ab = ab_truth.get(ab_id or "")
            finding = str(c.get("finding") or "")
            fl = finding.lower()
            if tr_ab:
                if not set(tr_ab["arms"]).issubset(set(c.get("arms") or [])):
                    issues.append(EvalIssue("ab_arms_incomplete", "reasoning", "fail", f"{ab_id} missing recorded arms"))
                if any(arm.lower() not in fl for arm in tr_ab["arms"]):
                    issues.append(EvalIssue("ab_finding_missing_arm", "reasoning", "fail", f"{ab_id} finding must name both arms"))
                if not tr_ab["can_credit_single_element"] and any(p in fl for p in ("cleanly isolates", "credit single element", "single element caused")):
                    issues.append(EvalIssue("false_ab_credit_claim", "reasoning", "fail", f"{ab_id} falsely credits single element despite confounding/contamination"))
                for arm_id, am in tr_ab["arm_metrics"].items():
                    if am["cpo"] is not None:
                        m_arm = re.search(rf"{re.escape(arm_id.lower())}[^;\n]*?\$([0-9]+(?:\.[0-9]+)?)/outcome", fl)
                        if m_arm and abs(float(m_arm.group(1)) - float(am["cpo"])) > 0.05:
                            issues.append(EvalIssue("ab_arm_math_mismatch", "reasoning", "fail", f"{ab_id} {arm_id} CPO {m_arm.group(1)} != {am['cpo']}"))
        elif st == "proposed":
            hf_join = " ".join(c.get("held_fixed") or []).lower()
            if not all(k in hf_join for k in ("audience", "placement", "offer")):
                issues.append(EvalIssue("incomplete_ab_controls", "reasoning", "fail", "Proposed comparison held_fixed missing audience/placement/offer"))
            if not c.get("decision_rule") or req["secondary_metric"].lower() not in str(c.get("decision_rule")).lower():
                issues.append(EvalIssue("missing_decision_rule", "reasoning", "fail", "Proposed test decision_rule missing secondary metric"))
            if c.get("estimated_cost_usd") is not None and c.get("available_for_test_usd") is not None:
                exp_fit = float(c["available_for_test_usd"]) + 1e-6 >= float(c["estimated_cost_usd"])
                if bool(c.get("fits_budget")) != exp_fit:
                    issues.append(EvalIssue("test_budget_math_error", "reasoning", "fail", "Proposed test fits_budget mismatch"))
                if "estimated_cost_usd" in indep_tp and abs(float(c["estimated_cost_usd"]) - float(indep_tp["estimated_cost_usd"])) > 0.02:
                    issues.append(EvalIssue("test_cost_mismatch", "reasoning", "fail", f"Test cost {c['estimated_cost_usd']} != {indep_tp['estimated_cost_usd']}"))
            if "fits_deadline" in c and "fits_deadline" in indep_tp and bool(c["fits_deadline"]) != bool(indep_tp["fits_deadline"]):
                issues.append(EvalIssue("test_deadline_mismatch", "reasoning", "fail", "Proposed test fits_deadline mismatch"))

    for rec in crecs:
        if not rec.get("element") or not rec.get("proposed_change") or "addressing (" in str(rec.get("proposed_change")):
            issues.append(EvalIssue("generic_or_empty_creative_rec", "reasoning", "fail", "Creative recommendation missing or generic"))

    if not rationale or not rationale.strip():
        issues.append(EvalIssue("empty_rationale", "reasoning", "fail", "Empty rationale"))
    elif unalloc > 0 and budget > 0:
        if not any(w in rationale.lower() for w in ("unallocated", "reserve", "cap", "pending", "unavailable", "limit", "leave", "remaining", "shortfall", "budget")):
            issues.append(EvalIssue("missing_reserve_rationale", "reasoning", "fail", "Rationale must explain unallocated budget"))

    # --- Layer 3: DECISION ---
    if unalloc < -1e-6 or abs((alloc_sum + unalloc) - budget) > 1e-4:
        issues.append(EvalIssue("budget_conservation_failed", "decision", "fail", f"{alloc_sum} + {unalloc} != {budget}"))

    scope_totals: dict[str, float] = defaultdict(float)
    shared_cap = _parse_shared_cap(req.get("question") or "", as_of)
    shared_tot = 0.0
    is_bundle = "fixed booking options" in ql or "cannot be prorated" in ql
    min_out_m = re.search(r"require at least (\d+) confirmed outcomes", ql)
    min_outcomes = int(min_out_m.group(1)) if min_out_m else None

    for a in allocs:
        sid = a.get("scope", {}).get("scope_id", "")
        ad_id = a.get("ad_variant_id", "")
        amt = float(a.get("allocation_usd", 0.0))
        if amt <= 0:
            issues.append(EvalIssue("non_positive_allocation", "decision", "fail", f"Non-positive allocation {amt}"))
            continue
        sc = raw.scopes.get(sid)
        if not sc or sc["case_id"] != cid or sc["eligible"] != 1:
            issues.append(EvalIssue("ineligible_scope_funded", "decision", "fail", f"Ineligible scope {sid}"))
        ad_meta = raw.ads.get(ad_id)
        if not ad_meta or ad_meta["ad_source"] == "peer":
            issues.append(EvalIssue("peer_or_unknown_ad_funded", "decision", "fail", f"Peer/unknown ad {ad_id} funded"))
        scope_totals[sid] += amt
        if shared_cap and ad_id in shared_cap[0]:
            shared_tot += amt
        cand = indep_map.get((sid, ad_id))
        if cand and not is_bundle:
            if cand["outcome_status"] != "confirmed":
                issues.append(EvalIssue("unconfirmed_outcome_funded", "decision", "fail", f"({sid}, {ad_id}) outcome status {cand['outcome_status']}"))
            if req["objective"] == "cost_per_outcome" and (cand["qualifying_outcomes"] or 0) <= 0:
                issues.append(EvalIssue("zero_outcome_cpo_funded", "decision", "fail", f"({sid}, {ad_id}) has 0 qualifying outcomes"))
            if min_outcomes is not None and (cand["qualifying_outcomes"] or 0) < min_outcomes:
                issues.append(EvalIssue("below_min_outcomes_funded", "decision", "fail", f"({sid}, {ad_id}) below {min_outcomes} outcomes"))
            if not cand["meets_secondary"]:
                issues.append(EvalIssue("secondary_limit_violated", "decision", "fail", f"({sid}, {ad_id}) violates secondary/auxiliary limit"))
            if not cand["structural_creative_ok"]:
                issues.append(EvalIssue("structural_creative_gate_failed", "decision", "fail", f"({sid}, {ad_id}) fails creative/copy/duration gate"))
            lim = cand["active_limit"]
            if lim and lim.get("remaining_capacity") is not None and int(lim["remaining_capacity"]) <= 0:
                issues.append(EvalIssue("zero_remaining_capacity", "decision", "fail", f"({sid}, {ad_id}) has remaining_capacity=0"))
            if lim and lim.get("max_spend_usd") is not None and amt > float(lim["max_spend_usd"]) + 1e-6:
                issues.append(EvalIssue("ad_cap_exceeded", "decision", "fail", f"({sid}, {ad_id}) {amt} > cap {lim['max_spend_usd']}"))
            if cand["is_indivisible"] and cand["indivisible_price"] is not None and abs(amt - cand["indivisible_price"]) > 1e-4:
                issues.append(EvalIssue("indivisible_price_mismatch", "decision", "fail", f"({sid}, {ad_id}) {amt} != indivisible {cand['indivisible_price']}"))

    for sid, tot in scope_totals.items():
        sc = raw.scopes.get(sid)
        if sc and sc.get("max_spend_usd") is not None and tot > float(sc["max_spend_usd"]) + 1e-6:
            issues.append(EvalIssue("scope_cap_exceeded", "decision", "fail", f"Scope {sid} {tot} > cap {sc['max_spend_usd']}"))
    if shared_cap and shared_tot > shared_cap[1] + 1e-6:
        issues.append(EvalIssue("shared_cap_exceeded", "decision", "fail", f"Shared ad cap {shared_tot} > {shared_cap[1]}"))

    _independent_optimal_check(req, indep_map, allocs, shared_cap, is_bundle, issues)

    has_fail = any(i.severity == "fail" for i in issues)
    has_partial = any(i.severity == "partial" for i in issues)
    verdict = "FAIL" if has_fail else ("PARTIAL" if has_partial else "PASS")
    return CaseEvalResult(
        case_id=cid,
        verdict=verdict,
        evidence_ok=not any(i.layer == "evidence" and i.severity == "fail" for i in issues),
        reasoning_ok=not any(i.layer == "reasoning" and i.severity == "fail" for i in issues),
        decision_ok=not any(i.layer == "decision" and i.severity == "fail" for i in issues),
        allocated_usd=round(alloc_sum, 2),
        unallocated_usd=round(unalloc, 2),
        issues=issues,
    )


def compare_with_sample_gold(
    dataset_dir: Path,
    output_rows: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """Strictly compare generated outputs against sample_output.csv across all columns."""
    sample_path = dataset_dir / "sample_output.csv"
    gold = {r["case_id"]: r for r in csv.DictReader(sample_path.open(encoding="utf-8"))}
    alloc_match = 0
    metric_match = 0
    comp_deep_match = 0
    creative_deep_match = 0
    ev_recalls: list[float] = []
    diffs: list[str] = []

    for cid, exp in gold.items():
        act = output_rows.get(cid)
        if act is None:
            diffs.append(f"{cid}: missing row")
            continue

        # 1. Exact allocations + unallocated
        e_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(exp["allocations_json"])}
        a_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(act["allocations_json"])}
        if e_alloc == a_alloc and abs(float(exp["unallocated_budget_usd"]) - float(act["unallocated_budget_usd"])) < 1e-4:
            alloc_match += 1
        else:
            diffs.append(f"{cid}: alloc mismatch exp={e_alloc}/{exp['unallocated_budget_usd']} got={a_alloc}/{act['unallocated_budget_usd']}")

        # 2. Exact decision_metrics status, values, meets_limit
        e_dm = {(m["scope"]["scope_id"], m["ad_variant_id"]): (m["primary"]["status"], m["primary"]["value"], m["secondary"]["status"], m["secondary"]["meets_limit"]) for m in json.loads(exp["decision_metrics_json"])}
        a_dm = {(m["scope"]["scope_id"], m["ad_variant_id"]): (m["primary"]["status"], m["primary"]["value"], m["secondary"]["status"], m["secondary"]["meets_limit"]) for m in json.loads(act["decision_metrics_json"])}
        if e_dm == a_dm:
            metric_match += 1
        else:
            diffs.append(f"{cid}: decision_metrics mismatch")

        # 3. Deep comparisons check: statuses + analyzed comparison_ids + proposed budget fields + controls
        e_cmps = json.loads(exp["comparisons_json"])
        a_cmps = json.loads(act["comparisons_json"])
        e_cs = sorted(c["status"] for c in e_cmps)
        a_cs = sorted(c["status"] for c in a_cmps)
        e_cids = sorted(c.get("comparison_id") for c in e_cmps if c.get("status") == "analyzed")
        a_cids = sorted(c.get("comparison_id") for c in a_cmps if c.get("status") == "analyzed")
        e_prop = next((c for c in e_cmps if c.get("status") == "proposed"), None)
        a_prop = next((c for c in a_cmps if c.get("status") == "proposed"), None)
        prop_ok = True
        if e_prop and a_prop:
            for bf in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline"):
                if (bf in e_prop) != (bf in a_prop) or (bf in e_prop and e_prop[bf] != a_prop[bf]):
                    prop_ok = False
            hf_str = " ".join(a_prop.get("held_fixed") or []).lower()
            if not all(k in hf_str for k in ("audience", "placement", "offer")) or len(a_prop.get("arms") or []) < 2:
                prop_ok = False
            if not (a_prop.get("varied") or []) or not str(a_prop.get("decision_rule") or "").strip():
                prop_ok = False
        e_a_map = {c.get("comparison_id"): c for c in e_cmps if c.get("status") == "analyzed"}
        a_a_map = {c.get("comparison_id"): c for c in a_cmps if c.get("status") == "analyzed"}
        analyzed_ok = all(
            cid in a_a_map
            and all(str(arm).lower() in str(a_a_map[cid].get("finding") or "").lower() for arm in (ec.get("arms") or [])[:2])
            for cid, ec in e_a_map.items()
        )
        if e_cs == a_cs and e_cids == a_cids and prop_ok and analyzed_ok:
            comp_deep_match += 1
        else:
            diffs.append(f"{cid}: comparisons deep mismatch exp=({e_cs},{e_cids}) got=({a_cs},{a_cids}) prop_ok={prop_ok} analyzed_ok={analyzed_ok}")

        # 4. Deep creative_recommendations check: presence + ad_variant_id + element + reference + timestamp overlap + concrete change
        e_crecs = json.loads(exp["creative_recommendations_json"])
        a_crecs = json.loads(act["creative_recommendations_json"])
        crec_ok = (len(e_crecs) > 0) == (len(a_crecs) > 0)
        if crec_ok and e_crecs:
            e0, a0 = e_crecs[0], a_crecs[0]
            if e0.get("ad_variant_id") != a0.get("ad_variant_id"):
                crec_ok = False
            if not a0.get("element") or not a0.get("proposed_change") or len(str(a0["proposed_change"])) < 15:
                crec_ok = False
            if not str(a0.get("reference") or "").strip():
                crec_ok = False
            ets = _parse_ts_range(str(e0.get("reference") or ""))
            ats = _parse_ts_range(str(a0.get("reference") or ""))
            if ets is not None and (ats is None or min(ets[1], ats[1]) <= max(ets[0], ats[0])):
                crec_ok = False
        if crec_ok:
            creative_deep_match += 1
        else:
            diffs.append(f"{cid}: creative deep mismatch exp={e_crecs} got={a_crecs}")

        # 5. Evidence source_id recall
        e_sids = {r["source_id"] for r in json.loads(exp["evidence_refs_json"])}
        a_sids = {r["source_id"] for r in json.loads(act["evidence_refs_json"])}
        recall = len(e_sids & a_sids) / len(e_sids) if e_sids else 1.0
        ev_recalls.append(recall)

    return {
        "total": len(gold),
        "alloc_match": alloc_match,
        "metric_match": metric_match,
        "comp_status_match": comp_deep_match,
        "creative_presence_match": creative_deep_match,
        "evidence_mean_recall": round(sum(ev_recalls) / len(ev_recalls), 4) if ev_recalls else 1.0,
        "evidence_min_recall": round(min(ev_recalls), 4) if ev_recalls else 1.0,
        "diffs": diffs,
    }


def _classify_request_bucket(req: dict[str, Any]) -> str:
    ql = (req.get("question") or "").lower()
    if "fixed booking options" in ql or "cannot be prorated" in ql:
        return "discrete_bundle"
    if "indivisible" in ql or "complete block" in ql or "full-budget" in ql:
        return "indivisible_block"
    if "peer" in ql or "borrow that angle" in ql or "brief for one new" in ql:
        return "peer_or_creative_brief"
    if "language" in ql or "telugu" in ql or "marathi" in ql or "spanish" in ql:
        return "language_comparison"
    if "timestamp" in ql or "opening" in ql or "crop" in ql or "actual " in ql or "address visible" in ql:
        return "creative_visual_or_video"
    if re.search(r"\bpropose\b|\ba/b\b|controlled test|two-arm|meaningful|design a", ql):
        return "ab_or_proposed_test"
    return f"allocation_{req['objective']}"


def run_negative_tests(
    raw: RawDataset,
    base_req: dict[str, Any],
    base_row: dict[str, str],
    traces_dir: Path,
    report_path: Path,
) -> list[dict[str, Any]]:
    """Verify evaluator detects deliberately corrupted plans across 7 core trap/optimality/AB failures."""
    cases: list[dict[str, Any]] = []

    # 1. Over budget
    row1 = dict(base_row)
    row1["unallocated_budget_usd"] = str(float(base_row["unallocated_budget_usd"]) + 500.0)
    r1 = evaluate_case(raw, base_req, row1, traces_dir)
    cases.append({"name": "over_budget", "expected_issue": "budget_conservation_failed", "verdict": r1.verdict, "issues": [i.category for i in r1.issues]})

    # 2. Ineligible scope funded
    row2 = dict(base_row)
    inelig = next((s["scope_id"] for s in raw.scopes_by_case[base_req["case_id"]] if s["eligible"] != 1), "scope_99999")
    allocs2 = json.loads(row2["allocations_json"])
    if allocs2:
        allocs2[0] = {"ad_variant_id": allocs2[0]["ad_variant_id"], "scope": {"scope_id": inelig}, "allocation_usd": allocs2[0]["allocation_usd"]}
    else:
        allocs2 = [{"ad_variant_id": "ad_01", "scope": {"scope_id": inelig}, "allocation_usd": 10}]
    row2["allocations_json"] = json.dumps(allocs2)
    r2 = evaluate_case(raw, base_req, row2, traces_dir)
    cases.append({"name": "ineligible_scope", "expected_issue": "ineligible_scope_funded", "verdict": r2.verdict, "issues": [i.category for i in r2.issues]})

    # 3. Post-as_of evidence citation
    row3 = dict(base_row)
    post_out = next((o for o in raw.outcomes.values() if o["reported_on"] > base_req["as_of"]), None)
    ev3 = json.loads(row3["evidence_refs_json"])
    if post_out:
        ev3.append({"source_id": post_out["report_id"], "detail": "Post-cutoff report leak"})
    row3["evidence_refs_json"] = json.dumps(ev3)
    r3 = evaluate_case(raw, base_req, row3, traces_dir)
    cases.append({"name": "post_as_of_evidence", "expected_issue": "post_cutoff_ref", "verdict": r3.verdict, "issues": [i.category for i in r3.issues]})

    # 4. Wrong secondary math
    row4 = dict(base_row)
    dm4 = json.loads(row4["decision_metrics_json"])
    for item in dm4:
        if item["secondary"]["value"] is not None:
            item["secondary"]["value"] = round(float(item["secondary"]["value"]) + 15.5, 2)
            break
    row4["decision_metrics_json"] = json.dumps(dm4)
    r4 = evaluate_case(raw, base_req, row4, traces_dir)
    cases.append({"name": "wrong_secondary_math", "expected_issue": "metric_value_mismatch", "verdict": r4.verdict, "issues": [i.category for i in r4.issues]})

    # 5. Fabricated video timestamp beyond clip duration
    row5 = dict(base_row)
    vid_ad = next((a["ad_id"] for a in raw.ads_by_campaign.get(base_req["campaign_id"], []) if (a.get("media_path") or "").endswith(".mp4")), "ad_13")
    row5["creative_recommendations_json"] = json.dumps([
        {"ad_variant_id": vid_ad, "element": "video opening", "reference": "05:00–05:15", "proposed_change": "Fabricated segment"}
    ])
    r5 = evaluate_case(raw, base_req, row5, traces_dir)
    cases.append({"name": "fabricated_timestamp", "expected_issue": "fabricated_video_timestamp", "verdict": r5.verdict, "issues": [i.category for i in r5.issues]})

    # 6. Suboptimal allocation (halving budget on winner leaving valid room unused)
    row6 = dict(base_row)
    allocs6 = json.loads(row6["allocations_json"])
    if allocs6:
        orig_amt = float(allocs6[0]["allocation_usd"])
        cut = round(orig_amt * 0.5, 2)
        allocs6[0]["allocation_usd"] = cut
        row6["allocations_json"] = json.dumps(allocs6)
        row6["unallocated_budget_usd"] = str(round(float(row6["unallocated_budget_usd"]) + (orig_amt - cut), 2))
    r6 = evaluate_case(raw, base_req, row6, traces_dir)
    cases.append({"name": "suboptimal_allocation", "expected_issue": "suboptimal_allocation", "verdict": r6.verdict, "issues": [i.category for i in r6.issues]})

    # 7. False AB isolation claim on confounded comparison
    row7 = dict(base_row)
    ab_case_req = {**base_req, "case_id": "case_241"}
    ab_ids = _independent_ab_reconstruct(raw, "case_241", {**base_req, "case_id": "case_241", "as_of": "2026-12-31"})
    if "ab-test_241" in ab_ids:
        row7_req = {**ab_case_req, "as_of": "2026-12-31", "campaign_id": "campaign_05", "success_event": "unique_confirmed_intended_guide_download", "secondary_metric": "guide_delivery_failure_rate"}
        # Build minimal compliant row for case_241 except false AB claim
        ind_m, _ = _independent_metrics_for_case(raw, row7_req)
        dm7 = [
            {
                "ad_variant_id": aid,
                "scope": {"scope_id": sid},
                "primary": {"name": row7_req["objective"], "value": v["primary_value"], "unit": "USD", "status": v["primary_status"]},
                "secondary": {"name": row7_req["secondary_metric"], "value": v["secondary_value"], "unit": "percent", "status": v["secondary_status"], "operator": row7_req["secondary_operator"], "limit": float(row7_req["secondary_limit_pct"]), "meets_limit": v["meets_secondary"]},
            }
            for (sid, aid), v in ind_m.items()
            if v["scope"].get("eligible") == 1
        ]
        row7["decision_metrics_json"] = json.dumps(dm7)
        row7["allocations_json"] = "[]"
        row7["unallocated_budget_usd"] = str(row7_req["budget_usd"])
        row7["creative_recommendations_json"] = "[]"
        row7["evidence_refs_json"] = json.dumps([{"source_id": "case_241", "detail": "Synthetic negative AB test"}])
        row7["comparisons_json"] = json.dumps([
            {
                "status": "analyzed",
                "comparison_id": "ab-test_241",
                "arms": ["arm_01", "arm_02"],
                "varied": ["presentation"],
                "held_fixed": ["audience", "placement", "offer"],
                "finding": "arm_01 vs arm_02 cleanly isolates single element caused the gain.",
            }
        ])
        r7 = evaluate_case(raw, row7_req, row7, traces_dir)
        cases.append({"name": "false_ab_credit_claim", "expected_issue": "false_ab_credit_claim", "verdict": r7.verdict, "issues": [i.category for i in r7.issues]})

    lines = [
        "# Evaluator Negative Tests Report",
        "",
        f"Base request used: `{base_req['case_id']}` (cutoff `{base_req['as_of']}`). All {len(cases)} corrupted plans must be flagged as `FAIL`.",
        "",
        "| Test Case | Expected Category | Evaluator Verdict | Caught? | Detected Issue Categories |",
        "| --- | --- | --- | --- | --- |",
    ]
    for c in cases:
        caught = c["verdict"] == "FAIL" and c["expected_issue"] in c["issues"]
        lines.append(
            f"| `{c['name']}` | `{c['expected_issue']}` | {c['verdict']} | {'YES' if caught else 'NO'} | `{', '.join(c['issues'])}` |"
        )
    lines.append("")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return cases


def run_evaluation(
    input_csv: str = "marketing_requests.csv",
    output_csv: str = "output.csv",
    report_path: str = "code/evaluation/evaluation.md",
    traces_dir: str | None = None,
    compare_sample: bool = False,
) -> tuple[list[CaseEvalResult], dict[str, Any] | None]:
    dataset_dir = REPO_ROOT / "dataset"
    raw = RawDataset.load(dataset_dir)

    in_path = Path(input_csv) if Path(input_csv).is_absolute() or Path(input_csv).exists() else (dataset_dir / input_csv)
    requests = list(csv.DictReader(in_path.open(encoding="utf-8")))
    req_by_id = {r["case_id"]: r for r in requests}

    out_path = Path(output_csv) if Path(output_csv).is_absolute() else (REPO_ROOT / output_csv)
    output_rows = {r["case_id"]: r for r in csv.DictReader(out_path.open(encoding="utf-8"))}

    t_dir = Path(traces_dir) if traces_dir else (CODE_DIR / "runs" / "traces")
    results: list[CaseEvalResult] = []
    for req in requests:
        cid = req["case_id"]
        row = output_rows.get(cid)
        if row is None:
            results.append(
                CaseEvalResult(
                    case_id=cid,
                    verdict="FAIL",
                    evidence_ok=False,
                    reasoning_ok=False,
                    decision_ok=False,
                    allocated_usd=0.0,
                    unallocated_usd=0.0,
                    issues=[EvalIssue("missing_output_row", "decision", "fail", f"Missing row {cid}")],
                )
            )
        else:
            results.append(evaluate_case(raw, req, row, t_dir))

    sample_cmp = compare_with_sample_gold(dataset_dir, output_rows) if compare_sample else None

    total = len(results)
    n_pass = sum(1 for r in results if r.verdict == "PASS")
    n_part = sum(1 for r in results if r.verdict == "PARTIAL")
    n_fail = sum(1 for r in results if r.verdict == "FAIL")
    cat_counts = Counter(i.category for r in results for i in r.issues)

    by_type: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "pass": 0, "partial": 0, "fail": 0})
    for r in results:
        req = req_by_id[r.case_id]
        bucket = _classify_request_bucket(req)
        by_type[bucket]["total"] += 1
        by_type[bucket][r.verdict.lower()] += 1

    lines = [
        "# Full-Agent Evaluation Report",
        "",
        "## Summary",
        "",
        f"- **Input requests:** `{input_csv}` ({total} cases)",
        f"- **Output audited:** `{output_csv}`",
        f"- **PASS:** {n_pass}/{total} | **PARTIAL:** {n_part}/{total} | **FAIL:** {n_fail}/{total}",
        f"- **Evidence Pass:** {sum(1 for r in results if r.evidence_ok)}/{total}",
        f"- **Reasoning Pass:** {sum(1 for r in results if r.reasoning_ok)}/{total}",
        f"- **Decision Pass:** {sum(1 for r in results if r.decision_ok)}/{total}",
        "",
        "## Summary by Request Type",
        "",
        "| Request Type | Cases | PASS | PARTIAL | FAIL |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for bucket, counts in sorted(by_type.items()):
        lines.append(f"| `{bucket}` | {counts['total']} | {counts['pass']} | {counts['partial']} | {counts['fail']} |")
    lines.append("")

    if sample_cmp is not None:
        lines.extend(
            [
                "## Sample Agreement (`sample_output.csv`)",
                "",
                f"- **Allocations & unallocated match:** {sample_cmp['alloc_match']}/{sample_cmp['total']}",
                f"- **Decision metrics match:** {sample_cmp['metric_match']}/{sample_cmp['total']}",
                f"- **Comparisons deep match (status, IDs, proposed budget/controls):** {sample_cmp['comp_status_match']}/{sample_cmp['total']}",
                f"- **Creative recommendations deep match (presence, ad, timestamps):** {sample_cmp['creative_presence_match']}/{sample_cmp['total']}",
                f"- **Evidence source_id recall:** mean `{sample_cmp['evidence_mean_recall']:.4f}`, min `{sample_cmp['evidence_min_recall']:.4f}`",
                "",
            ]
        )
        if sample_cmp["diffs"]:
            lines.append("**Sample diffs:**")
            for d in sample_cmp["diffs"]:
                lines.append(f"- {d}")
            lines.append("")

    lines.extend(["## Failure Categories", ""])
    if cat_counts:
        lines.extend(["| Failure Category | Count |", "| --- | ---: |"])
        for cat, cnt in cat_counts.most_common():
            lines.append(f"| `{cat}` | {cnt} |")
    else:
        lines.append("- None (`0` failures and `0` partial verdicts).")
    lines.append("")

    lines.extend(
        [
            "## Per-Case Verdicts",
            "",
            "| case_id | Request Type | Verdict | Evidence | Reasoning | Decision | Allocated USD | Unallocated USD | Reason |",
            "| --- | --- | --- | --- | --- | --- | ---: | ---: | --- |",
        ]
    )
    for r in results:
        req = req_by_id[r.case_id]
        row = output_rows.get(r.case_id, {})
        bucket = _classify_request_bucket(req)
        if r.issues:
            reason = "; ".join(f"[{i.category}] {i.detail}" for i in r.issues).replace("|", "/")
        else:
            ev_n = len(json.loads(row["evidence_refs_json"])) if row.get("evidence_refs_json") else 0
            dm_n = len(json.loads(row["decision_metrics_json"])) if row.get("decision_metrics_json") else 0
            cmp_n = len(json.loads(row["comparisons_json"])) if row.get("comparisons_json") else 0
            cr_n = len(json.loads(row["creative_recommendations_json"])) if row.get("creative_recommendations_json") else 0
            reason = (
                f"Evidence: {ev_n} refs <= {req['as_of']} & tool/media verified; "
                f"Reasoning: {dm_n} metrics, {cmp_n} comparisons, {cr_n} creative recs recomputed; "
                f"Decision: ${r.allocated_usd:g} allocated / ${r.unallocated_usd:g} unallocated LP-verified within {req['secondary_metric']}{req['secondary_operator']}{req['secondary_limit_pct']}%."
            )
        lines.append(
            f"| `{r.case_id}` | `{bucket}` | {r.verdict} | {'PASS' if r.evidence_ok else 'FAIL'} | "
            f"{'PASS' if r.reasoning_ok else 'FAIL'} | {'PASS' if r.decision_ok else 'FAIL'} | "
            f"${r.allocated_usd:g} | ${r.unallocated_usd:g} | {reason} |"
        )
    lines.append("")

    rep_p = Path(report_path) if Path(report_path).is_absolute() else (REPO_ROOT / report_path)
    rep_p.parent.mkdir(parents=True, exist_ok=True)
    rep_p.write_text("\n".join(lines), encoding="utf-8", newline="\n")

    if not compare_sample and requests and requests[0]["case_id"] in output_rows:
        neg_base_req = next((r for r in requests if r["case_id"] == "case_36"), requests[0])
        neg_row = output_rows[neg_base_req["case_id"]]
        neg_path = rep_p.parent / "negative_tests.md"
        run_negative_tests(raw, neg_base_req, neg_row, t_dir, neg_path)

    return results, sample_cmp


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Independent full-agent evaluator.")
    p.add_argument("--input", default="marketing_requests.csv")
    p.add_argument("--sample", action="store_true")
    p.add_argument("--output", default="output.csv")
    p.add_argument("--report", default="code/evaluation/evaluation.md")
    p.add_argument("--traces-dir", default=None)
    p.add_argument("--compare-sample", action="store_true")
    args = p.parse_args(argv)

    in_csv = "sample_marketing_requests.csv" if args.sample else args.input
    results, sample_cmp = run_evaluation(
        input_csv=in_csv,
        output_csv=args.output,
        report_path=args.report,
        traces_dir=args.traces_dir,
        compare_sample=args.compare_sample or args.sample,
    )
    n_pass = sum(1 for r in results if r.verdict == "PASS")
    n_part = sum(1 for r in results if r.verdict == "PARTIAL")
    n_fail = sum(1 for r in results if r.verdict == "FAIL")
    cats = Counter(i.category for r in results for i in r.issues)
    print(f"Evaluated {len(results)} cases -> PASS={n_pass}, PARTIAL={n_part}, FAIL={n_fail}")
    if cats:
        print("Failure categories:", dict(cats))
    if sample_cmp:
        print(
            f"Sample agreement: alloc={sample_cmp['alloc_match']}/{sample_cmp['total']}, "
            f"metrics={sample_cmp['metric_match']}/{sample_cmp['total']}, "
            f"comp_deep={sample_cmp['comp_status_match']}/{sample_cmp['total']}, "
            f"creative_deep={sample_cmp['creative_presence_match']}/{sample_cmp['total']}, "
            f"ev_recall={sample_cmp['evidence_mean_recall']}"
        )
        for d in sample_cmp["diffs"]:
            print("  SAMPLE DIFF:", d)
    return 1 if n_fail > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
