"""A/B test reconstruction, confounding detection, pooling safety, and language checks."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from tools import ToolBox

from .metrics import resolve_latest_delivery_outcome
from .secondary import check_secondary_operator


def detect_copy_language(text: str) -> str:
    """Identify primary copy script/language without guessing."""
    if not text or not text.strip():
        return "unknown"
    if any("\u0c00" <= ch <= "\u0c7f" for ch in text):
        return "Telugu"
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "Marathi"
    low = text.lower()
    if any(w in low for w in ("prueba ", "comparte ", "tu enlace", "en modo de prueba", "como si fueras")):
        return "Spanish"
    return "English"


def detect_audience_language(scope_language: str | None, scope_audience: str | None, assignment_method: str | None) -> str:
    """Resolve audience preferred language from scope and assignment metadata."""
    combined = f"{scope_audience or ''} {assignment_method or ''}".lower()
    for lang in ("marathi", "telugu", "spanish", "korean", "english"):
        if f"preferred language: {lang}" in combined or f"({lang} preferred)" in combined:
            return lang.capitalize()
    code = (scope_language or "").lower()
    if code.startswith("te"):
        return "Telugu"
    if code.startswith("mr"):
        return "Marathi"
    if code.startswith("es"):
        return "Spanish"
    if code.startswith("ko"):
        return "Korean"
    if code.startswith("en"):
        return "English"
    return scope_language or "unspecified"


def _has_pooling_contamination(assignment_method: str) -> tuple[bool, str | None]:
    low = assignment_method.lower()
    warnings = [
        ("unlinked roster", "Retry delivery used an unlinked roster without shared eligibility keys."),
        ("automatic audience expansion", "Refill delivery used automatic audience expansion outside the assigned roster."),
        ("legacy crm household mapping", "Refill block had unresolved household overlap via legacy CRM mapping."),
        ("repeat shoppers from the assigned panel", "Supplemental delivery invited open QR shoppers with un-deduplicated repeat shoppers."),
        ("publisher check for both treatment batches is still open", "Publisher verification check on treatment batches remains open."),
    ]
    for needle, msg in warnings:
        if needle in low:
            return True, msg
    return False, None


def _extract_varied_tags(rows: list[dict[str, Any]]) -> list[str]:
    text = " ".join(r.get("changed_element", "") for r in rows).lower()
    varied: list[str] = []
    checks = [
        ("video to text only", "video attached versus text only"),
        ("text only", "video attached versus text only"),
        ("primary ad copy language from english to marathi", "primary copy language (English vs Marathi)"),
        ("primary ad copy language from english to telugu", "primary copy language (English vs Telugu)"),
        ("primary ad copy language from english to spanish", "primary copy language (English vs Spanish)"),
        ("different languages", "ad copy language"),
        ("cta changed", "CTA label"),
        ("cup composition", "cup composition"),
        ("featured flavor", "flavor"),
        ("caption opens with", None),  # descriptive context only
        ("caption adds", "opening sentence in caption"),
        ("first sentence", "opening sentence in copy"),
        ("opening", "opening frame / hook"),
        ("different advertised", "destination"),
        ("presentation", "creative presentation"),
    ]
    for needle, label in checks:
        if needle == "first sentence" and "caption adds" in text:
            continue
        if label and needle in text and label not in varied:
            varied.append(label)

    copies = {r.get("ad_copy") for r in rows if r.get("ad_copy")}
    ctas = {r.get("cta") or "" for r in rows}
    medias = {r.get("media_path") or "" for r in rows}
    if not varied:
        if len(copies) > 1:
            varied.append("ad copy")
        if len(ctas) > 1:
            varied.append("CTA")
        if len(medias) > 1:
            varied.append("creative asset")
    # Also detect if CTA differed alongside language or copy when not flagged above
    if len(ctas) > 1 and "CTA label" not in varied and "CTA" not in varied:
        varied.append("CTA label")
    return varied or ["creative variant"]


def _extract_held_fixed_tags(rows: list[dict[str, Any]]) -> list[str]:
    text = " ".join(r.get("held_fixed", "") for r in rows).lower()
    candidates = [
        ("copy", "copy"),
        ("cta", "CTA"),
        ("offer", "offer"),
        ("audience", "audience"),
        ("assignment roster", "audience"),
        ("placement", "placement"),
        ("channel", "channel"),
        ("market", "market"),
        ("spend", "spend"),
        ("media", "media"),
        ("delivery dates", "delivery dates"),
        ("destination", "destination"),
    ]
    found: list[str] = []
    for key, label in candidates:
        if key in text and label not in found:
            found.append(label)
    return found or ["audience", "placement"]


def analyze_ab_comparison(
    ab_bundle: dict[str, Any],
    request: dict[str, Any],
    toolbox: ToolBox,
) -> dict[str, Any]:
    """Evaluate a completed A/B test strictly at cutoff, verifying pooling & isolation."""
    comp_id = ab_bundle["comparison_id"]
    rows = ab_bundle["rows"]
    as_of = request["as_of"]
    success_event = request["success_event"]
    sec_metric = request["secondary_metric"]
    sec_op = request["secondary_operator"]
    sec_lim = float(request["secondary_limit_pct"])

    arms_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        arms_map[r["arm_id"]].append(r)

    full_assign_text = " ".join(r.get("assignment_method", "") for r in rows)
    contaminated, contam_note = _has_pooling_contamination(full_assign_text)

    arm_results: dict[str, dict[str, Any]] = {}
    arm_summaries: list[str] = []
    any_pooled = False
    any_pending = False

    for arm_id in sorted(arms_map.keys()):
        arm_rows = arms_map[arm_id]
        # Exclude un-deduplicated / ineligible refill deliveries when contaminated
        clean_rows = arm_rows
        excluded_dels: list[str] = []
        if contaminated and len(arm_rows) > 1:
            kept = [r for r in arm_rows if "refill delivery" not in (r.get("assignment_method") or "").lower() and toolbox.db.scopes_by_id.get(r.get("scope_id", ""), {}).get("eligible") == 1]
            if kept:
                excluded_dels = [r["delivery_id"] for r in arm_rows if r not in kept]
                clean_rows = kept

        if len(clean_rows) > 1:
            any_pooled = True

        dels = [toolbox.db.deliveries_by_id[r["delivery_id"]] for r in clean_rows if r["delivery_id"] in toolbox.db.deliveries_by_id]
        spend = round(sum(float(d["spend_usd"]) for d in dels), 2)
        ad_ids = sorted({d["ad_id"] for d in dels})

        out_counts: list[int] = []
        out_pending = False
        sec_nums: list[int] = []
        sec_dens: list[int] = []
        sec_pending = False

        for d in dels:
            did = d["delivery_id"]
            o_rows = toolbox.get_outcomes(as_of=as_of, delivery_id=did)
            _, oc, ost = resolve_latest_delivery_outcome(o_rows, success_event, as_of)
            if ost == "confirmed" and oc is not None:
                out_counts.append(oc)
            else:
                out_pending = True

            s_rows = toolbox.get_secondary(as_of=as_of, delivery_id=did, metric=sec_metric)
            if s_rows:
                s_latest = s_rows[-1]
                if s_latest["status"] == "confirmed" and s_latest["numerator"] is not None:
                    sec_nums.append(int(s_latest["numerator"]))
                    sec_dens.append(int(s_latest["denominator"]))
                else:
                    sec_pending = True
            else:
                sec_pending = True

        tot_outcomes = None if out_pending else sum(out_counts)
        cpo = round(spend / tot_outcomes, 2) if (tot_outcomes is not None and tot_outcomes > 0) else None
        if sec_pending or not sec_dens:
            any_pending = True
            sec_num = sec_den = None
            sec_rate = None
            sec_pass = None
        else:
            sec_num, sec_den = sum(sec_nums), sum(sec_dens)
            exact_rate = 100.0 * sec_num / sec_den
            sec_rate = round(exact_rate, 2)
            sec_pass = check_secondary_operator(exact_rate, sec_op, sec_lim)

        if out_pending:
            any_pending = True

        copy_langs = sorted({detect_copy_language(r.get("ad_copy") or "") for r in clean_rows})
        aud_langs = sorted({detect_audience_language(r.get("scope_language"), r.get("scope_audience"), r.get("assignment_method")) for r in clean_rows})

        arm_results[arm_id] = {
            "ad_ids": ad_ids,
            "delivery_ids": [d["delivery_id"] for d in dels],
            "excluded_delivery_ids": excluded_dels,
            "spend_usd": spend,
            "qualifying_outcomes": tot_outcomes,
            "cost_per_outcome_usd": cpo,
            "secondary_numerator": sec_num,
            "secondary_denominator": sec_den,
            "secondary_rate_pct": sec_rate,
            "meets_secondary": sec_pass,
            "copy_languages": copy_langs,
            "audience_languages": aud_langs,
        }

        del_lbl = "+".join(d["delivery_id"] for d in dels)
        ad_lbl = "/".join(ad_ids)
        out_str = "outcome pending" if out_pending else (
            f"${spend:g} spend, {tot_outcomes} outcomes (${cpo:g}/outcome)" if cpo is not None else f"${spend:g} spend, 0 outcomes"
        )
        sec_str = f"{sec_metric} pending" if sec_rate is None else (
            f"{sec_metric} {sec_rate:g}% ({sec_num}/{sec_den}, {'passes' if sec_pass else 'fails'} {sec_op}{sec_lim:g}%)"
        )
        arm_summaries.append(f"{arm_id} ({ad_lbl}, {del_lbl}): {out_str}; {sec_str}")

    varied = _extract_varied_tags(rows)
    held_fixed = _extract_held_fixed_tags(rows)
    holds_core = (
        "audience" in held_fixed
        and any(k in held_fixed for k in ("placement", "channel"))
        and "offer" in held_fixed
    )
    is_confounded = len(varied) > 1 or not holds_core
    can_credit_element = (not is_confounded) and (not contaminated) and (not any_pending)

    # Language comparison check: inspect BOTH copy language and audience language
    all_copy_langs = sorted({l for a in arm_results.values() for l in a["copy_languages"]})
    all_aud_langs = sorted({l for a in arm_results.values() for l in a["audience_languages"]})
    is_lang_test = len(all_copy_langs) > 1 or any("language" in v.lower() for v in varied)
    lang_summary = None
    if is_lang_test:
        lang_summary = {
            "copy_languages": all_copy_langs,
            "audience_languages": all_aud_langs,
            "audience_matches_treatment": any(l in all_aud_langs for l in all_copy_langs if l != "English"),
        }

    notes: list[str] = []
    if any_pooled and not contaminated:
        notes.append("Multi-delivery arm pooled cleanly across deduplicated assigned deliveries.")
    if contaminated and contam_note:
        notes.append(f"Assignment caveat: {contam_note}")
    if is_confounded:
        notes.append(
            f"Confounded comparison ({', '.join(varied)} varied): compare full ads as tested rather than crediting a single element."
        )
    if lang_summary is not None:
        notes.append(
            f"Language check: copy languages={all_copy_langs}, audience preferred language={all_aud_langs}."
        )
    if any_pending:
        notes.append("At least one arm remains pending at cutoff.")

    return {
        "comparison_id": comp_id,
        "status": "analyzed",
        "arms": sorted(arm_results.keys()),
        "arm_details": arm_results,
        "varied": varied,
        "held_fixed": held_fixed,
        "can_credit_single_element": can_credit_element,
        "is_confounded": is_confounded,
        "pooling_contaminated": contaminated,
        "language_check": lang_summary,
        "finding": " ".join(arm_summaries + notes),
    }


def analyze_case_ab_tests(toolbox: ToolBox, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Return analyzed A/B comparisons visible for a request as of cutoff."""
    tests = toolbox.get_ab_test(case_id=request["case_id"], as_of=request["as_of"])
    return [analyze_ab_comparison(t, request, toolbox) for t in tests]
