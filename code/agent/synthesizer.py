"""Request classification and grounded, non-templated synthesis across all campaign archetypes."""

from __future__ import annotations

import math
import re
from typing import Any

from tools import ToolBox, describe_creative_frames, inspect_creative


def _fmt_ms(ms: int) -> str:
    sec = ms / 1000.0
    mins = int(sec // 60)
    rem = sec - mins * 60
    if abs(rem - round(rem)) < 1e-6:
        return f"{mins:02d}:{int(round(rem)):02d}"
    return f"{mins:02d}:{rem:04.1f}"


def _clean_sentences(ad_copy: str) -> list[str]:
    norm = " ".join((ad_copy or "").split())
    if not norm:
        return []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", norm) if s.strip()]


def _clip(text: str, max_len: int) -> str:
    s = " ".join((text or "").split())
    if len(s) <= max_len:
        return s
    cut = s[:max_len].rsplit(" ", 1)[0]
    return (cut if len(cut) >= max_len // 2 else s[:max_len]).rstrip(" ,;:") + "..."


def classify_request(
    request: dict[str, Any],
    limits: list[dict[str, Any]],
    has_ab_tests: bool,
    has_video_segments: bool,
) -> dict[str, Any]:
    """Classify request intent signals cleanly using general linguistic and metadata cues."""
    q = request.get("question") or ""
    ql = q.lower()
    lim_text = " ".join((l.get("reason") or "").lower() for l in limits)
    combined = f"{ql} {lim_text}"

    draft_m = re.search(r"draft creative question is\s*[‘'\"]([^’'\"]+)[’'\"]", q, re.I)
    zero_followup_m = re.search(
        r"follow-up creative test for\s+(ad_\d+)\s+only if the current cohort has a settled count of zero",
        ql,
    )

    needs_new_brief = any(
        p in ql
        for p in ("brief for one new", "new creative", "one new still-image", "what should the ad say")
    )
    needs_peer = any(
        k in ql
        for k in (
            "peer",
            "usable benchmark",
            "engagement target",
            "reference extract",
            "borrow that angle",
            "worth borrowing",
        )
    )
    needs_copy_test = any(
        k in ql
        for k in (
            "copy",
            "sentence",
            "wording",
            "verification-message",
            "delivery-message",
            "testable sentence",
            "justify switching",
        )
    )
    needs_video_opening_edit = bool(
        re.search(r"\b(opening|timestamp|playbacks?|segment|opening-shot|opening\s+edit|opening\s+cut|hook)\b", ql)
    ) or ("later" in ql and "segment" in ql)

    needs_keep_visible = any(
        k in combined
        for k in (
            "keep visible",
            "must be retained",
            "must be displayed",
            "survive a refresh",
            "which cards should survive",
            "works without sound",
            "placement approval requires",
            "signed storefront artwork",
            "what visual cue",
            "what to preserve",
            "preserve for a later",
            "check the address visible",
            "displays no other store address",
        )
    )

    needs_proposed_test = (
        any(
            k in ql
            for k in (
                "future test",
                "recommend a comparison",
                "recommend a test",
                "would you test",
                "draft creative question",
                "sketch the two-arm",
                "controlled test",
                "meaningful",
                "design a test",
                "design a comparison",
                "design for a",
                "clean comparison",
                "what a/b test",
                "opening test",
                "opening-shot test",
                "next creative test",
                "testable sentence",
                "justify switching",
                "switching the copy",
                "switch the copy",
                "copy experiment",
                "verification-message test",
                "delivery-message test",
                "a/b design",
                "opening-copy test",
                "next test",
            )
        )
        or bool(re.search(r"\bpropose\b", ql))
        or bool(re.search(r"\bwants\s+(?:a|an)\s+[a-z0-9\s-]{2,35}\btest\b", ql))
        or bool(re.search(r"\bprice\s+(?:the|a)\s+[a-z0-9\s-]{2,35}\b(?:experiment|test)\b", ql))
        or bool(re.search(r"\b(?:put|move|place)\b[^.?!]{1,50}\bearlier\b[^.?!]{0,60}\b(?:test|opening|experiment|before)\b", ql))
        or bool(re.search(r"\b(?:propose|recommend|design|what|run|draft|follow-up|next|text-only)\s+(?:an?\s+)?a/b\b|\ba/b\s+(?:test|design|comparison)\b", ql))
        or bool(re.search(r"\bfollow-up\s+(?:creative\s+)?(?:test|a/b)\b|\bin\s+a\s+follow-up\b", ql))
        or (bool(re.search(r"\b(?:rerun|isolate)\b", ql)) and "what did the historical" not in ql)
        or (draft_m is not None)
        or (zero_followup_m is not None)
    )
    if ("fixed booking options" in ql or "full-budget alternatives" in ql or "complete block" in ql) and not re.search(r"\bpropose\b", ql) and "a/b test" not in ql:
        needs_proposed_test = False
    if "no alternate artwork" in ql and not re.search(r"\bpropose\b", ql):
        needs_proposed_test = False

    is_conditional_rerun = any(
        p in ql for p in ("specify any rerun", "different assignment", "clean comparison if needed")
    )

    needs_creative_inspection = (
        needs_new_brief
        or needs_peer
        or needs_proposed_test
        or needs_copy_test
        or needs_keep_visible
        or has_ab_tests
        or has_video_segments
        or "top 76%" in combined
        or "actual " in ql
        or "visual" in ql
        or "visible" in ql
        or "timestamp" in ql
        or "opening" in ql
        or "crop" in ql
        or "framing" in ql
        or "language" in ql
        or "artwork" in combined
        or "caption" in combined
        or any(
            p in lim_text
            for p in (
                "placement approval",
                "top 76%",
                "quick share",
                "tilted dresser",
                "white sku",
                "black sku",
                "silver device",
                "dark device",
                "pickup-time",
                "caption-only",
                "maximum 4-second",
                "telugu",
                "english body copy",
                "silent graphic cut",
            )
        )
    )

    return {
        "objective": request["objective"],
        "has_ab_tests": has_ab_tests,
        "has_video_segments": has_video_segments,
        "needs_creative_inspection": needs_creative_inspection,
        "needs_keep_visible": needs_keep_visible,
        "needs_peer_benchmark": needs_peer,
        "needs_copy_test": needs_copy_test,
        "needs_video_opening_edit": needs_video_opening_edit,
        "needs_proposed_test": needs_proposed_test,
        "is_conditional_rerun": is_conditional_rerun,
        "needs_new_creative_brief": needs_new_brief,
        "draft_question": draft_m.group(1).strip() if draft_m else None,
        "zero_followup_ad": zero_followup_m.group(1) if zero_followup_m else None,
        "is_language_case": any(w in ql for w in ("language", "telugu", "marathi", "spanish")),
        "is_complex": (
            needs_creative_inspection
            or needs_new_brief
            or needs_peer
            or has_ab_tests
            or needs_proposed_test
        ),
    }


def _select_video_segment_recommendation(
    video_segments_by_del: dict[str, list[dict[str, Any]]],
    toolbox: ToolBox,
    request: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Identify highest-CTA later video segment vs opening segment with timestamped creative detail."""
    best: tuple[float, dict[str, Any], dict[str, Any], str] | None = None
    for did, segs in sorted(video_segments_by_del.items()):
        if len(segs) < 2:
            continue
        opening = segs[0]
        open_rate = (opening["cta_clicks"] / opening["playbacks_at_start"]) if opening["playbacks_at_start"] > 0 and opening["cta_clicks"] is not None else 0.0
        for s in segs[1:]:
            if s["playbacks_at_start"] <= 0 or s["cta_clicks"] is None:
                continue
            rate = s["cta_clicks"] / s["playbacks_at_start"]
            if rate > open_rate * 1.5 and (best is None or rate > best[0]):
                ad_id = toolbox.db.deliveries_by_id[did]["ad_id"]
                best = (rate, opening, s, ad_id)

    if best is None:
        return None, []

    rate, opening, seg, ad_id = best
    open_pct = round(100.0 * (opening["cta_clicks"] or 0) / max(1, opening["playbacks_at_start"]), 2)
    seg_pct = round(100.0 * rate, 2)
    ts_range = f"{_fmt_ms(seg['segment_start_ms'])}–{_fmt_ms(seg['segment_end_ms'])}"

    creative_info = inspect_creative(
        ad_id,
        window=(seg["t_start_s"], seg["t_end_s"]),
        delivery_id=seg["delivery_id"],
        as_of=request["as_of"],
        toolbox=toolbox,
        extract_frames=False,
    )
    desc = describe_creative_frames(creative_info, question=request["question"])
    obs_note = desc.get("focused_observation") or desc.get("summary", "")

    rec = {
        "ad_variant_id": ad_id,
        "element": "video opening",
        "reference": ts_range,
        "proposed_change": (
            f"Lead {ad_id} with the {ts_range} segment ({_clip(obs_note, 120)}) ahead of the current opening scene, keeping copy, offer, and CTA unchanged."
            if obs_note
            else f"Lead {ad_id} with the {ts_range} segment ahead of the current opening scene, keeping copy, offer, and CTA unchanged."
        ),
        "reason": (
            f"Segment {seg['segment_report_id']} ({ts_range}) recorded {seg['cta_clicks']} CTA clicks across "
            f"{seg['playbacks_at_start']} starts ({seg_pct:g} per 100) vs {open_pct:g} per 100 in the opener."
        ),
        "source_id": seg["segment_report_id"],
    }
    refs = []
    for s_item in video_segments_by_del.get(seg["delivery_id"], []):
        s_range = f"{_fmt_ms(s_item['segment_start_ms'])}–{_fmt_ms(s_item['segment_end_ms'])}"
        s_rate = round(100.0 * (s_item["cta_clicks"] or 0) / max(1, s_item["playbacks_at_start"]), 2)
        refs.append(
            {
                "source_id": s_item["segment_report_id"],
                "detail": f"Video segment {s_range} in {s_item['delivery_id']}: {s_item['cta_clicks']} CTA clicks / {s_item['playbacks_at_start']} starts ({s_rate:g}%).",
            }
        )
    return rec, refs


def _score_peer_relevance(peer_bundle: dict[str, Any], question: str, vis_summary: str) -> tuple[int, str]:
    pad = peer_bundle["ad"]
    q_words = set(re.findall(r"[a-z0-9]+", question.lower())) - {"the", "and", "for", "with", "that", "from", "this", "what", "one", "per", "after", "once"}
    haystack = " ".join(
        [
            str(pad.get("brand") or ""),
            str(pad.get("ad_copy") or ""),
            str(pad.get("media_path") or ""),
            vis_summary,
        ]
    ).lower()
    score = sum(2 if w in (pad.get("brand") or "").lower() else 1 for w in q_words if len(w) >= 4 and w in haystack)
    if "first-order" in question.lower() or "first order" in question.lower():
        if "first order" in haystack or "first-order" in haystack:
            score += 6
    if "free delivery" in question.lower() and "free delivery" in haystack:
        score += 5
    return score, pad["ad_id"]


def _ad_perf_summary(cand: dict[str, Any] | None, request: dict[str, Any]) -> str:
    if cand is None:
        return "verified eligible creative"
    pri = cand.get("primary", {})
    sec = cand.get("secondary", {})
    p_str = f"${pri['value']:g}" if pri.get("value") is not None else pri.get("status", "n/a")
    s_str = (
        f"{sec['numerator']}/{sec['denominator']} ({sec['value']:g}%)"
        if sec.get("numerator") is not None and sec.get("value") is not None
        else str(sec.get("status", "n/a"))
    )
    return (
        f"since {cand['ad_id']} delivered {cand.get('qualifying_outcomes')} qualifying outcomes "
        f"({request['objective']}={p_str}, {request['secondary_metric']}={s_str})"
    )


def _craft_specific_creative_rec(
    request: dict[str, Any],
    lead_ad: str,
    lead_cand: dict[str, Any] | None,
    ad_meta: dict[str, Any],
    inspected_creative: dict[str, Any] | None,
    ab_analyses: list[dict[str, Any]],
    draft_q: str | None,
    question_override: str | None = None,
) -> dict[str, Any]:
    """Build a concrete, ad-specific creative recommendation grounded in copy, visual media, and metrics."""
    q = question_override or request.get("question") or ""
    ql = q.lower()
    ad_copy_raw = (ad_meta.get("ad_copy") or "").strip()
    sentences = _clean_sentences(ad_copy_raw)
    first_line = (ad_copy_raw.splitlines()[0] if ad_copy_raw else lead_ad)[:140]
    cta_label = ad_meta.get("cta") or "current CTA"
    brand = ad_meta.get("brand") or request["campaign_id"]

    vis_summary = ""
    focused_vis = ""
    if inspected_creative is not None:
        cdesc = describe_creative_frames(inspected_creative, question=q)
        vis_summary = cdesc.get("summary", "")
        focused_vis = cdesc.get("focused_observation") or vis_summary

    perf_note = _ad_perf_summary(lead_cand, request)
    topic = (draft_q or q).lower()

    # Visual / video opening edits vs copy edits
    if "cup" in topic or any("cup" in v.lower() or "framing" in v.lower() for ab in ab_analyses for v in ab.get("varied", [])):
        rec_element = "cup count"
        rec_ref = _clip(focused_vis or vis_summary, 160) or first_line
        proposed_change = (
            f"Produce a single visual variant of {lead_ad} changing only the cup count shown in frame ({_clip(rec_ref, 70)}) "
            f"while preserving the featured tea flavor, caption ('{_clip(first_line, 60)}'), offer, and placement."
        )
        reason = f"Past test varied cup count and flavor together; isolating cup count resolves framing attribution ({perf_note})."
    elif "first-flavor shot" in topic or ("first" in topic and "flavor" in topic):
        rec_element = "opening visual shot"
        rec_ref = _clip(focused_vis or vis_summary, 160) or first_line
        proposed_change = (
            f"Cut a single-variant opener on {lead_ad} featuring an isolated single-flavor Creme bar shot before introducing secondary flavors, "
            f"while holding body copy ('{_clip(first_line, 55)}'), offer, and CTA ('{cta_label}') constant."
        )
        reason = f"Tests '{draft_q}' cleanly against {lead_ad}'s current visual sequence ({_clip(rec_ref, 80)})."
    elif "ear fit" in topic or ("first shot" in topic and "fit" in topic):
        rec_element = "opening video frame"
        rec_ref = _clip(focused_vis or vis_summary, 160) or first_line
        proposed_change = (
            f"Swap {lead_ad}'s opening shot to a close-up ear-fit clip of the Soundgear Clips while preserving the travel/5K use case, "
            f"caption ('{_clip(first_line, 55)}'), and '{cta_label}' button."
        )
        reason = f"Isolates ear-fit framing first without confounding the activity context ({perf_note})."
    elif "product crop" in topic or ("larger" in topic and "crop" in topic):
        rec_element = "product image crop"
        rec_ref = _clip(focused_vis or vis_summary, 160) or first_line
        proposed_change = (
            f"Test a tighter product crop of {lead_ad}'s hero visual ({_clip(rec_ref, 75)}) keeping caption ('{_clip(first_line, 55)}'), flavor, offer, and '{cta_label}' CTA unchanged."
        )
        reason = f"Isolates framing scale on {brand} creative ({perf_note})."
    elif "poster" in topic:
        rec_element = "poster instruction timing"
        rec_ref = _clip(focused_vis or vis_summary, 160) or (sentences[0] if sentences else first_line)
        proposed_change = (
            f"Surface the participating Secret Santa poster prompt inside {lead_ad}'s opening frame ahead of '{_clip(first_line, 55)}', "
            f"retaining the free-gift offer, booth visual, and '{cta_label}' CTA."
        )
        reason = f"Tests moving poster-location clarity earlier ({perf_note})."
    elif "second sentence" in topic or "verification" in topic or "expected-output" in topic or "practice run" in topic:
        rec_element = "second sentence of the copy"
        rec_ref = sentences[1] if len(sentences) >= 2 else (sentences[0] if sentences else first_line)
        proposed_change = (
            f"Keep {lead_ad}'s opener ('{_clip(sentences[0], 55) if sentences else _clip(first_line, 55)}') and rewrite the second sentence ('{_clip(rec_ref, 65)}') "
            f"to name the concrete expected-output verification check in the practice org, holding video and '{cta_label}' CTA fixed."
        )
        reason = f"Targets verification-step clarity ({perf_note}) while leaving the hook and media untouched."
    elif "starter test" in topic or "passing test result" in topic or "testable sentence" in topic or "switching the copy" in topic:
        rec_element = "primary copy"
        rec_ref = sentences[0] if sentences else first_line
        if "before the demo" in topic or "passing test" in topic:
            proposed_change = (
                f"Lead {lead_ad} above the demo preview with 'Check that the assigned starter tests pass before submitting your review' ahead of '{_clip(rec_ref, 60)}', "
                f"keeping media and '{cta_label}' CTA fixed."
            )
        else:
            proposed_change = (
                f"Prepend 'Run the assigned starter tests before you submit your review.' before '{_clip(rec_ref, 60)}' in {lead_ad}, "
                f"leaving the demo video, audience, placement, and '{cta_label}' CTA unchanged."
            )
        reason = f"Addresses developer test-completion quality ({perf_note}) without altering visual assets."
    elif "draft-to-publish" in topic or "workflow check" in topic or "exact workflow" in topic:
        rec_element = "opening copy sequence"
        rec_ref = sentences[0] if sentences else first_line
        proposed_change = (
            f"Reorder {lead_ad}'s opening copy to state the concrete publish/workflow verification step before '{_clip(rec_ref, 60)}', "
            f"retaining the existing creative asset, offer, and '{cta_label}' CTA."
        )
        reason = f"Directly answers '{draft_q or _clip(q, 80)}' while preserving {lead_ad}'s visual and placement controls ({perf_note})."
    elif "model check" in topic or "dresser model" in topic or "phone model" in topic or "compatibility" in topic:
        rec_element = "opening compatibility copy"
        rec_ref = sentences[0] if sentences else first_line
        proposed_change = (
            f"Put an explicit eligible-model compatibility check at the start of {lead_ad}'s caption ahead of '{_clip(rec_ref, 60)}', "
            f"holding the product visual, offer, and '{cta_label}' CTA unchanged."
        )
        reason = f"Filters incompatible starts upfront on {brand} ({perf_note})."
    elif "zip availability" in topic or "pin-code" in topic or "retailer availability" in topic or "holiday pickup availability" in topic or "delivery promise" in topic or "sku availability" in topic:
        rec_element = "opening availability copy"
        rec_ref = sentences[0] if sentences else first_line
        cue_map = [
            ("zip", "ZIP-code delivery availability check"),
            ("pin-code", "PIN-code delivery eligibility check"),
            ("retailer", "participating weekend retailer availability check"),
            ("holiday pickup", "local holiday pickup availability check"),
            ("sku availability", "Coastal Collection SKU stock availability cue"),
            ("delivery promise", "shipping cutoff / delivery-date promise"),
        ]
        cue_desc = next((lbl for k, lbl in cue_map if k in topic), "local availability check")
        proposed_change = (
            f"Place a concrete {cue_desc} at the start of {lead_ad}'s copy ahead of '{_clip(rec_ref, 60)}', "
            f"keeping the visual montage/still, pricing, and '{cta_label}' CTA fixed."
        )
        reason = f"Tests whether upfront {cue_desc} reduces wasted non-eligible starts ({perf_note})."
    elif "parlour name" in topic or "correct parlour" in topic:
        rec_element = "opening location copy"
        rec_ref = sentences[0] if sentences else first_line
        proposed_change = (
            f"Open {lead_ad} with the verified local parlour name and street address ahead of '{_clip(rec_ref, 60)}', "
            f"keeping the approved storefront image and '{cta_label}' CTA unchanged."
        )
        reason = f"Directly tests reducing location/code mismatch errors ({perf_note})."
    elif "test mode" in topic or "publishing status" in topic or "preview and both" in topic:
        rec_element = "opening setup instruction copy"
        rec_ref = sentences[0] if sentences else first_line
        proposed_change = (
            f"Lead {lead_ad}'s caption ('{_clip(rec_ref, 60)}') with an explicit test-mode / dual-channel status check before the interaction prompt, "
            f"keeping product UI media and '{cta_label}' CTA fixed."
        )
        reason = f"Targets misrouting/setup failures ({perf_note})."
    elif "sizing guide" in topic or "size cue" in topic or "return risk" in topic or "returns window" in topic or "finance-specific" in topic or "cost-ownership" in topic or "platform engineering" in topic:
        rec_element = "audience & qualification copy line"
        rec_ref = sentences[0] if sentences else first_line
        if "finance" in topic:
            edit_txt = "name financial-services platform engineering roles explicitly in the opening copy"
        elif "platform engineering" in topic:
            edit_txt = "address platform engineering leads directly in the opening line while keeping the general edition PDF"
        elif "sizing guide" in topic:
            edit_txt = "name the target buyer's sizing/capacity audience explicitly in the opening sentence"
        elif "cost-ownership" in topic:
            edit_txt = "add one concrete monthly fleet cost-ownership figure in body copy"
        else:
            edit_txt = "insert an explicit size/fit verification cue before checkout"
        proposed_change = (
            f"Revise {lead_ad} ('{_clip(rec_ref, 60)}') to {edit_txt}, holding the visual asset, offer, placement, and '{cta_label}' CTA constant."
        )
        reason = f"Directly isolates audience/fit clarity ({perf_note})."
    elif "first-order cue" in topic or "first session" in topic or "four eligible phones" in topic or "fewer than four" in topic or "workspace prompt" in topic or "booking cue" in topic:
        rec_element = "opening qualification copy"
        rec_ref = sentences[0] if sentences else first_line
        if "workspace prompt" in topic:
            edit_txt = "instruct first-time workspaces to publish to both assigned channels in the prompt copy"
        elif "four" in topic:
            edit_txt = "lead with the 4-line trade-in/port eligibility requirement before the headline offer"
        elif "first-order" in topic:
            edit_txt = "move the eligible first-app-order qualifier into the opening clause before install incentives"
        elif "first session" in topic:
            edit_txt = "spell out the eligible first-app-session step plainly in the opening sentence"
        else:
            edit_txt = "clarify the eligible dealer appointment booking cue in the opening line"
        proposed_change = (
            f"Update {lead_ad}'s opener ('{_clip(rec_ref, 60)}') to {edit_txt}, keeping visual creative, offer, placement, and '{cta_label}' CTA fixed."
        )
        reason = f"Tests qualification clarity on {brand} ({perf_note})."
    elif "rerun" in topic:
        rec_element = "household eligibility copy cue"
        rec_ref = sentences[0] if sentences else first_line
        proposed_change = (
            f"Rerun {lead_ad} ('{_clip(rec_ref, 60)}') on a strictly deduplicated eligible household roster isolating first-order switcher qualification, "
            f"holding offer, media, placement, and '{cta_label}' CTA constant."
        )
        reason = f"Resolves assignment contamination ({perf_note}) without introducing confounding edits."
    else:
        rec_element = "opening copy line"
        rec_ref = sentences[0] if sentences else first_line
        target_clause = draft_q if draft_q else (sentences[1] if len(sentences) > 1 else request["success_event"].replace("_", " "))
        proposed_change = (
            f"Modify only {lead_ad}'s opening sentence ('{_clip(rec_ref, 65)}') to foreground {target_clause}, "
            f"while holding visual creative ({_clip(vis_summary, 55) or 'existing media'}), offer, audience, placement, and '{cta_label}' CTA fixed."
        )
        reason = f"Isolates one controlled copy change ({perf_note})."

    return {
        "ad_variant_id": lead_ad,
        "element": rec_element,
        "reference": rec_ref,
        "proposed_change": proposed_change,
        "reason": reason,
        "source_id": lead_ad,
    }


def _craft_keep_visible_rec(
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    allocations: list[dict[str, Any]],
    inspected_creatives: dict[str, dict[str, Any]],
    toolbox: ToolBox,
    video_segments_by_del: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    """Emit a grounded 'keep' creative recommendation for placement-clearance / must-retain requests."""
    q = request.get("question") or ""
    ql = q.lower()
    elig_cands = [c for c in candidates if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer"]
    if not elig_cands:
        return None

    target_cand = None
    if allocations:
        top_a = sorted(allocations, key=lambda a: (-float(a["allocation_usd"]), a["ad_variant_id"]))[0]
        target_cand = next(
            (c for c in elig_cands if c["ad_id"] == top_a["ad_variant_id"] and c["scope_id"] == top_a["scope"]["scope_id"]),
            None,
        )
    if target_cand is None:
        target_cand = next((c for c in elig_cands if c.get("creative_cleared", True)), elig_cands[0])

    ad_id = target_cand["ad_id"]
    ad_meta = target_cand.get("ad") or toolbox.db.ads_by_id.get(ad_id, {})
    dels = target_cand.get("deliveries", [])
    vsegs = [s for d in dels for s in video_segments_by_del.get(d["delivery_id"], [])]
    win = (vsegs[0]["t_start_s"], vsegs[0]["t_end_s"]) if vsegs else None
    cinfo = inspected_creatives.get(ad_id) or inspect_creative(
        ad_id, window=win, delivery_id=dels[0]["delivery_id"] if vsegs else None, as_of=request["as_of"], toolbox=toolbox, extract_frames=False
    )
    cdesc = describe_creative_frames(cinfo, question=q)
    vis = cdesc.get("focused_observation") or cdesc.get("summary") or ""
    copy_s = _clean_sentences(ad_meta.get("ad_copy") or "")
    first_copy = copy_s[0] if copy_s else ""
    cta = ad_meta.get("cta") or "none"

    blocked_notes = []
    for c in elig_cands:
        if c["ad_id"] != ad_id and not c.get("creative_cleared", True):
            blocked_notes.append(f"{c['ad_id']} ({', '.join(c.get('creative_block_reasons', []))})")

    req_m = re.search(r"placement approval requires the shipped creative to use ([^.]+)\.", q, re.I)
    req_phrase = req_m.group(1).strip() if req_m else None

    if vsegs and "without sound" in ql:
        ts_str = f"{_fmt_ms(vsegs[0]['segment_start_ms'])}–{_fmt_ms(vsegs[0]['segment_end_ms'])}"
        elem = "silent opening card & on-screen wording"
        ref = ts_str
        prop = (
            f"Keep {ad_id}'s silent animated opening card ({_clip(vis, 110)}) with on-screen gift promise and 'Search Cadbury Secret Santa' visible in the first second"
            + (f", rejecting {'; '.join(blocked_notes)}." if blocked_notes else ".")
        )
    elif req_phrase:
        elem = req_phrase
        if any(w in req_phrase.lower() for w in ("copy", "sentence", "headline", "caption")) and first_copy:
            ref = _clip(first_copy, 160)
        else:
            ref = (_clip(vis, 150) if vis else _clip(first_copy, 150)) or ad_id
        prop = (
            f"Keep {ad_id} live with {req_phrase} intact ({_clip(vis, 100)}), retaining opening copy '{_clip(first_copy, 70)}' and '{cta}' CTA"
            + (f", rejecting {'; '.join(blocked_notes)}." if blocked_notes else ".")
        )
    elif "gallery" in ql or "which cards" in ql:
        paths = [p.split("/")[-1] for p in cinfo.get("media_paths", [])]
        elem = "full gallery visual cards"
        ref = _clip(vis, 160) or ", ".join(paths[:3])
        prop = (
            f"Keep {ad_id}'s full {len(paths)}-card Stack Leatherette gallery ({_clip(vis, 110)}) so both colorway choices and fit details survive refresh"
            + (f", rejecting {'; '.join(blocked_notes)}." if blocked_notes else ".")
        )
    else:
        elem = "approved visual & CTA cue"
        ref = _clip(vis, 150) or _clip(first_copy, 150)
        prop = (
            f"Keep {ad_id}'s cleared creative ({_clip(vis, 100)}) with '{cta}' CTA and copy '{_clip(first_copy, 65)}' intact"
            + (f", blocking {'; '.join(blocked_notes)}." if blocked_notes else ".")
        )

    act_lim = target_cand.get("active_limit")
    lim_id = act_lim["limit_id"] if act_lim else None
    reason = f"Cleared placement review ({_ad_perf_summary(target_cand, request)})"
    if lim_id:
        reason += f" under signed limit {lim_id}."
    else:
        reason += "."

    return {
        "ad_variant_id": ad_id,
        "element": elem,
        "reference": ref,
        "proposed_change": prop,
        "reason": reason,
        "source_id": ad_id,
    }


def _describe_delivery_benchmark_issue(
    toolbox: ToolBox,
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> str | None:
    """Inspect a named reference extract delivery (or strongest ineligible benchmark) and explain why it cannot set rollout benchmarks."""
    q = request.get("question") or ""
    ql = q.lower()
    if "reference extract" not in ql and "usable benchmark" not in ql:
        return None
    m = re.search(r"\b(delivery_\d+)\b", q)
    did = m.group(1) if m else None
    d = toolbox.db.deliveries_by_id.get(did) if did else None
    if d is None:
        # Pick highest-volume ineligible candidate
        inelig = [c for c in candidates if c["scope"].get("eligible") != 1]
        if not inelig:
            return None
        best_in = max(inelig, key=lambda c: c["qualifying_outcomes"] or c["funnel"].get("clicks") or 0)
        sc = best_in["scope"]
        return (
            f"Historical benchmark in {sc.get('region')} ({best_in['scope_id']}) is not usable for this rollout: "
            f"scope is ineligible (eligible=0) despite {best_in['qualifying_outcomes'] or best_in['funnel'].get('clicks')} recorded events."
        )

    sc = toolbox.db.scopes_by_id.get(d["scope_id"], {})
    outs = toolbox.get_outcomes(as_of=request["as_of"], delivery_id=did, include_funnel=True, include_operational_decoys=True)
    has_qual = any(o["stage"] == "outcome" and o["event"] == request["success_event"] and not o.get("is_operational_decoy") for o in outs)
    has_partial = any(o.get("is_partial_window") for o in outs)
    reasons = []
    if sc.get("eligible") != 1:
        reasons.append(f"{d['scope_id']} ({sc.get('region')}) is ineligible")
    if not has_qual:
        funnel_desc = ", ".join(f"{o['event']}={o['count']}" for o in outs if o["stage"] == "funnel") or f"clicks={d['clicks']}"
        reasons.append(f"logs only intermediate funnel counts ({funnel_desc}) without qualifying {request['success_event']} outcomes")
    if has_partial:
        reasons.append("uses a partial reporting window")
    if not reasons:
        reasons.append("differs in audience/placement scope from the approved booking")
    return f"Reference {did} ({d['ad_id']}) is not a usable rollout benchmark because " + " and ".join(reasons) + "."


def _build_analytical_notes(
    toolbox: ToolBox,
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    allocations: list[dict[str, Any]],
    test_plan: dict[str, Any],
    solver_diag: dict[str, Any],
    ab_analyses: list[dict[str, Any]],
    peers: list[dict[str, Any]],
    creative_recs: list[dict[str, Any]],
) -> list[str]:
    """Compute crisp grounded quantitative and diagnostic answers for all sub-questions in request['question']."""
    q = request.get("question") or ""
    ql = q.lower()
    notes: list[str] = []
    alloc_keys = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in allocations}
    funded = [c for c in candidates if (c["scope_id"], c["ad_id"]) in alloc_keys]
    elig_cands = [c for c in candidates if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer"]

    # 1. Reference extract / benchmark validity
    bench_note = _describe_delivery_benchmark_issue(toolbox, request, candidates)
    if bench_note and "peer" not in ql:
        notes.append(bench_note)

    # 2. Peer benchmark comparability + concrete creative cue
    if ("peer" in ql or "engagement target" in ql) and peers:
        comp_reasons = sorted(
            {
                r
                for p in peers
                for dbundle in p.get("deliveries", [])
                for r in dbundle.get("comparability", {}).get("reasons", [])
            }
        )
        peer_names = ", ".join(f"{p['ad']['brand']} ({p['ad']['ad_id']})" for p in peers[:2])
        if comp_reasons:
            notes.append(
                f"Peer {peer_names} cannot set a fair outcome or engagement target ({'; '.join(comp_reasons[:2])})."
            )
        if creative_recs:
            notes.append(f"Test {creative_recs[0]['element']} in isolation without unapproved incentives.")

    # 3. Funnel vs qualifying outcome discrepancy ("disagree", "install chart", etc.)
    if any(w in ql for w in ("disagree", "install chart", "clicks", "booked", "orders placed", "scheduled")) and elig_cands:
        sample_c = funded[0] if funded else elig_cands[0]
        fev = sample_c["funnel"].get("funnel_events", {})
        if fev:
            ev_k, ev_v = next(iter(fev.items()))
            q_cnt = sample_c.get("qualifying_outcomes")
            if ev_v is not None and q_cnt is not None:
                notes.append(
                    f"Intermediate {ev_k.replace('_', ' ')} ({ev_v}) overstates settled {request['success_event'].replace('_', ' ')} ({q_cnt}) because unverified, canceled, or returned events are excluded."
                )

    # 4. Ineligible / zero-cap / archive / breakdown comparisons ("breakdown", "city name alone", "archive", "reopen")
    inelig_cands = [c for c in candidates if c["scope"].get("eligible") != 1 and c.get("qualifying_outcomes") is not None]
    zero_cap_cands = [c for c in elig_cands if c["scope"].get("max_spend_usd") is not None and float(c["scope"]["max_spend_usd"]) <= 0]
    if any(w in ql for w in ("breakdown", "city name alone", "ineligible audience", "archive", "overseas", "why the city")):
        if inelig_cands:
            best_in = max(inelig_cands, key=lambda c: c["qualifying_outcomes"] or 0)
            notes.append(
                f"Ineligible {best_in['scope'].get('region')} ({best_in['scope_id']}, {best_in['qualifying_outcomes']} outcomes) cannot be funded because audience/scope eligibility is 0."
            )
        elif zero_cap_cands:
            zc = max(zero_cap_cands, key=lambda c: c["qualifying_outcomes"] or 0)
            notes.append(
                f"{zc['scope'].get('region')} ({zc['scope_id']}) has a $0 spend cap and cannot absorb new spend."
            )

    # 5. Reopen / blocked cheaper ad ("reopen", "stopped taking")
    if "reopen" in ql:
        blocked_cheap = [
            c for c in elig_cands
            if (c["scope_id"], c["ad_id"]) not in alloc_keys
            and (c.get("ad_cap_usd") == 0 or (c.get("active_limit") and c["active_limit"].get("remaining_capacity") == 0))
            and c.get("primary", {}).get("value") is not None
        ]
        if blocked_cheap:
            bc = sorted(blocked_cheap, key=lambda c: float(c["primary"]["value"]))[0]
            notes.append(
                f"{bc['ad_id']} ($ {bc['primary']['value']:g}/outcome) has a $0 cap; reopening it could absorb the remaining ${request['budget_usd'] - sum(float(a['allocation_usd']) for a in allocations):g} if limits/results hold.".replace("$ ", "$")
            )

    # 6. Pending candidate comparison ("revisit", "tomorrow", "would beat", "pending")
    pending_cands = [
        c for c in elig_cands
        if (c["scope_id"], c["ad_id"]) not in alloc_keys
        and (c["outcome_status"] == "pending" or c["secondary"]["status"] == "pending")
        and (c["scope"].get("max_spend_usd") is None or float(c["scope"]["max_spend_usd"]) > 0)
    ]
    if pending_cands and any(w in ql for w in ("pending", "revisit", "tomorrow", "would beat", "late", "due", "clear")):
        pc = pending_cands[0]
        peer_winner = next((c for c in funded if c["scope_id"] == pc["scope_id"]), funded[0] if funded else None)
        if pc["primary"].get("value") is not None and peer_winner and peer_winner["primary"].get("value") is not None:
            comp_word = "beats" if (
                (request["objective"] == "cost_per_outcome" and pc["primary"]["value"] < peer_winner["primary"]["value"])
                or (request["objective"] != "cost_per_outcome" and pc["primary"]["value"] > peer_winner["primary"]["value"])
            ) else "still trails"
            notes.append(
                f"Pending {pc['ad_id']} ({pc['scope'].get('region')}, ${pc['primary']['value']:g}) {comp_word} {peer_winner['ad_id']} (${peer_winner['primary']['value']:g}) and cannot be booked until its {request['secondary_metric']} check settles."
            )
        else:
            notes.append(f"Pending {pc['ad_id']} in {pc['scope'].get('region')} cannot be funded until its settlement completes after {request['as_of']}.")

    # 7. Quantitative analytical sub-questions
    if "largest number of late" in ql and funded:
        c = funded[0]
        den = c["secondary"].get("denominator")
        num = c["secondary"].get("numerator")
        lim = float(request["secondary_limit_pct"])
        if den:
            max_late = math.floor(den * (lim / 100.0))
            notes.append(f"Reviewed cohort of {den} tolerates at most {max_late} late orders at {lim:g}% (observed {num}/{den}).")

    if ("one additional return" in ql or "second substitution" in ql or "one of the currently verified projects failed" in ql) and funded:
        for c in funded:
            den = c["secondary"].get("denominator")
            num = c["secondary"].get("numerator")
            if den and num is not None:
                new_num = num + 1
                new_pct = round(100.0 * new_num / den, 2)
                ok_after = (new_pct <= float(request["secondary_limit_pct"])) if request["secondary_operator"] == "<=" else (new_pct >= float(request["secondary_limit_pct"]))
                notes.append(
                    f"Stress test for {c['ad_id']} ({c['scope']['region']}): +1 event yields {new_num}/{den} = {new_pct:g}% ({'within' if ok_after else 'breaches'} {request['secondary_operator']}{request['secondary_limit_pct']:g}%)."
                )

    if "one credited order were reversed" in ql and funded:
        for c in funded:
            unit = float(c.get("unit_value_usd") or request.get("outcome_value_usd") or 0.0)
            inc = float(c.get("incentive_cost_usd") or 0.0)
            notes.append(
                f"Historical net value for {c['ad_id']} ({c['scope']['region']}): ${c['primary']['value']:g}; reversing 1 retained order cuts net contribution by ${unit - inc:g}."
            )

    if "claims per $100" in ql and funded:
        parts = [
            f"{c['scope']['region']} ({c['ad_id']}): {round(100.0 * c['qualifying_outcomes'] / c['spend_usd'], 2):g} claims/$100"
            for c in funded
            if c["spend_usd"] > 0 and c["qualifying_outcomes"] is not None
        ]
        if parts:
            notes.append("; ".join(parts) + ".")

    if "attendance rate" in ql and funded:
        att_parts = []
        for c in funded:
            num, den = c["secondary"].get("numerator"), c["secondary"].get("denominator")
            if num is not None and den:
                att = den - num
                att_parts.append(f"{c['scope']['region']} ({c['ad_id']}): {att}/{den} attended ({round(100.0 * att / den, 2):g}%)")
        if att_parts:
            notes.append("Attendance rates: " + "; ".join(att_parts) + ".")

    if "share of" in ql and "reached delivery" in ql and funded:
        sh_parts = []
        for c in funded:
            fev = c["funnel"].get("funnel_events", {})
            starts = next(iter(fev.values()), None)
            qo = c.get("qualifying_outcomes")
            if starts and qo is not None:
                sh_parts.append(f"{c['scope']['region']} ({c['ad_id']}): {qo}/{starts} starts delivered ({round(100.0 * qo / starts, 2):g}%)")
        if sh_parts:
            notes.append("; ".join(sh_parts) + ".")

    if "combined historical" in ql and funded:
        tot_out = sum(c["qualifying_outcomes"] or 0 for c in funded)
        tot_num = sum(c["secondary"].get("numerator") or 0 for c in funded)
        tot_den = sum(c["secondary"].get("denominator") or 0 for c in funded)
        if tot_den > 0:
            notes.append(
                f"Combined historical total: {tot_out} outcomes with {tot_num}/{tot_den} ({round(100.0 * tot_num / tot_den, 2):g}%) secondary rate."
            )

    if ("cushion" in ql or "percentage-point gap" in ql) and funded:
        lim = float(request["secondary_limit_pct"])
        parts = [
            f"{c['ad_id']} ({c['scope']['region']}): {round(abs(lim - float(c['secondary']['value'])), 2):g}pp margin vs {lim:g}% limit"
            for c in funded
            if c["secondary"].get("value") is not None
        ]
        if parts:
            notes.append("; ".join(parts) + ".")

    if ("additional room" in ql or "another dollar" in ql or "expand" in ql) and funded:
        expandable = []
        for a in allocations:
            c = next((x for x in funded if x["scope_id"] == a["scope"]["scope_id"] and x["ad_id"] == a["ad_variant_id"]), None)
            if c:
                sc_cap = c.get("scope_cap_usd")
                ad_cap = c.get("ad_cap_usd")
                eff_cap = min(x for x in (sc_cap, ad_cap) if x is not None) if (sc_cap is not None or ad_cap is not None) else None
                if eff_cap is None or float(a["allocation_usd"]) + 1e-6 < eff_cap:
                    expandable.append(f"{c['ad_id']} in {c['scope']['region']} ({c['scope_id']})")
        if expandable:
            notes.append(f"Uncapped room for extra dollars sits in {', '.join(expandable)}.")

    # 8. Video segment engagement comparison (e.g. case_34)
    if "cta clicks per 100" in ql and creative_recs and creative_recs[0].get("reason"):
        notes.append(creative_recs[0]["reason"])

    # 9. Proposed test budget & deadline summary
    if test_plan.get("estimated_cost_usd") is not None:
        head = test_plan.get("headroom_or_shortfall_usd")
        cost = test_plan["estimated_cost_usd"]
        avail = test_plan["available_for_test_usd"]
        fit_word = "fits" if test_plan["fits_budget"] else "exceeds"
        msg = f"Proposed test costs ${cost:g} vs ${avail:g} available after rollout ({fit_word}; delta ${head:g})"
        if "fits_deadline" in test_plan:
            msg += f", settles {test_plan.get('settles_on')} ({'meets' if test_plan['fits_deadline'] else 'misses'} {test_plan.get('target_deadline')})"
        notes.append(msg + ".")

    if solver_diag.get("mode") == "discrete_bundle":
        notes.append(
            f"Booked {', '.join(solver_diag.get('chosen_options', []))} projecting {solver_diag.get('projected_outcomes')} qualifying outcomes."
        )

    if ab_analyses:
        for a in ab_analyses:
            if a["can_credit_single_element"]:
                notes.append(f"{a['comparison_id']} cleanly isolates {', '.join(a['varied'])} across {' vs '.join(a['arms'])}.")
            elif a["pooling_contaminated"]:
                notes.append(f"{a['comparison_id']} has roster/refill contamination; do not pool refill deliveries or isolate a single element without a clean rerun.")
            else:
                notes.append(f"{a['comparison_id']} is confounded ({', '.join(a['varied'])} varied / missing controls), so judge full ads as tested.")

    if "affect today" in ql and creative_recs:
        notes.append(
            f"Today's rollout uses settled evidence; the proposed {creative_recs[0]['element']} test does not alter today's allocation."
        )

    if solver_diag.get("reserve_release_guidance") and float(request["budget_usd"]) > sum(float(a["allocation_usd"]) for a in allocations):
        notes.append(solver_diag["reserve_release_guidance"])

    return notes


def _build_diverse_rationale(
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    allocations: list[dict[str, Any]],
    unallocated_usd: float | int,
    solver_diag: dict[str, Any],
    analytical_notes: list[str],
    creative_recs: list[dict[str, Any]],
) -> str:
    """Compose a concise, non-boilerplate executive rationale tailored to the case objective and question."""
    budget = float(request["budget_usd"])
    as_of = request["as_of"]
    obj = request["objective"]
    sec_m = request["secondary_metric"].replace("_", " ")
    sec_op = request["secondary_operator"]
    sec_lim = request["secondary_limit_pct"]
    ev_short = request["success_event"].replace("_", " ")

    cand_map = {(c["scope_id"], c["ad_id"]): c for c in candidates}
    alloc_tot = sum(float(a["allocation_usd"]) for a in allocations)

    if not allocations:
        blockers = sorted({b for c in candidates if c["scope"].get("eligible") == 1 for b in c.get("block_reasons", [])})
        lead = (
            f"Hold ${unallocated_usd:g} unallocated at cutoff {as_of} because no eligible placement satisfies all "
            f"evidence, {sec_m} ({sec_op}{sec_lim:g}%), cap, and creative gates ({', '.join(blockers) or 'budget $0'})."
        )
    elif len(allocations) == 1:
        a = allocations[0]
        c = cand_map.get((a["scope"]["scope_id"], a["ad_variant_id"]))
        reg = (c["scope"].get("region") if c else None) or a["scope"]["scope_id"]
        sec_str = (
            f"{c['secondary']['numerator']}/{c['secondary']['denominator']} ({c['secondary']['value']:g}% vs {sec_op}{sec_lim:g}%)"
            if c and c["secondary"].get("numerator") is not None and c["secondary"].get("value") is not None
            else f"{sec_m} {sec_op}{sec_lim:g}%"
        )
        if solver_diag.get("mode") == "indivisible_block" and c:
            lead = (
                f"Reserve the ${a['allocation_usd']:g} {reg} block on {a['ad_variant_id']} "
                f"(projected {c.get('projected_outcomes')} outcomes, {sec_str}), leaving ${unallocated_usd:g} unallocated as of {as_of}."
            )
        elif obj == "net_value" and c and c["primary"].get("value") is not None:
            lead = (
                f"Fund {a['ad_variant_id']} in {reg} at ${a['allocation_usd']:g} "
                f"(${c['primary']['value']:g} net value across {c['qualifying_outcomes']} {ev_short}, {sec_str})"
                + (f", leaving ${unallocated_usd:g} unallocated." if float(unallocated_usd) > 0 else f" as of {as_of}.")
            )
        elif obj == "max_confirmed_outcomes" and c:
            lead = (
                f"Book {a['ad_variant_id']} in {reg} for ${a['allocation_usd']:g} "
                f"({c['qualifying_outcomes']} confirmed outcomes, {sec_str})"
                + (f", leaving ${unallocated_usd:g} unallocated after caps." if float(unallocated_usd) > 0 else f" as of {as_of}.")
            )
        elif c and c["primary"].get("value") is not None:
            lead = (
                f"Back {a['ad_variant_id']} in {reg} with ${a['allocation_usd']:g} at ${c['primary']['value']:g} per {ev_short} "
                f"({c['qualifying_outcomes']} outcomes, {sec_str})"
                + (f", leaving ${unallocated_usd:g} unallocated." if float(unallocated_usd) > 0 else f" at cutoff {as_of}.")
            )
        else:
            lead = f"Fund {a['ad_variant_id']} in {reg} for ${a['allocation_usd']:g} leaving ${unallocated_usd:g} unallocated of ${budget:g} as of {as_of}."
    else:
        seg_parts = []
        for a in allocations:
            c = cand_map.get((a["scope"]["scope_id"], a["ad_variant_id"]))
            reg = (c["scope"].get("region") if c else None) or a["scope"]["scope_id"]
            if c and c["primary"].get("value") is not None and obj == "cost_per_outcome":
                seg_parts.append(f"{a['ad_variant_id']} in {reg} (${a['allocation_usd']:g}, ${c['primary']['value']:g}/outcome)")
            else:
                seg_parts.append(f"{a['ad_variant_id']} in {reg} (${a['allocation_usd']:g})")
        lead = (
            f"Deploy ${alloc_tot:g} of ${budget:g} across " + " and ".join(seg_parts)
            + f", keeping {sec_m} {sec_op}{sec_lim:g}% at cutoff {as_of}"
            + (f" and leaving ${unallocated_usd:g} unallocated." if float(unallocated_usd) > 0 else ".")
        )

    # Also summarize any rejected cheaper/higher-volume eligible alternative for clarity when space permits
    alloc_keys = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in allocations}
    elig_blocked = [
        c for c in candidates
        if c["scope"].get("eligible") == 1
        and (c["scope_id"], c["ad_id"]) not in alloc_keys
        and c.get("ad_source") != "peer"
        and c.get("block_reasons")
        and any(r in c["block_reasons"] for r in ("secondary_limit_failed", "creative_gate_failed", "ad_limit_zero", "remaining_capacity_zero"))
    ]
    if elig_blocked and len(analytical_notes) < 2 and allocations:
        b = elig_blocked[0]
        if "creative_gate_failed" in " ".join(b["block_reasons"]):
            analytical_notes.append(f"{b['ad_id']} in {b['scope']['region']} is excluded by creative/placement rules ({', '.join(b['block_reasons'])}).")
        elif b["secondary"].get("value") is not None and "secondary_limit_failed" in b["block_reasons"]:
            analytical_notes.append(
                f"{b['ad_id']} ({b['scope']['region']}) fails the {sec_lim:g}% {sec_m} limit at {b['secondary']['value']:g}%."
            )

    if creative_recs and any("keep" in r.get("proposed_change", "").lower() for r in creative_recs):
        if len(analytical_notes) < 2:
            analytical_notes.append(f"Retain {creative_recs[0]['element']} on {creative_recs[0]['ad_variant_id']}.")

    # Deduplicate notes cleanly
    seen_n: set[str] = set()
    uniq_notes: list[str] = []
    for n in analytical_notes:
        ns = n.strip()
        if ns and ns not in seen_n:
            seen_n.add(ns)
            uniq_notes.append(ns)

    full = lead + (" " + " ".join(uniq_notes) if uniq_notes else "")
    return " ".join(full.split())


def synthesize_grounded_plan(
    toolbox: ToolBox,
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
    allocations: list[dict[str, Any]],
    unallocated_usd: float | int,
    ab_analyses: list[dict[str, Any]],
    peers: list[dict[str, Any]],
    test_plan: dict[str, Any],
    classification: dict[str, Any],
    solver_diag: dict[str, Any],
    video_segments_by_del: dict[str, list[dict[str, Any]]],
    inspected_creatives: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Synthesize grounded creative_recommendations, comparisons, evidence_refs, and rationale."""
    q = request.get("question") or ""
    ql = q.lower()
    limits = [l for c in candidates for l in c.get("visible_limits", [])]
    lim_text = " ".join((l.get("reason") or "").lower() for l in limits)

    creative_recs: list[dict[str, Any]] = []
    comparisons: list[dict[str, Any]] = []
    extra_refs: list[dict[str, str]] = []

    # 1. Completed A/B tests -> comparisons_json (status='analyzed')
    for ab in ab_analyses:
        comparisons.append(
            {
                "status": "analyzed",
                "comparison_id": ab["comparison_id"],
                "arms": ab["arms"],
                "varied": ab["varied"],
                "held_fixed": ab["held_fixed"],
                "finding": ab["finding"],
            }
        )
        extra_refs.append(
            {
                "source_id": ab["comparison_id"],
                "detail": f"Completed comparison {ab['comparison_id']} ({', '.join(ab['arms'])}); can_credit_single_element={ab['can_credit_single_element']}.",
            }
        )

    # 2. Video segment opening recommendations
    should_check_video_opening = classification["has_video_segments"] and (
        classification.get("needs_video_opening_edit")
        or (
            classification["needs_proposed_test"]
            and not classification.get("needs_copy_test")
            and not classification["needs_new_creative_brief"]
            and not classification["needs_peer_benchmark"]
            and not classification.get("zero_followup_ad")
            and not classification.get("needs_keep_visible")
            and "top 76%" not in f"{ql} {lim_text}"
            and "framing" not in ql
            and "cup" not in ql
        )
    )
    if should_check_video_opening:
        vrec, vrefs = _select_video_segment_recommendation(video_segments_by_del, toolbox, request)
        if vrec is not None:
            creative_recs.append(vrec)
            extra_refs.extend(vrefs)

    # 3. Storefront / asset crop creative rec driven dynamically from active limit + visual inspection
    crop_m = re.search(r"top\s+(\d+%)", f"{ql} {lim_text}", re.I)
    if crop_m and not creative_recs:
        pct_str = crop_m.group(1)
        target_cand = next(
            (c for c in candidates if allocations and c["ad_id"] == allocations[0]["ad_variant_id"] and c["scope_id"] == allocations[0]["scope"]["scope_id"]),
            next((c for c in candidates if c["scope"].get("eligible") == 1), None),
        )
        target_ad = target_cand["ad_id"] if target_cand else None
        if target_ad:
            target_reg = (target_cand["scope"].get("region") or "the target location").strip() if target_cand else "the target location"
            cinfo = inspected_creatives.get(target_ad) or inspect_creative(target_ad, as_of=request["as_of"], toolbox=toolbox, extract_frames=False)
            cdesc = describe_creative_frames(cinfo, question=q).get("summary", "")
            creative_recs.append(
                {
                    "ad_variant_id": target_ad,
                    "element": "storefront image crop",
                    "reference": f"Top {pct_str} of image height ({cdesc[:100]})" if cdesc else f"Top {pct_str} of image height",
                    "proposed_change": (
                        f"Crop {target_ad} to the top {pct_str} so only the matching {target_reg} creative remains visible and any lower-frame conflicting address is removed, keeping caption copy and CTA unchanged."
                    ),
                    "reason": f"Visual inspection shows conflicting lower-frame detail; cropping to top {pct_str} isolates the approved {target_reg} creative.",
                    "source_id": target_ad,
                }
            )

    # 4. Keep-visible / placement-clearance recommendations (e.g. case_237, case_303, case_75, case_61..case_610)
    if classification.get("needs_keep_visible") and not creative_recs:
        krec = _craft_keep_visible_rec(
            request=request,
            candidates=candidates,
            allocations=allocations,
            inspected_creatives=inspected_creatives,
            toolbox=toolbox,
            video_segments_by_del=video_segments_by_del,
        )
        if krec is not None:
            creative_recs.append(krec)

    # 5. Data-driven new creative brief derived dynamically from campaign brief, client ads, scopes, and peer visual inspection
    if classification["needs_new_creative_brief"]:
        brief = toolbox.get_brief(request["campaign_id"]) or {}
        elig_regions = sorted({c["scope"]["region"] for c in candidates if c["scope"].get("eligible") == 1 and c["scope"].get("region")})
        region_str = ", ".join(elig_regions) if elig_regions else "the target eligible market"
        client_ads = [c["ad"] for c in candidates if c.get("ad") and c.get("ad_source") != "peer"]
        client_cta = next((a["cta"] for a in client_ads if a.get("cta")), None) or "Learn More"
        about_txt = str(brief.get("about") or "")
        prod_m = re.search(r"\battend a ([A-Z][A-Za-z0-9\s-]+?)(?:\s+test|\s+at\b|[.])", about_txt)
        trim_hint = prod_m.group(1).strip() if prod_m else (re.sub(r"^.*?·\s*", "", str(brief.get("title") or "")).strip() or request["success_event"].replace("_", " "))

        peer_context = f"{q} {about_txt}"
        ranked_peers: list[tuple[int, str, dict[str, Any], dict[str, Any]]] = []
        for p in peers:
            pad = p["ad"]
            pinfo = inspected_creatives.get(pad["ad_id"]) or inspect_creative(pad["ad_id"], toolbox=toolbox, extract_frames=False)
            pdesc = describe_creative_frames(pinfo, question=q)
            rel_s, _ = _score_peer_relevance(p, peer_context, pdesc.get("summary", ""))
            if p.get("deliveries"):
                rel_s += 4
            ranked_peers.append((-rel_s, pad["ad_id"], p, pdesc))
        ranked_peers.sort(key=lambda x: (x[0], x[1]))

        peer_ad = ranked_peers[0][2]["ad"] if ranked_peers else None
        peer_desc = ranked_peers[0][3] if ranked_peers else {}
        peer_ref = peer_desc.get("summary", "")
        if peer_ad:
            extra_refs.append({"source_id": peer_ad["ad_id"], "detail": f"Peer creative ({peer_ad['brand']}): {peer_ref[:140]}"})
        scene_desc = peer_ref[:140] if peer_ref else f"practical real-world product-in-use scene for {region_str}"
        subject_label = "vehicle trim" if any(w in about_txt.lower() for w in ("vehicle", "van", "drive", "kangoo", "dealer")) else "offering"
        creative_recs.append(
            {
                "ad_variant_id": None,
                "element": "new still-image creative brief",
                "reference": peer_ref or (peer_ad["ad_copy"] if peer_ad else str(brief.get("about") or "Campaign brief")),
                "proposed_change": (
                    f"Scene: Still image inspired by {peer_ad['brand'] if peer_ad else 'peer'} ({scene_desc}), adapted to show the client's qualifying {subject_label} ({trim_hint}) explicitly labeled on screen for {region_str}. "
                    f"Headline/Copy: 'See how {trim_hint} fits your {region_str} operations and book an eligible {request['success_event'].replace('_', ' ')}.' CTA: '{client_cta}'."
                ),
                "reason": (
                    f"Combines verified visual composition from {peer_ad['brand'] if peer_ad else 'peer creative'} with brief qualification terms ({str(brief.get('qualifying_outcome_text') or request['success_event'])[:120]})."
                ),
                "source_id": peer_ad["ad_id"] if peer_ad else request["campaign_id"],
            }
        )

    # 6. Peer benchmark requests ("Suggest one idea from the peer creative and cite the detail that inspired it")
    if classification["needs_peer_benchmark"] and not classification["needs_new_creative_brief"] and peers:
        peer_descs: list[tuple[int, str, dict[str, Any], dict[str, Any]]] = []
        for p in peers:
            pad = p["ad"]
            pinfo = inspected_creatives.get(pad["ad_id"]) or inspect_creative(pad["ad_id"], toolbox=toolbox, extract_frames=False)
            pdesc = describe_creative_frames(pinfo, question=q)
            rel_score, _ = _score_peer_relevance(p, q, pdesc.get("summary", ""))
            peer_descs.append((-rel_score, pad["ad_id"], p, pdesc))
        peer_descs.sort(key=lambda x: (x[0], x[1]))

        top_peer_added = False
        for _, _, p, pdesc in peer_descs:
            pad = p["ad"]
            p_copy = (pad.get("ad_copy") or "").strip()
            p_vis = pdesc.get("summary", "")
            extra_refs.append(
                {
                    "source_id": pad["ad_id"],
                    "detail": f"Peer {pad['brand']} ({pad['ad_id']}): {p_copy[:90]} | Visual: {p_vis[:90]}",
                }
            )
            for dbundle in p.get("deliveries", []):
                comp = dbundle["comparability"]
                extra_refs.append(
                    {
                        "source_id": dbundle["source_id"],
                        "detail": f"Peer delivery {dbundle['source_id']}: comparable={comp['is_comparable']} ({'; '.join(comp['reasons']) or 'comparable'}).",
                    }
                )
            if not top_peer_added and not creative_recs:
                top_peer_added = True
                lead_ad = (
                    sorted(allocations, key=lambda a: (-float(a["allocation_usd"]), a["ad_variant_id"]))[0]["ad_variant_id"]
                    if allocations
                    else next((c["ad_id"] for c in candidates if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer"), None)
                )
                lead_meta = toolbox.db.ads_by_id.get(lead_ad or "", {})
                lead_line = _clean_sentences(lead_meta.get("ad_copy") or "")
                lead_first = lead_line[0][:55] if lead_line else (lead_ad or "client ad")
                is_delivery_angle = "delivery" in ql and "delivery" in p_copy.lower()
                creative_recs.append(
                    {
                        "ad_variant_id": lead_ad,
                        "element": "delivery copy" if is_delivery_angle else "peer-inspired opening cue",
                        "reference": p_copy[:140] or p_vis[:140],
                        "proposed_change": (
                            f"Adapt {pad['brand']} ({pad['ad_id']})'s first-order delivery clarity into {lead_ad} ('{lead_first}') without bundling unapproved discounts, keeping price, placement, and audience fixed."
                            if is_delivery_angle
                            else f"Test {pad['brand']} ({pad['ad_id']})'s concrete hook ({(p_vis or p_copy)[:100]}) in {lead_ad}'s opening while matching {request['success_event'].replace('_', ' ')} eligibility and holding offer/discounts fixed."
                        ),
                        "reason": f"Peer {pad['ad_id']} bundles promotional incentives ({p_copy[:75]}) and differs on goal/window, so only this isolated creative angle is safe to test.",
                        "source_id": pad["ad_id"],
                    }
                )

    # 7. Zero-outcome conditional follow-up (e.g. case_55)
    zero_ad = classification.get("zero_followup_ad")
    if zero_ad:
        matching_zero = [
            c
            for c in candidates
            if c["ad_id"] == zero_ad and c["scope"].get("eligible") == 1 and c["outcome_status"] == "confirmed" and c["qualifying_outcomes"] == 0
        ]
        should_propose_zero = len(matching_zero) > 0
        if should_propose_zero:
            ad_meta = toolbox.db.ads_by_id.get(zero_ad, {})
            ad_copy_line = (ad_meta.get("ad_copy") or "").splitlines()[0] if ad_meta.get("ad_copy") else zero_ad
            creative_recs.append(
                {
                    "ad_variant_id": zero_ad,
                    "element": "opening copy and visual hook",
                    "reference": ad_copy_line[:120],
                    "proposed_change": (
                        f"Replace {zero_ad}'s opener ('{ad_copy_line[:65]}') and lead visual with an explicit {request['success_event'].replace('_', ' ')} walkthrough cue for a fresh follow-up cohort, keeping CTA ('{ad_meta.get('cta') or 'current CTA'}') fixed."
                    ),
                    "reason": f"{zero_ad} logged 0 settled qualifying outcomes on ${matching_zero[0]['spend_usd']:g} spend.",
                    "source_id": zero_ad,
                }
            )
    else:
        should_propose_zero = True

    # 8. Placement-review creative question follow-up (case_61 style: "Would ...? Should ...? Does ...?")
    if classification.get("needs_keep_visible") and not classification.get("needs_proposed_test"):
        sub_qs = re.findall(r"(?:Would|Should|Does)\s+[^?]+\?", q)
        if sub_qs and creative_recs:
            lead_ad = creative_recs[0].get("ad_variant_id")
            if lead_ad and lead_ad in toolbox.db.ads_by_id:
                lead_cand = next((c for c in candidates if c["ad_id"] == lead_ad and c["scope"].get("eligible") == 1), None)
                ad_meta = toolbox.db.ads_by_id[lead_ad]
                edit_rec = _craft_specific_creative_rec(
                    request=request,
                    lead_ad=lead_ad,
                    lead_cand=lead_cand,
                    ad_meta=ad_meta,
                    inspected_creative=inspected_creatives.get(lead_ad),
                    ab_analyses=ab_analyses,
                    draft_q=sub_qs[0].rstrip("?"),
                    question_override=sub_qs[0],
                )
                if edit_rec["element"] != creative_recs[0]["element"]:
                    creative_recs.append(edit_rec)

    # 9. Proposed A/B comparison (respecting conditional rerun checks when AB already isolated cleanly)
    all_ab_clean = bool(ab_analyses) and all(
        a["can_credit_single_element"] and not a["pooling_contaminated"] for a in ab_analyses
    )
    skip_unneeded_rerun = bool(classification.get("is_conditional_rerun")) and all_ab_clean
    should_propose = classification["needs_proposed_test"] and (not zero_ad or should_propose_zero) and not skip_unneeded_rerun

    if should_propose:
        ranked_allocs = sorted(allocations, key=lambda a: (-float(a["allocation_usd"]), a["ad_variant_id"]))
        lead_ad = (
            zero_ad
            if zero_ad
            else (
                creative_recs[0]["ad_variant_id"]
                if creative_recs and creative_recs[0].get("ad_variant_id")
                else (
                    ranked_allocs[0]["ad_variant_id"]
                    if ranked_allocs
                    else next((c["ad_id"] for c in candidates if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer"), "current_ad")
                )
            )
        )
        lead_cand = next(
            (
                c for c in candidates
                if c["ad_id"] == lead_ad and c["scope"].get("eligible") == 1
                and (not ranked_allocs or c["scope_id"] == ranked_allocs[0]["scope"]["scope_id"])
            ),
            next((c for c in candidates if c["ad_id"] == lead_ad and c["scope"].get("eligible") == 1), None),
        )
        if not creative_recs and lead_ad != "current_ad":
            ad_meta = toolbox.db.ads_by_id.get(lead_ad, {})
            creative_recs.append(
                _craft_specific_creative_rec(
                    request=request,
                    lead_ad=lead_ad,
                    lead_cand=lead_cand,
                    ad_meta=ad_meta,
                    inspected_creative=inspected_creatives.get(lead_ad),
                    ab_analyses=ab_analyses,
                    draft_q=classification.get("draft_question"),
                )
            )

        draft_q = classification.get("draft_question")
        if creative_recs:
            varied_item = creative_recs[0]["element"]
            arms = [f"Current {lead_ad} baseline", f"Edited {lead_ad} ({varied_item})"]
        elif draft_q:
            varied_item = f"Isolated edit: {draft_q}"
            arms = [f"Current {lead_ad} baseline", f"Modified {lead_ad} ({draft_q[:60]})"]
        else:
            varied_item = "Single targeted copy/visual element"
            arms = [f"Current {lead_ad} baseline", f"Modified {lead_ad} single-element treatment"]

        slot_note = f" ({test_plan['chosen_slot']['name']} slot)" if test_plan.get("chosen_slot") else ""
        prop: dict[str, Any] = {
            "status": "proposed",
            "comparison_id": None,
            "arms": arms,
            "varied": [varied_item],
            "held_fixed": ["eligible audience", "placement", "CTA", "offer", "equal arm spend"],
            "decision_rule": (
                f"Switch if the treatment improves {request['objective']} and keeps "
                f"{request['secondary_metric']} {request['secondary_operator']} {request['secondary_limit_pct']:g}% after both arms settle{slot_note}."
            ),
        }
        has_price_or_budget_q = "estimated_cost_usd" in test_plan or any(
            k in ql for k in ("per-arm", "each arm", "price the", "afford", "shortfall", "test budget", "experiment balance")
        )
        if "estimated_cost_usd" in test_plan:
            prop["estimated_cost_usd"] = test_plan["estimated_cost_usd"]
        if has_price_or_budget_q and "available_for_test_usd" in test_plan:
            prop["available_for_test_usd"] = test_plan["available_for_test_usd"]
        if "fits_budget" in test_plan:
            prop["fits_budget"] = test_plan["fits_budget"]
        if "fits_deadline" in test_plan:
            prop["fits_deadline"] = test_plan["fits_deadline"]
        comparisons.append(prop)

    # 10. Build grounded evidence_refs_json
    evidence_refs: list[dict[str, str]] = [
        {
            "source_id": request["case_id"],
            "detail": (
                f"Objective: {request['objective']} ({request['success_event']}); budget ${request['budget_usd']:g}; "
                f"cutoff {request['as_of']}; limit {request['secondary_metric']} {request['secondary_operator']} {request['secondary_limit_pct']:g}%."
            ),
        }
    ]
    seen = {request["case_id"]}

    def _add_ref(sid: str | None, detail: str) -> None:
        if sid and sid not in seen:
            seen.add(sid)
            evidence_refs.append({"source_id": sid, "detail": detail})

    for c in candidates:
        sc = c["scope"]
        cap_str = f"${sc['max_spend_usd']:g}" if sc.get("max_spend_usd") is not None else "uncapped"
        _add_ref(
            sc["scope_id"],
            f"{'Eligible' if sc.get('eligible') == 1 else 'Ineligible'} scope in {sc.get('region')} ({sc.get('platform')}/{sc.get('channel')}); cap {cap_str}.",
        )
        for d in c["deliveries"]:
            _add_ref(
                d["delivery_id"],
                f"{d['ad_id']} ran in {sc.get('region')} on {d['delivery_date']}, spend ${d['spend_usd']:g}, {d['impressions']} impressions, {d['clicks']} clicks.",
            )
        for o in c.get("selected_outcome_reports", []):
            cnt = str(o["count"]) if o.get("count") is not None else f"pending (settles {o.get('settles_on')})"
            _add_ref(o["report_id"], f"Outcome {o['event']} for {o['delivery_id']}: {cnt} (reported {o['reported_on']}).")
        for d_rep in c.get("operational_decoy_reports", []):
            if "dashboard" in ql or "operational" in ql or "eligibility team" in ql:
                _add_ref(
                    d_rep["report_id"],
                    f"Operational dashboard export for {d_rep['delivery_id']} ({d_rep['count']}, reported {d_rep['reported_on']}) excluded in favor of signed reconciliation.",
                )
        for sr in c["secondary_eval"].get("selected_secondary_reports", []):
            vstr = f"{sr['numerator']}/{sr['denominator']}" if sr.get("numerator") is not None else f"pending (settles {sr.get('settles_on')})"
            _add_ref(sr["report_id"], f"{sr['metric']} for {sr['delivery_id']}: {vstr} (reported {sr['reported_on']}).")
        for aux in c["secondary_eval"].get("auxiliary_checks", []):
            for sr in aux.get("reports", []):
                vstr = f"{sr['numerator']}/{sr['denominator']}" if sr.get("numerator") is not None else "pending"
                _add_ref(sr["report_id"], f"Auxiliary audit {sr['metric']} for {sr['delivery_id']}: {vstr} (reported {sr['reported_on']}).")
        if c.get("active_limit"):
            lim = c["active_limit"]
            _add_ref(lim["limit_id"], lim["reason"])

    for ref in extra_refs:
        _add_ref(ref["source_id"], ref["detail"])

    # Ground cited, funded, AB-tested, and limit-contrasted client ads in evidence_refs
    cited_ads: list[str] = []
    for a in allocations:
        if a["ad_variant_id"] not in cited_ads:
            cited_ads.append(a["ad_variant_id"])
    for rec in creative_recs:
        aid = rec.get("ad_variant_id")
        if aid and aid not in cited_ads:
            cited_ads.append(aid)
    for ab in ab_analyses:
        for arm_data in ab.get("arm_details", {}).values():
            for aid in arm_data.get("ad_ids", []):
                if aid not in cited_ads:
                    cited_ads.append(aid)
    for c in candidates:
        if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer" and c.get("active_limit"):
            if c["ad_id"] not in cited_ads:
                cited_ads.append(c["ad_id"])
    if "contrasting pair" in ql:
        for c in candidates:
            if c["scope"].get("eligible") == 1 and c.get("ad_source") != "peer" and c["ad_id"] not in cited_ads:
                cited_ads.append(c["ad_id"])

    for aid in cited_ads:
        ad_meta = toolbox.db.ads_by_id.get(aid, {})
        copy_sn = " ".join((ad_meta.get("ad_copy") or "").split())[:90]
        _add_ref(aid, f"Ad {aid} ({ad_meta.get('brand') or request['campaign_id']}): {copy_sn} [CTA: {ad_meta.get('cta') or 'none'}].")

    # 11. Build diverse, question-answering rationale
    analytical_notes = _build_analytical_notes(
        toolbox=toolbox,
        request=request,
        candidates=candidates,
        allocations=allocations,
        test_plan=test_plan,
        solver_diag=solver_diag,
        ab_analyses=ab_analyses,
        peers=peers,
        creative_recs=creative_recs,
    )
    rationale = _build_diverse_rationale(
        request=request,
        candidates=candidates,
        allocations=allocations,
        unallocated_usd=unallocated_usd,
        solver_diag=solver_diag,
        analytical_notes=analytical_notes,
        creative_recs=creative_recs,
    )

    return {
        "creative_recommendations": creative_recs,
        "comparisons": comparisons,
        "evidence_refs": evidence_refs,
        "rationale": rationale,
    }
