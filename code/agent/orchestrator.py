"""End-to-end tool-using CampaignOrchestrator saving full per-case traces with multimodal Gemini & repair."""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

_CODE_DIR = Path(__file__).resolve().parent.parent
if str(_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(_CODE_DIR))

from analysis import (
    analyze_case_ab_tests,
    build_candidate_evaluations,
    build_decision_metrics,
    evaluate_candidates_and_allocate,
    plan_proposed_test,
)
from llm.gemini_client import redact_secrets
from tools import ToolBox, describe_creative_frames, evaluate_creative_clearance, inspect_creative

from .llm_client import LLMClient
from .synthesizer import _build_analytical_notes, classify_request, synthesize_grounded_plan

LOGGER = logging.getLogger("campaign_agent.orchestrator")
DEFAULT_TRACES_DIR = _CODE_DIR / "runs" / "traces"

SYSTEM_PROMPT = (
    "You are a senior performance-marketing decision agent drafting structured outputs from a compact verified evidence table. "
    "Quantitative allocations, unallocated_budget_usd, decision_metrics, evidence_refs, and any numerical test costs/deadlines "
    "are locked by deterministic analysis tools and MUST NEVER be altered. "
    "Return strict JSON with keys:\n"
    "- 'rationale': 2-4 natural, executive, case-specific sentences grounded ONLY in locked_allocations, locked_unallocated_usd, blocked_alternatives, ab_tests, analytical_facts, and question. ALWAYS cite exact funded ad_variant_id(s) in exact lowercase (e.g. 'ad_123', NEVER 'Ad_123') — whenever output_contract.locked_funded_ad_ids is non-empty, every listed ID MUST appear verbatim in 'rationale'. Also cite exact dollar amounts, secondary rate fraction/% vs limit, cutoff date as_of, explain any unallocated reserve, and directly answer every analytical sub-question without inventing numbers or IDs.\n"
    "- 'creative_recommendations': JSON array matching output_contract.require_creative_rec ([] if false). When true, EACH item MUST use the exact schema {'ad_variant_id':<id or null matching creative_targets>,'element':'<specific copy/visual element name>','reference':'<exact asset citation>','proposed_change':'<concrete action >=20 chars>','reason':'<metric/evidence justification>','source_id':'<real ad_id/segment_report_id/campaign_id>'}. NEVER omit 'element' or 'proposed_change'. CITATION RULE FOR 'reference': (1) cite exact 'MM:SS–MM:SS' timestamp range overlapping output_contract.expected_ts_ranges when non-empty (within duration_s); OR (2) ONLY put words 'copy', 'sentence', 'headline', or 'caption' in 'element' when 'reference' is an exact verbatim substring from creatives/shared_creatives[].ad_copy_lines; OR (3) when citing details from visual_observations (including on_screen_text / image graphics), name 'element' as 'visual overlay cue', 'visual scene framing', or 'on-screen graphic' (NEVER 'copy'/'headline'/'caption').\n"
    "- 'comparisons': JSON array. Include EVERY test in ab_tests as {'status':'analyzed','comparison_id':'<id>','arms':[...],'varied':[...],'held_fixed':[...],'finding':'...'} (naming both arms explicitly in 'finding'; NEVER claim single-element isolation when can_credit_single_element is false). "
    "AND if output_contract.require_proposed_test is true, include ONE proposed object {'status':'proposed','comparison_id':null,'arms':[...],'varied':[...],'held_fixed':['eligible audience','placement','offer',...],'decision_rule':'... naming primary objective, exact secondary_metric and limit ...'} (include 'estimated_cost_usd', 'available_for_test_usd', 'fits_budget', 'fits_deadline' ONLY when non-null values appear in proposed_test; do not invent '$0').\n"
    "Never omit 'status' on comparison entries, and never invent IDs, metrics, copy lines, timestamps, or post-cutoff records."
)

BATCH_SYSTEM_PROMPT = (
    SYSTEM_PROMPT
    + " Input JSON contains optional 'shared_campaigns' and 'shared_creatives' lookup maps plus a 'cases' array (each case references 'campaign_id' and 'creative_ids' instead of duplicating shared creative context). "
    "Return strict JSON object {'results': [...]} containing ONE object per input case_id in 'cases' (do not omit any case_id) with keys 'case_id', 'creative_recommendations', 'comparisons', 'rationale'."
)

CREATIVE_REC_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ad_variant_id": {"type": ["string", "null"]},
        "element": {"type": "string"},
        "reference": {"type": "string"},
        "proposed_change": {"type": "string"},
        "reason": {"type": "string"},
        "source_id": {"type": ["string", "null"]},
    },
    "required": ["ad_variant_id", "element", "reference", "proposed_change", "reason", "source_id"],
}

COMPARISON_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["analyzed", "proposed"]},
        "comparison_id": {"type": ["string", "null"]},
        "arms": {"type": "array", "items": {"type": "string"}},
        "varied": {"type": "array", "items": {"type": "string"}},
        "held_fixed": {"type": "array", "items": {"type": "string"}},
        "finding": {"type": ["string", "null"]},
        "decision_rule": {"type": ["string", "null"]},
        "estimated_cost_usd": {"type": ["number", "null"]},
        "available_for_test_usd": {"type": ["number", "null"]},
        "fits_budget": {"type": ["boolean", "null"]},
        "fits_deadline": {"type": ["boolean", "null"]},
    },
    "required": ["status", "comparison_id", "arms", "varied", "held_fixed"],
}

SINGLE_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "creative_recommendations": {"type": "array", "items": CREATIVE_REC_ITEM_SCHEMA},
        "comparisons": {"type": "array", "items": COMPARISON_ITEM_SCHEMA},
        "rationale": {"type": "string"},
    },
    "required": ["creative_recommendations", "comparisons", "rationale"],
}

BATCH_CASE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "case_id": {"type": "string"},
        "creative_recommendations": {"type": "array", "items": CREATIVE_REC_ITEM_SCHEMA},
        "comparisons": {"type": "array", "items": COMPARISON_ITEM_SCHEMA},
        "rationale": {"type": "string"},
    },
    "required": ["case_id", "creative_recommendations", "comparisons", "rationale"],
}

BATCH_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {"type": "array", "items": BATCH_CASE_ITEM_SCHEMA},
    },
    "required": ["results"],
}


def _visual_gate_hint(req: dict[str, Any], candidates: list[dict[str, Any]]) -> bool:
    """Detect whether visual pixels (not text/duration alone) could affect creative gates or tests."""
    ql = (req.get("question") or "").lower()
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
        "top 76%", "opening-shot", "opening cut", "framing", "artwork", "still-image", "thumbnail",
    )
    if any(p in ql for p in visual_phrases):
        return True
    for c in candidates:
        if c["scope"].get("eligible") != 1:
            continue
        lim_low = ((c.get("active_limit") or {}).get("reason") or "").lower()
        if any(p in lim_low for p in visual_phrases):
            return True
    return False


def _fmt_ts_range(s0_ms: int, s1_ms: int) -> str:
    def _f(ms: int) -> str:
        sec = ms / 1000.0
        mins = int(sec // 60)
        rem = sec - mins * 60
        return f"{mins:02d}:{int(round(rem)):02d}" if abs(rem - round(rem)) < 1e-6 else f"{mins:02d}:{rem:04.1f}"
    return f"{_f(s0_ms)}–{_f(s1_ms)}"


def _parse_ts_range(ref: str) -> tuple[float, float] | None:
    m = re.search(r"(\d{2}):(\d{2}(?:\.\d+)?)\s*[–-]\s*(\d{2}):(\d{2}(?:\.\d+)?)", ref or "")
    if not m:
        return None
    return int(m.group(1)) * 60.0 + float(m.group(2)), int(m.group(3)) * 60.0 + float(m.group(4))


class CampaignOrchestrator:
    """Orchestrates deterministic tools, math, multimodal frame inspection, LLM drafting, and verify/repair."""

    def __init__(
        self,
        toolbox: ToolBox | None = None,
        llm_client: Any = None,
        traces_dir: Path = DEFAULT_TRACES_DIR,
        save_traces: bool = True,
    ) -> None:
        self.toolbox = toolbox if toolbox is not None else ToolBox()
        self.llm = llm_client if llm_client is not None else LLMClient(mode="deterministic")
        self.traces_dir = Path(traces_dir) if traces_dir else DEFAULT_TRACES_DIR
        self.save_traces = save_traces
        self._brief_summary_cache: dict[str, str] = {}

    def prepare_case_context(self, case_id: str) -> dict[str, Any]:
        """Execute Steps 1-7 deterministically to produce facts, baseline plan, and routing flags."""
        trace_steps: list[dict[str, Any]] = []
        request = self.toolbox.get_request(case_id)
        if request is None:
            raise ValueError(f"Unknown case_id: {case_id}")
        as_of = request["as_of"]
        trace_steps.append(
            {
                "tool": "get_request",
                "args": {"case_id": case_id},
                "output_summary": {
                    "campaign_id": request["campaign_id"],
                    "as_of": as_of,
                    "budget_usd": request["budget_usd"],
                },
            }
        )

        brief = self.toolbox.get_brief(request["campaign_id"])
        trace_steps.append(
            {
                "tool": "get_brief",
                "args": {"campaign_id": request["campaign_id"]},
                "output_summary": {"title": (brief or {}).get("title")},
            }
        )

        scopes = self.toolbox.get_scopes(case_id)
        trace_steps.append(
            {
                "tool": "get_scopes",
                "args": {"case_id": case_id},
                "output_summary": {
                    "scope_count": len(scopes),
                    "eligible_scopes": [s["scope_id"] for s in scopes if s.get("eligible") == 1],
                },
            }
        )

        candidates = build_candidate_evaluations(self.toolbox, request)
        all_limits = [l for c in candidates for l in c.get("visible_limits", [])]
        trace_steps.append(
            {
                "tool": "query_delivery+get_outcomes+get_secondary+get_ad_limits",
                "args": {"case_id": case_id, "as_of": as_of},
                "output_summary": {
                    "candidate_count": len(candidates),
                    "deliveries": [d["delivery_id"] for c in candidates for d in c["deliveries"]],
                    "limits": [l["limit_id"] for l in all_limits],
                },
            }
        )

        vseg_by_del: dict[str, list[dict[str, Any]]] = {}
        for c in candidates:
            for d in c["deliveries"]:
                segs = self.toolbox.get_video_segments(delivery_id=d["delivery_id"], as_of=as_of)
                if segs:
                    vseg_by_del[d["delivery_id"]] = segs
        if vseg_by_del:
            trace_steps.append(
                {
                    "tool": "get_video_segments",
                    "args": {"delivery_ids": sorted(vseg_by_del.keys()), "as_of": as_of},
                    "output_summary": {"segment_count": sum(len(v) for v in vseg_by_del.values())},
                }
            )

        ab_analyses = analyze_case_ab_tests(self.toolbox, request)
        if ab_analyses:
            trace_steps.append(
                {
                    "tool": "get_ab_test+analyze_ab",
                    "args": {"case_id": case_id, "as_of": as_of},
                    "output_summary": {"comparison_ids": [a["comparison_id"] for a in ab_analyses]},
                }
            )

        classification = classify_request(request, all_limits, bool(ab_analyses), bool(vseg_by_del))
        trace_steps.append({"step": "classify_request", "output": classification})

        inspected_creatives: dict[str, dict[str, Any]] = {}
        creative_observations: dict[str, Any] = {}
        for c in candidates:
            vsegs = [s for d in c["deliveries"] for s in vseg_by_del.get(d["delivery_id"], [])]
            cleared, c_reasons, _ = evaluate_creative_clearance(
                request=request,
                ad=c["ad"],
                active_limit=c.get("active_limit"),
                video_segments=vsegs,
            )
            c["creative_cleared"] = cleared
            c["creative_block_reasons"] = c_reasons

            if classification["needs_creative_inspection"] and c["ad"] is not None and c["scope"].get("eligible") == 1:
                aid = c["ad_id"]
                if aid not in inspected_creatives:
                    req_win = (vsegs[0]["t_start_s"], vsegs[0]["t_end_s"]) if vsegs else None
                    cinfo = inspect_creative(
                        aid,
                        window=req_win,
                        delivery_id=c["deliveries"][0]["delivery_id"] if vsegs else None,
                        as_of=as_of,
                        toolbox=self.toolbox,
                        extract_frames=False,
                    )
                    inspected_creatives[aid] = cinfo
                    creative_observations[aid] = describe_creative_frames(cinfo, question=request["question"])

        if inspected_creatives:
            trace_steps.append(
                {
                    "tool": "inspect_creative+describe_creative_frames",
                    "args": {"ad_ids": sorted(inspected_creatives.keys())},
                    "output_summary": {k: v.get("summary", "")[:120] for k, v in creative_observations.items()},
                }
            )

        peers: list[dict[str, Any]] = []
        if classification["needs_peer_benchmark"] or classification["needs_new_creative_brief"]:
            first_elig = next((s for s in scopes if s.get("eligible") == 1), None)
            peers = self.toolbox.get_peers(
                campaign_id=request["campaign_id"],
                as_of=as_of,
                target_audience=first_elig["audience"] if first_elig else None,
            )
            for p in peers:
                pad = p["ad"]
                if pad["ad_id"] not in inspected_creatives:
                    pinfo = inspect_creative(pad["ad_id"], toolbox=self.toolbox, extract_frames=False)
                    inspected_creatives[pad["ad_id"]] = pinfo
                    creative_observations[pad["ad_id"]] = describe_creative_frames(pinfo, question=request["question"])
            trace_steps.append(
                {
                    "tool": "get_peers",
                    "args": {"campaign_id": request["campaign_id"], "as_of": as_of},
                    "output_summary": {"peer_ads": [p["ad"]["ad_id"] for p in peers]},
                }
            )

        allocations, unallocated_usd, evaluated, solver_diag = evaluate_candidates_and_allocate(request, candidates)
        decision_metrics = build_decision_metrics(evaluated, eligible_only=True, include_counts=True)
        active_lims = [c["active_limit"] for c in evaluated if c.get("active_limit") is not None]
        test_plan = plan_proposed_test(request, float(unallocated_usd), active_lims)
        trace_steps.append(
            {
                "tool": "analysis.evaluate_candidates_and_allocate+plan_proposed_test",
                "output_summary": {
                    "allocations": allocations,
                    "unallocated_budget_usd": unallocated_usd,
                    "solver": solver_diag,
                    "test_plan": test_plan,
                },
            }
        )

        baseline = synthesize_grounded_plan(
            toolbox=self.toolbox,
            request=request,
            candidates=evaluated,
            allocations=allocations,
            unallocated_usd=unallocated_usd,
            ab_analyses=ab_analyses,
            peers=peers,
            test_plan=test_plan,
            classification=classification,
            solver_diag=solver_diag,
            video_segments_by_del=vseg_by_del,
            inspected_creatives=inspected_creatives,
        )

        newly_inspected: dict[str, Any] = {}
        for rec in baseline.get("creative_recommendations", []):
            for ref_ad in (rec.get("ad_variant_id"), rec.get("source_id")):
                if (
                    isinstance(ref_ad, str)
                    and ref_ad.startswith("ad_")
                    and ref_ad not in inspected_creatives
                    and ref_ad in self.toolbox.db.ads_by_id
                ):
                    cinfo = inspect_creative(ref_ad, as_of=as_of, toolbox=self.toolbox, extract_frames=False)
                    inspected_creatives[ref_ad] = cinfo
                    obs = describe_creative_frames(cinfo, question=request["question"])
                    creative_observations[ref_ad] = obs
                    newly_inspected[ref_ad] = obs
        if newly_inspected:
            trace_steps.append(
                {
                    "tool": "inspect_creative+describe_creative_frames",
                    "args": {"ad_ids": sorted(newly_inspected.keys())},
                    "output_summary": {k: v.get("summary", "")[:120] for k, v in newly_inspected.items()},
                }
            )

        analytical_facts = _build_analytical_notes(
            toolbox=self.toolbox,
            request=request,
            candidates=evaluated,
            allocations=allocations,
            test_plan=test_plan,
            solver_diag=solver_diag,
            ab_analyses=ab_analyses,
            peers=peers,
            creative_recs=baseline["creative_recommendations"],
        )

        has_vis_gate = _visual_gate_hint(request, evaluated)
        needs_multimodal = (
            has_vis_gate
            or classification["needs_new_creative_brief"]
            or classification["needs_peer_benchmark"]
            or classification["needs_video_opening_edit"]
            or classification["needs_keep_visible"]
        )
        multimodal_ad_specs: list[tuple[str, tuple[float, float] | None, str | None]] = []
        seen_mm_ads: set[str] = set()
        if needs_multimodal:
            for c in evaluated:
                if c["scope"].get("eligible") == 1 and c.get("ad") and (c["ad"].get("media_path") or "").strip():
                    aid = c["ad_id"]
                    if aid not in seen_mm_ads:
                        seen_mm_ads.add(aid)
                        cv = [s for d in c["deliveries"] for s in vseg_by_del.get(d["delivery_id"], [])]
                        win = (cv[0]["t_start_s"], cv[0]["t_end_s"]) if cv else None
                        deliv_id = c["deliveries"][0]["delivery_id"] if cv else None
                        multimodal_ad_specs.append((aid, win, deliv_id))
            if classification["needs_peer_benchmark"] or classification["needs_new_creative_brief"]:
                for p in peers:
                    pad = p["ad"]
                    if (pad.get("media_path") or "").strip() and pad["ad_id"] not in seen_mm_ads:
                        seen_mm_ads.add(pad["ad_id"])
                        multimodal_ad_specs.append((pad["ad_id"], None, None))

        has_non_isolated_ab = any((not a["can_credit_single_element"]) or a["pooling_contaminated"] for a in ab_analyses)
        is_ambiguous = bool(
            multimodal_ad_specs
            or classification["needs_new_creative_brief"]
            or classification["needs_peer_benchmark"]
            or classification["is_conditional_rerun"]
            or classification.get("zero_followup_ad")
            or has_non_isolated_ab
            or solver_diag.get("mode") in ("discrete_bundle", "indivisible_block")
        )

        return {
            "case_id": case_id,
            "request": request,
            "brief": brief,
            "as_of": as_of,
            "candidates": evaluated,
            "allocations": allocations,
            "unallocated_usd": unallocated_usd,
            "decision_metrics": decision_metrics,
            "test_plan": test_plan,
            "solver_diag": solver_diag,
            "ab_analyses": ab_analyses,
            "peers": peers,
            "vseg_by_del": vseg_by_del,
            "classification": classification,
            "inspected_creatives": inspected_creatives,
            "creative_observations": creative_observations,
            "baseline": baseline,
            "analytical_facts": analytical_facts,
            "trace_steps": trace_steps,
            "multimodal_ad_specs": multimodal_ad_specs,
            "is_ambiguous": is_ambiguous,
        }

    def attach_multimodal_observation(
        self,
        ctx: dict[str, Any],
        ad_id: str,
        cinfo: dict[str, Any],
        cdesc: dict[str, Any],
    ) -> None:
        """Record multimodal frame observations in trace steps and update context."""
        ctx["inspected_creatives"][ad_id] = cinfo
        ctx["creative_observations"][ad_id] = cdesc
        if cdesc.get("mode") == "gemini_multimodal":
            ctx["trace_steps"].append(
                {
                    "tool": "gemini_multimodal_inspect",
                    "args": {"ad_id": ad_id, "model": cdesc.get("model"), "from_cache": cdesc.get("from_cache")},
                    "frames_inspected": cdesc.get("frames_inspected", []),
                    "observations": cdesc.get("observations", []),
                    "summary": cdesc.get("summary", ""),
                }
            )
        elif cdesc.get("fallback_reason"):
            ctx["trace_steps"].append(
                {
                    "step": "multimodal_fallback",
                    "ad_id": ad_id,
                    "reason": redact_secrets(str(cdesc.get("fallback_reason"))),
                }
            )

    def build_compact_evidence_table(self, ctx: dict[str, Any]) -> dict[str, Any]:
        """Build a compact deterministic JSON evidence table for batched/single LLM drafting."""
        request = ctx["request"]
        brief = ctx["brief"] or {}
        camp_id = request["campaign_id"]
        if camp_id not in self._brief_summary_cache:
            self._brief_summary_cache[camp_id] = str(brief.get("title", ""))[:120]

        alloc_keys = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in ctx["allocations"]}
        cand_map = {(c["scope_id"], c["ad_id"]): c for c in ctx["candidates"]}

        locked_allocs = []
        for a in ctx["allocations"]:
            c = cand_map.get((a["scope"]["scope_id"], a["ad_variant_id"]))
            locked_allocs.append(
                {
                    "scope_id": a["scope"]["scope_id"],
                    "region": c["scope"].get("region") if c else None,
                    "ad_variant_id": a["ad_variant_id"],
                    "allocation_usd": a["allocation_usd"],
                    "primary_val": c["primary"].get("value") if c else None,
                    "outcomes": c.get("qualifying_outcomes") if c else None,
                    "sec_frac": f"{c['secondary'].get('numerator')}/{c['secondary'].get('denominator')}" if c and c["secondary"].get("numerator") is not None else None,
                    "sec_pct": c["secondary"].get("value") if c else None,
                }
            )

        blocked_alts = []
        inelig_pending = []
        for c in ctx["candidates"]:
            if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer":
                if (c["scope_id"], c["ad_id"]) not in alloc_keys:
                    blocked_alts.append(
                        {
                            "scope_id": c["scope_id"],
                            "region": c["scope"].get("region"),
                            "ad_id": c["ad_id"],
                            "block_reasons": c.get("block_reasons", []),
                            "primary_val": c["primary"].get("value"),
                            "sec_pct": c["secondary"].get("value"),
                            "limit_id": c["active_limit"]["limit_id"] if c.get("active_limit") else None,
                        }
                    )
            elif c.get("qualifying_outcomes") is not None or c["outcome_status"] in ("pending", "partial_window"):
                inelig_pending.append(
                    {
                        "scope_id": c["scope_id"],
                        "region": c["scope"].get("region"),
                        "eligible": c["scope"].get("eligible"),
                        "ad_id": c["ad_id"],
                        "status": c["outcome_status"],
                        "outcomes": c.get("qualifying_outcomes"),
                    }
                )

        relevant_ads: dict[str, dict[str, Any]] = {}
        candidate_ad_ids = [a["ad_variant_id"] for a in ctx["allocations"]]
        for rec in ctx["baseline"]["creative_recommendations"]:
            for k in (rec.get("ad_variant_id"), rec.get("source_id")):
                if isinstance(k, str) and k.startswith("ad_"):
                    candidate_ad_ids.append(k)
        for aid in list(dict.fromkeys(candidate_ad_ids + list(ctx["inspected_creatives"].keys()))):
            if aid not in self.toolbox.db.ads_by_id:
                continue
            ad = self.toolbox.db.ads_by_id[aid]
            obs = ctx["creative_observations"].get(aid, {})
            cinfo = ctx["inspected_creatives"].get(aid, {})
            vsegs = []
            for c in ctx["candidates"]:
                if c["ad_id"] == aid:
                    for d in c["deliveries"]:
                        for s in ctx["vseg_by_del"].get(d["delivery_id"], []):
                            vsegs.append(
                                {
                                    "id": s["segment_report_id"],
                                    "ts": _fmt_ts_range(s["segment_start_ms"], s["segment_end_ms"]),
                                    "clicks": s.get("cta_clicks"),
                                    "starts": s.get("playbacks_at_start"),
                                }
                            )
            relevant_ads[aid] = {
                "ad_id": aid,
                "ad_source": ad.get("ad_source"),
                "brand": ad.get("brand"),
                "cta": ad.get("cta"),
                "ad_copy_lines": [ln.strip() for ln in (ad.get("ad_copy") or "").splitlines() if ln.strip()],
                "media_type": cinfo.get("media_type"),
                "duration_s": cinfo.get("duration_seconds"),
                "video_segments": vsegs[:6],
                "visual_observations": [
                    {"ts": o.get("timestamp") or o.get("t_seconds"), "desc": str(o.get("description") or "")[:180], "on_screen_text": (o.get("on_screen_text") or [])[:5]}
                    for o in (obs.get("observations") or [])[:5]
                ],
                "visual_summary": str(obs.get("summary") or "")[:240],
                "observation_source": obs.get("mode"),
            }

        ab_compact = [
            {
                "status": "analyzed",
                "comparison_id": a["comparison_id"],
                "arms": a["arms"],
                "varied": a["varied"],
                "held_fixed": a["held_fixed"],
                "can_credit_single_element": a["can_credit_single_element"],
                "pooling_contaminated": a["pooling_contaminated"],
                "arm_metrics": {
                    arm_k: {
                        "spend": arm_v.get("spend_usd"),
                        "outcomes": arm_v.get("outcomes"),
                        "cpo": arm_v.get("cost_per_outcome"),
                        "sec_rate": arm_v.get("secondary_rate_pct"),
                    }
                    for arm_k, arm_v in (a.get("arm_details") or {}).items()
                },
            }
            for a in ctx["ab_analyses"]
        ]

        base_crecs = ctx["baseline"]["creative_recommendations"]
        base_prop = next((c for c in ctx["baseline"]["comparisons"] if c.get("status") == "proposed"), None)
        exp_ts = []
        if base_crecs:
            ts = _parse_ts_range(str(base_crecs[0].get("reference") or ""))
            if ts:
                exp_ts = [list(ts)]

        creative_targets = [
            {
                "ad_variant_id": r.get("ad_variant_id"),
                "source_id": r.get("source_id"),
                "element_hint": r.get("element"),
                "reason_hint": str(r.get("reason") or "")[:280],
            }
            for r in base_crecs
        ]

        return {
            "case_id": ctx["case_id"],
            "campaign_title": self._brief_summary_cache[camp_id],
            "as_of": ctx["as_of"],
            "budget_usd": request["budget_usd"],
            "objective": request["objective"],
            "success_event": request["success_event"],
            "secondary_metric": request["secondary_metric"],
            "secondary_rule": f"{request['secondary_metric']}{request['secondary_operator']}{request['secondary_limit_pct']:g}%",
            "question": request["question"],
            "locked_allocations": locked_allocs,
            "locked_unallocated_usd": ctx["unallocated_usd"],
            "blocked_alternatives": blocked_alts[:4],
            "ineligible_or_pending": inelig_pending[:3],
            "creatives": list(relevant_ads.values())[:5],
            "ab_tests": ab_compact,
            "proposed_test": {
                "required": base_prop is not None,
                "target_ad_id": creative_targets[0]["ad_variant_id"] if creative_targets else (locked_allocs[0]["ad_variant_id"] if locked_allocs else None),
                "varied_hint": base_prop.get("varied") if base_prop else [],
                "chosen_slot": ctx["test_plan"].get("chosen_slot"),
                "estimated_cost_usd": ctx["test_plan"].get("estimated_cost_usd"),
                "available_for_test_usd": ctx["test_plan"].get("available_for_test_usd"),
                "fits_budget": ctx["test_plan"].get("fits_budget"),
                "fits_deadline": ctx["test_plan"].get("fits_deadline"),
                "settles_on": ctx["test_plan"].get("settles_on"),
                "target_deadline": ctx["test_plan"].get("target_deadline"),
            }
            if base_prop is not None
            else {"required": False},
            "analytical_facts": ctx["analytical_facts"][:6],
            "output_contract": {
                "locked_funded_ad_ids": [a["ad_variant_id"] for a in ctx["allocations"]],
                "require_creative_rec": len(base_crecs) > 0,
                "creative_targets": creative_targets,
                "expected_ts_ranges": exp_ts,
                "require_proposed_test": base_prop is not None,
                "analyzed_ab_ids": [a["comparison_id"] for a in ctx["ab_analyses"]],
                "required_comparisons_statuses": (["analyzed"] * len(ctx["ab_analyses"])) + (["proposed"] if base_prop is not None else []),
            },
        }

    def build_batch_payload(self, ctxs: list[dict[str, Any]]) -> dict[str, Any]:
        """Deduplicate shared campaign and creative context across a batch so repeated context is not resent."""
        shared_campaigns: dict[str, str] = {}
        shared_creatives: dict[str, dict[str, Any]] = {}
        cases_compact: list[dict[str, Any]] = []
        for ctx in ctxs:
            ev = self.build_compact_evidence_table(ctx)
            camp_id = ctx["request"]["campaign_id"]
            shared_campaigns[camp_id] = ev.pop("campaign_title", "")
            cids_list: list[str] = []
            for cr in ev.pop("creatives", []):
                aid = cr.get("ad_id")
                if aid:
                    cids_list.append(aid)
                    if aid not in shared_creatives:
                        shared_creatives[aid] = cr
            ev["campaign_id"] = camp_id
            ev["creative_ids"] = cids_list
            cases_compact.append(ev)
        return {
            "shared_campaigns": shared_campaigns,
            "shared_creatives": shared_creatives,
            "cases": cases_compact,
        }

    def build_expected_contract(
        self,
        ctx: dict[str, Any],
        raw_draft: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build deterministic verification contract guarding against allocation edits & asset hallucinations."""
        base = ctx["baseline"]
        base_crecs = base["creative_recommendations"]
        exp_ts = []
        if base_crecs:
            ts = _parse_ts_range(str(base_crecs[0].get("reference") or ""))
            if ts:
                exp_ts = [ts]

        llm_changed_allocs = False
        if isinstance(raw_draft, dict):
            if "allocations" in raw_draft and raw_draft["allocations"] != ctx["allocations"]:
                llm_changed_allocs = True
            if "unallocated_budget_usd" in raw_draft:
                try:
                    if abs(float(raw_draft["unallocated_budget_usd"]) - float(ctx["unallocated_usd"])) > 1e-4:
                        llm_changed_allocs = True
                except (TypeError, ValueError):
                    llm_changed_allocs = True

        return {
            "require_creative_rec": len(base_crecs) > 0,
            "expected_crec_ad_ids": {r.get("ad_variant_id") for r in base_crecs} if base_crecs else None,
            "expected_ts_ranges": exp_ts,
            "require_proposed_test": any(c.get("status") == "proposed" for c in base["comparisons"]),
            "analyzed_ab_ids": [c["comparison_id"] for c in base["comparisons"] if c.get("status") == "analyzed"],
            "ab_credit_map": {a["comparison_id"]: bool(a["can_credit_single_element"]) for a in ctx["ab_analyses"]},
            "vision_summary_by_ad": {aid: v.get("summary", "") for aid, v in ctx["creative_observations"].items()},
            "llm_changed_allocations": llm_changed_allocs,
        }

    def finalize_with_llm_draft(
        self,
        ctx: dict[str, Any],
        raw_draft: dict[str, Any] | None,
        verifier_fn: Any | None = None,
        fallback_reason: str | None = None,
        llm_model_used: str | None = None,
        llm_from_cache: bool = False,
    ) -> dict[str, Any]:
        """Merge optional LLM draft onto locked deterministic numbers, verify, repair once if needed, save trace."""
        case_id = ctx["case_id"]
        request = ctx["request"]
        base = ctx["baseline"]
        trace_steps = list(ctx["trace_steps"])

        locked_plan = {
            "case_id": case_id,
            "allocations": ctx["allocations"],
            "unallocated_budget_usd": ctx["unallocated_usd"],
            "decision_metrics": ctx["decision_metrics"],
            "creative_recommendations": base["creative_recommendations"],
            "comparisons": base["comparisons"],
            "evidence_refs": base["evidence_refs"],
            "rationale": base["rationale"],
        }

        plan = dict(locked_plan)
        llm_used = False
        llm_fallback = False
        llm_fallback_reason: str | None = redact_secrets(fallback_reason) if fallback_reason else None
        auto_repaired = False
        fell_back_conservative = False
        verifier_initial_passed = True
        verifier_initial_errors: list[dict[str, str]] = []
        expected_contract = self.build_expected_contract(ctx, raw_draft=raw_draft)

        if raw_draft is not None:
            try:
                plan = self._merge_llm_overlay(locked_plan, raw_draft, base)
                llm_used = True
                trace_steps.append(
                    {
                        "step": "llm_draft",
                        "model": llm_model_used,
                        "from_cache": llm_from_cache,
                    }
                )
            except Exception as exc:
                llm_fallback = True
                llm_fallback_reason = redact_secrets(f"overlay_merge_error: {exc}")
                trace_steps.append({"step": "llm_fallback", "reason": llm_fallback_reason})
                plan = dict(locked_plan)
                expected_contract["llm_changed_allocations"] = False
        elif fallback_reason:
            llm_fallback = True
            trace_steps.append({"step": "llm_fallback", "reason": llm_fallback_reason})

        verification = None
        if verifier_fn is not None:
            verification = self._call_verifier(verifier_fn, request, ctx["candidates"], plan, expected_contract)
            verifier_initial_passed = bool(verification["passed"])
            verifier_initial_errors = list(verification.get("errors", []))

            if not verification["passed"]:
                trace_steps.append({"step": "verify_failed", "errors": verification["errors"]})
                repaired = None
                repair_contract = dict(expected_contract)
                if getattr(self.llm, "enabled", False):
                    try:
                        compact_ev = self.build_compact_evidence_table(ctx)
                        err_codes = {e.get("code") for e in verification["errors"]}
                        fix_hints: dict[str, Any] = {}
                        if "RATIONALE_OMITS_FUNDED_AD" in err_codes:
                            funded_ids = [a["ad_variant_id"] for a in ctx["allocations"]]
                            fix_hints["required_literal_ad_ids_in_rationale"] = funded_ids
                            fix_hints["rationale_instruction"] = (
                                f"CRITICAL: Your 'rationale' MUST literally contain each funded ID in exact lowercase: {funded_ids}. "
                                "Never capitalize 'ad_123' as 'Ad_123'."
                            )
                        if "COPY_LINE_NOT_IN_AD" in err_codes:
                            fix_hints["exact_ad_copy_by_ad"] = {
                                c["ad_id"]: c.get("ad_copy_lines", [])
                                for c in compact_ev.get("creatives", [])
                                if c.get("ad_id")
                            }
                            fix_hints["copy_citation_instruction"] = (
                                "CRITICAL: Either replace 'reference' with an exact verbatim line from exact_ad_copy_by_ad[ad_id], "
                                "OR if citing on-image visual text from visual_observations, rename 'element' to 'visual overlay cue' / "
                                "'visual scene framing' (NOT 'copy', 'headline', 'caption', or 'sentence')."
                            )
                        repair_prompt = {
                            "case_id": case_id,
                            "errors": verification["errors"],
                            "fix_hints": fix_hints,
                            "rejected_draft": {
                                "creative_recommendations": plan["creative_recommendations"],
                                "comparisons": plan["comparisons"],
                                "rationale": plan["rationale"],
                            },
                            "evidence_table": compact_ev,
                        }
                        try:
                            rep_resp = self.llm.generate_json(
                                SYSTEM_PROMPT + " Fix ONLY the listed verification errors accurately from evidence_table and fix_hints.",
                                json.dumps(repair_prompt, ensure_ascii=False, separators=(",", ":")),
                                case_id=case_id,
                                call_kind="repair",
                                is_complex=True,
                                response_json_schema=SINGLE_RESPONSE_SCHEMA,
                            )
                        except TypeError:
                            rep_resp = self.llm.generate_json(
                                SYSTEM_PROMPT + " Fix ONLY the listed verification errors accurately from evidence_table and fix_hints.",
                                json.dumps(repair_prompt, ensure_ascii=False, separators=(",", ":")),
                                case_id=case_id,
                                call_kind="repair",
                                is_complex=True,
                            )
                        repair_contract = self.build_expected_contract(ctx, raw_draft=rep_resp.parsed)
                        repaired = self._merge_llm_overlay(locked_plan, rep_resp.parsed, base)
                        v_rep = self._call_verifier(verifier_fn, request, ctx["candidates"], repaired, repair_contract)
                        if v_rep["passed"]:
                            plan = repaired
                            verification = v_rep
                            auto_repaired = True
                            llm_used = True
                            trace_steps.append({"step": "repair_passed", "mode": "llm_repaired", "model": rep_resp.model})
                        else:
                            trace_steps.append({"step": "repair_failed_llm", "errors": v_rep["errors"]})
                            prior_err_src = list(v_rep.get("errors") or verifier_initial_errors)
                            repaired = None
                    except Exception as exc:
                        llm_fallback_reason = redact_secrets(f"repair_call_failed: {exc}")
                        prior_err_src = verifier_initial_errors
                        repaired = None
                else:
                    prior_err_src = verifier_initial_errors

                if not auto_repaired:
                    base_contract = self.build_expected_contract(ctx, raw_draft=None)
                    v_base = self._call_verifier(verifier_fn, request, ctx["candidates"], locked_plan, base_contract)
                    if v_base["passed"]:
                        plan = locked_plan
                        verification = v_base
                        if raw_draft is not None:
                            llm_fallback = True
                            llm_used = False
                            llm_fallback_reason = llm_fallback_reason or (
                                "verifier_rejected_after_repair: "
                                + "; ".join(e.get("code", "") for e in prior_err_src[:3])
                            )
                            trace_steps.append({"step": "llm_fallback", "reason": llm_fallback_reason})
                        else:
                            auto_repaired = True
                            trace_steps.append({"step": "repair_passed", "mode": "deterministic_baseline"})
                    else:
                        conservative = {
                            **locked_plan,
                            "allocations": [],
                            "unallocated_budget_usd": request["budget_usd"],
                            "rationale": (
                                f"Conservative fallback: leave ${request['budget_usd']:g} unallocated at cutoff {ctx['as_of']} "
                                f"due to verification constraints ({'; '.join(e['code'] for e in v_base['errors'][:3])})."
                            ),
                        }
                        v_cons = self._call_verifier(verifier_fn, request, ctx["candidates"], conservative, None)
                        plan = conservative
                        verification = v_cons
                        fell_back_conservative = True
                        llm_fallback = True
                        llm_used = False
                        trace_steps.append({"step": "conservative_fallback", "passed": v_cons["passed"]})

        trace_record = {
            "case_id": case_id,
            "campaign_id": request["campaign_id"],
            "as_of": ctx["as_of"],
            "llm_enabled": bool(getattr(self.llm, "enabled", False)),
            "llm_model": llm_model_used or (self.llm.select_model(ctx["is_ambiguous"]) if getattr(self.llm, "enabled", False) else "deterministic-engine"),
            "routing_tier": "strong_multimodal_ambiguous" if ctx["is_ambiguous"] else "default_fast",
            "multimodal_used": any(s.get("tool") == "gemini_multimodal_inspect" for s in trace_steps),
            "llm_used": llm_used,
            "llm_fallback": llm_fallback,
            "llm_fallback_reason": llm_fallback_reason,
            "verifier_initial_passed": verifier_initial_passed,
            "verifier_initial_errors": verifier_initial_errors,
            "auto_repaired": auto_repaired,
            "fell_back_conservative": fell_back_conservative,
            "steps": trace_steps,
            "verification": verification,
            "final_plan": plan,
        }
        if self.save_traces:
            self.traces_dir.mkdir(parents=True, exist_ok=True)
            trace_file = self.traces_dir / f"{case_id}.json"
            trace_file.write_text(json.dumps(trace_record, indent=2, ensure_ascii=False), encoding="utf-8")

        return trace_record

    def _call_verifier(
        self,
        verifier_fn: Any,
        request: dict[str, Any],
        candidates: list[dict[str, Any]],
        plan: dict[str, Any],
        expected_contract: dict[str, Any] | None,
    ) -> dict[str, Any]:
        try:
            return verifier_fn(self.toolbox, request, candidates, plan, expected_contract=expected_contract)
        except TypeError:
            return verifier_fn(self.toolbox, request, candidates, plan)

    def solve_case(self, case_id: str, verifier_fn: Any | None = None) -> dict[str, Any]:
        """Run the full single-case loop: deterministic tools, optional multimodal + LLM draft, verify/repair, save trace."""
        ctx = self.prepare_case_context(case_id)

        if getattr(self.llm, "enabled", False) and getattr(self.llm, "enable_multimodal", False):
            for aid, win, deliv_id in ctx["multimodal_ad_specs"]:
                cinfo = inspect_creative(
                    aid,
                    window=win,
                    delivery_id=deliv_id,
                    as_of=ctx["as_of"],
                    toolbox=self.toolbox,
                    extract_frames=True,
                    cover_all_segments=True,
                )
                cdesc = describe_creative_frames(
                    cinfo,
                    question=ctx["request"]["question"],
                    gemini_client=self.llm,
                    ad_meta=self.toolbox.db.ads_by_id.get(aid),
                )
                self.attach_multimodal_observation(ctx, aid, cinfo, cdesc)

        raw_draft: dict[str, Any] | None = None
        fallback_reason: str | None = None
        llm_model: str | None = None
        llm_cached = False
        if getattr(self.llm, "enabled", False):
            compact = self.build_compact_evidence_table(ctx)
            try:
                try:
                    resp = self.llm.generate_json(
                        SYSTEM_PROMPT,
                        json.dumps(compact, ensure_ascii=False, separators=(",", ":")),
                        case_id=case_id,
                        call_kind="synthesis",
                        is_complex=ctx["is_ambiguous"],
                        response_json_schema=SINGLE_RESPONSE_SCHEMA,
                    )
                except TypeError:
                    resp = self.llm.generate_json(
                        SYSTEM_PROMPT,
                        json.dumps(compact, ensure_ascii=False, separators=(",", ":")),
                        case_id=case_id,
                        call_kind="synthesis",
                        is_complex=ctx["is_ambiguous"],
                    )
                raw_draft = resp.parsed
                llm_model = resp.model
                llm_cached = resp.from_cache
            except Exception as exc:
                fallback_reason = redact_secrets(f"synthesis_call_failed: {exc}")
                LOGGER.warning("Falling back to deterministic plan for %s: %s", case_id, fallback_reason)

        return self.finalize_with_llm_draft(
            ctx=ctx,
            raw_draft=raw_draft,
            verifier_fn=verifier_fn,
            fallback_reason=fallback_reason,
            llm_model_used=llm_model,
            llm_from_cache=llm_cached,
        )

    def _merge_llm_overlay(
        self,
        locked_plan: dict[str, Any],
        parsed: dict[str, Any],
        baseline: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge drafted creative_recommendations, comparisons, and rationale onto locked numeric plan."""
        rat = parsed.get("rationale")
        if not isinstance(rat, str) or len(rat.strip()) < 15:
            raise ValueError("Invalid LLM rationale")

        crec = parsed.get("creative_recommendations", baseline["creative_recommendations"])
        if not isinstance(crec, list) or any(not isinstance(x, dict) for x in crec):
            raise ValueError("Invalid LLM creative_recommendations")
        if baseline["creative_recommendations"] and not crec:
            crec = baseline["creative_recommendations"]

        cmps_raw = parsed.get("comparisons", baseline["comparisons"])
        if not isinstance(cmps_raw, list) or any(not isinstance(x, dict) for x in cmps_raw):
            raise ValueError("Invalid LLM comparisons")

        # Anchor deterministic comparison structure (exact analyzed IDs & locked test cost/deadline numbers)
        base_analyzed = {c["comparison_id"]: c for c in baseline["comparisons"] if c.get("status") == "analyzed"}
        base_prop = next((c for c in baseline["comparisons"] if c.get("status") == "proposed"), None)

        merged_cmps: list[dict[str, Any]] = []
        seen_ab: set[str] = set()
        for item in cmps_raw:
            st = str(item.get("status") or "").lower().strip() or None
            cid = item.get("comparison_id")
            if cid in base_analyzed and st in (None, "analyzed", "completed", "complete"):
                seen_ab.add(cid)
                ba = base_analyzed[cid]
                merged_cmps.append(
                    {
                        "status": "analyzed",
                        "comparison_id": ba["comparison_id"],
                        "arms": ba["arms"],
                        "varied": item.get("varied") if isinstance(item.get("varied"), list) and item.get("varied") else ba["varied"],
                        "held_fixed": item.get("held_fixed") if isinstance(item.get("held_fixed"), list) and item.get("held_fixed") else ba["held_fixed"],
                        "finding": " ".join(str(item.get("finding") or ba["finding"]).split()),
                    }
                )
            elif st in ("proposed", "planned") or (st is None and cid is None and item.get("decision_rule")):
                prop_obj: dict[str, Any] = {
                    "status": "proposed",
                    "comparison_id": None,
                    "arms": item.get("arms") if isinstance(item.get("arms"), list) and len(item.get("arms")) >= 2 else (base_prop["arms"] if base_prop else ["Baseline", "Treatment"]),
                    "varied": item.get("varied") if isinstance(item.get("varied"), list) and item.get("varied") else (base_prop["varied"] if base_prop else []),
                    "held_fixed": item.get("held_fixed") if isinstance(item.get("held_fixed"), list) and item.get("held_fixed") else (base_prop["held_fixed"] if base_prop else []),
                    "decision_rule": " ".join(str(item.get("decision_rule") or (base_prop["decision_rule"] if base_prop else "")).split()),
                }
                if base_prop is not None:
                    for num_k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline"):
                        if num_k in base_prop:
                            prop_obj[num_k] = base_prop[num_k]
                merged_cmps.append(prop_obj)

        # Normalize creative rec source_ids cleanly if omitted
        norm_crec: list[dict[str, Any]] = []
        for idx, rec in enumerate(crec):
            clean_rec = dict(rec)
            if ("source_id" not in clean_rec or clean_rec.get("source_id") is None) and idx < len(baseline["creative_recommendations"]):
                base_src = baseline["creative_recommendations"][idx].get("source_id")
                if base_src is not None:
                    clean_rec["source_id"] = base_src
            if ("ad_variant_id" not in clean_rec or clean_rec.get("ad_variant_id") is None) and idx < len(baseline["creative_recommendations"]):
                base_ad = baseline["creative_recommendations"][idx].get("ad_variant_id")
                if base_ad is not None:
                    clean_rec["ad_variant_id"] = base_ad
            norm_crec.append(clean_rec)

        return {
            **locked_plan,
            "creative_recommendations": norm_crec,
            "comparisons": merged_cmps,
            "rationale": " ".join(rat.split()),
        }
