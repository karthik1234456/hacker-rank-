"""Deterministic evidence retrieval tools (no LLM calls)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import sys
from typing import Any

_CODE_DIR = Path(__file__).resolve().parent.parent
if str(_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(_CODE_DIR))

from db import DatasetDB


def _copy_dict(row: dict[str, Any]) -> dict[str, Any]:
    return dict(row)


class ToolBox:
    """Deterministic, cutoff-enforcing tool suite over DatasetDB."""

    def __init__(self, db: DatasetDB | None = None) -> None:
        self.db = db if db is not None else DatasetDB()

    def get_request(self, case_id: str) -> dict[str, Any] | None:
        """Return the marketing request row for case_id with source_id."""
        req = self.db.requests_by_case.get(case_id)
        return _copy_dict(req) if req is not None else None

    def get_brief(self, campaign_id: str) -> dict[str, Any] | None:
        """Return the campaign brief metadata and markdown for campaign_id."""
        brief = self.db.briefs.get(campaign_id)
        return _copy_dict(brief) if brief is not None else None

    def get_scopes(self, case_id: str) -> list[dict[str, Any]]:
        """Return all client scopes (eligible and ineligible) linked to case_id."""
        scopes = self.db.scopes_by_case.get(case_id, [])
        return [_copy_dict(s) for s in sorted(scopes, key=lambda x: x["scope_id"])]

    def get_ad_limits(
        self,
        ad_id: str,
        scope_id: str | None = None,
        as_of: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return ad limits for ad_id (optionally filtered by scope_id and cutoff as_of).

        When as_of is provided, rows with reported_on > as_of are excluded completely.
        Each returned row includes an `is_effective` boolean (`effective_on <= as_of`).
        """
        if scope_id is not None:
            rows = self.db.limits_by_scope_ad.get((scope_id, ad_id), [])
        else:
            rows = self.db.limits_by_ad.get(ad_id, [])

        out: list[dict[str, Any]] = []
        for r in rows:
            if as_of is not None and r["reported_on"] > as_of:
                continue
            item = _copy_dict(r)
            item["is_effective"] = (r["effective_on"] <= as_of) if as_of is not None else True
            out.append(item)
        out.sort(key=lambda x: (x["reported_on"], x["effective_on"], x["limit_id"]))
        return out

    def query_delivery(
        self,
        scope_id: str | None = None,
        ad_id: str | None = None,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
    ) -> list[dict[str, Any]]:
        """Query delivery_report rows joined with ad_source and scope metadata."""
        if scope_id is None and ad_id is None:
            raise ValueError("query_delivery requires scope_id or ad_id")

        if scope_id is not None and ad_id is not None:
            candidates = [
                d for d in self.db.deliveries_by_scope.get(scope_id, []) if d["ad_id"] == ad_id
            ]
        elif scope_id is not None:
            candidates = self.db.deliveries_by_scope.get(scope_id, [])
        else:
            candidates = self.db.deliveries_by_ad.get(ad_id or "", [])

        filters = filters or {}
        out: list[dict[str, Any]] = []
        for d in candidates:
            if as_of is not None and d["delivery_date"] > as_of:
                continue
            ad = self.db.ads_by_id.get(d["ad_id"], {})
            sc = self.db.scopes_by_id.get(d["scope_id"], {})
            enriched = _copy_dict(d)
            enriched["ad_source"] = ad.get("ad_source")
            enriched["campaign_id"] = ad.get("campaign_id")
            enriched["brand"] = ad.get("brand")
            enriched["case_id"] = sc.get("case_id")
            enriched["region"] = sc.get("region")
            enriched["platform"] = sc.get("platform")
            enriched["channel"] = sc.get("channel")
            enriched["eligible"] = sc.get("eligible")

            matched = True
            for fk, fv in filters.items():
                if enriched.get(fk) != fv:
                    matched = False
                    break
            if matched:
                out.append(enriched)

        out.sort(key=lambda x: (x["delivery_date"], x["delivery_id"]))
        return out

    def _delivery_ids_for_target(
        self,
        ad_id: str | None = None,
        delivery_id: str | None = None,
        as_of: str | None = None,
    ) -> list[str]:
        if delivery_id is not None:
            d = self.db.deliveries_by_id.get(delivery_id)
            if d is None or (as_of is not None and d["delivery_date"] > as_of):
                return []
            return [delivery_id]
        if ad_id is not None:
            dels = [
                d["delivery_id"]
                for d in self.db.deliveries_by_ad.get(ad_id, [])
                if as_of is None or d["delivery_date"] <= as_of
            ]
            return sorted(dels)
        raise ValueError("Requires ad_id or delivery_id")

    def get_outcomes(
        self,
        as_of: str,
        ad_id: str | None = None,
        delivery_id: str | None = None,
        success_event: str | None = None,
        include_funnel: bool = False,
        include_operational_decoys: bool = False,
    ) -> list[dict[str, Any]]:
        """Retrieve outcome_reports strictly published on or before as_of."""
        dids = self._delivery_ids_for_target(ad_id=ad_id, delivery_id=delivery_id, as_of=as_of)
        out: list[dict[str, Any]] = []
        for did in dids:
            for r in self.db.outcomes_by_delivery.get(did, []):
                if r["reported_on"] > as_of:
                    continue
                if not include_funnel and r["stage"] != "outcome":
                    continue
                if success_event is not None and r["event"] != success_event and r["stage"] == "outcome":
                    continue
                mdef = (r.get("measurement_definition") or "").lower()
                is_op_decoy = "operational dashboard export" in mdef
                if is_op_decoy and not include_operational_decoys:
                    continue
                is_partial = (
                    "partial export" in mdef
                    or "final day is incomplete" in mdef
                    or "first six hours" in mdef
                )
                is_pending = (
                    r["count"] is None
                    or (r["settles_on"] is not None and r["settles_on"] > as_of)
                )
                item = _copy_dict(r)
                item["ad_id"] = self.db.deliveries_by_id[did]["ad_id"]
                item["is_operational_decoy"] = is_op_decoy
                item["is_partial_window"] = is_partial
                item["status"] = "pending" if is_pending else ("partial_window" if is_partial else "confirmed")
                out.append(item)
        out.sort(key=lambda x: (x["delivery_id"], x["reported_on"], x["report_id"]))
        return out

    def get_secondary(
        self,
        as_of: str,
        ad_id: str | None = None,
        delivery_id: str | None = None,
        metric: str | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve secondary_reports strictly published on or before as_of."""
        dids = self._delivery_ids_for_target(ad_id=ad_id, delivery_id=delivery_id, as_of=as_of)
        out: list[dict[str, Any]] = []
        as_of_dt = date.fromisoformat(as_of)
        for did in dids:
            d = self.db.deliveries_by_id[did]
            del_dt = date.fromisoformat(d["delivery_date"])
            for r in self.db.secondary_by_delivery.get(did, []):
                if r["reported_on"] > as_of:
                    continue
                if metric is not None and r["metric"] != metric:
                    continue
                win_end = del_dt + timedelta(days=int(r["window_days"]))
                window_mature = as_of_dt >= win_end
                is_pending = (
                    r["numerator"] is None
                    or r["denominator"] is None
                    or r["denominator"] <= 0
                    or (r["settles_on"] is not None and r["settles_on"] > as_of)
                )
                item = _copy_dict(r)
                item["ad_id"] = d["ad_id"]
                item["delivery_date"] = d["delivery_date"]
                item["window_ends_on"] = win_end.isoformat()
                item["window_mature"] = window_mature
                item["status"] = "pending" if is_pending else ("confirmed" if window_mature else "partial_window")
                item["rate_pct"] = (
                    round(100.0 * r["numerator"] / r["denominator"], 4)
                    if not is_pending
                    else None
                )
                out.append(item)
        out.sort(key=lambda x: (x["delivery_id"], x["metric"], x["reported_on"], x["report_id"]))
        return out

    def get_ab_test(
        self,
        ad_id: str | None = None,
        test_id: str | None = None,
        case_id: str | None = None,
        as_of: str | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve A/B comparison rows visible at as_of with arm/delivery metadata."""
        comp_ids: set[str] = set()
        if test_id is not None:
            comp_ids.add(test_id)
        elif ad_id is not None:
            for d in self.db.deliveries_by_ad.get(ad_id, []):
                for row in self.db.ab_tests_by_delivery.get(d["delivery_id"], []):
                    comp_ids.add(row["comparison_id"])
        elif case_id is not None:
            for sc in self.db.scopes_by_case.get(case_id, []):
                for d in self.db.deliveries_by_scope.get(sc["scope_id"], []):
                    if as_of is not None and d["delivery_date"] > as_of:
                        continue
                    for row in self.db.ab_tests_by_delivery.get(d["delivery_id"], []):
                        comp_ids.add(row["comparison_id"])
        else:
            raise ValueError("get_ab_test requires ad_id, test_id, or case_id")

        results: list[dict[str, Any]] = []
        for cid in sorted(comp_ids):
            rows = [
                r
                for r in self.db.ab_tests_by_id.get(cid, [])
                if as_of is None or r["reported_on"] <= as_of
            ]
            if not rows:
                continue
            enriched_rows: list[dict[str, Any]] = []
            for r in sorted(rows, key=lambda x: (x["arm_id"], x["delivery_id"])):
                d = self.db.deliveries_by_id.get(r["delivery_id"], {})
                ad = self.db.ads_by_id.get(d.get("ad_id", ""), {})
                sc = self.db.scopes_by_id.get(d.get("scope_id", ""), {})
                item = _copy_dict(r)
                item["ad_id"] = d.get("ad_id")
                item["scope_id"] = d.get("scope_id")
                item["delivery_date"] = d.get("delivery_date")
                item["spend_usd"] = d.get("spend_usd")
                item["impressions"] = d.get("impressions")
                item["clicks"] = d.get("clicks")
                item["ad_copy"] = ad.get("ad_copy")
                item["cta"] = ad.get("cta")
                item["media_path"] = ad.get("media_path")
                item["scope_language"] = sc.get("language")
                item["scope_audience"] = sc.get("audience")
                item["scope_region"] = sc.get("region")
                item["scope_platform"] = sc.get("platform")
                item["scope_channel"] = sc.get("channel")
                enriched_rows.append(item)
            results.append(
                {
                    "source_id": cid,
                    "comparison_id": cid,
                    "reported_on": max(r["reported_on"] for r in enriched_rows),
                    "rows": enriched_rows,
                }
            )
        return results

    def get_video_segments(
        self,
        delivery_id: str | None = None,
        ad_id: str | None = None,
        as_of: str | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve video segment engagement metrics visible at as_of."""
        dids = self._delivery_ids_for_target(ad_id=ad_id, delivery_id=delivery_id, as_of=as_of)
        out: list[dict[str, Any]] = []
        for did in dids:
            d = self.db.deliveries_by_id[did]
            for seg in self.db.video_segments_by_delivery.get(did, []):
                if as_of is not None and seg["reported_on"] > as_of:
                    continue
                item = _copy_dict(seg)
                item["ad_id"] = d["ad_id"]
                item["t_start_s"] = round(seg["segment_start_ms"] / 1000.0, 3)
                item["t_end_s"] = round(seg["segment_end_ms"] / 1000.0, 3)
                starts = seg["playbacks_at_start"]
                item["cta_rate_per_100"] = (
                    round(100.0 * (seg["cta_clicks"] or 0) / starts, 2)
                    if starts > 0 and seg["cta_clicks"] is not None
                    else None
                )
                out.append(item)
        out.sort(key=lambda x: (x["delivery_id"], x["segment_start_ms"], x["segment_end_ms"], x["segment_report_id"]))
        return out

    def get_peers(
        self,
        ad_id: str | None = None,
        campaign_id: str | None = None,
        as_of: str | None = None,
        target_audience: str | None = None,
        target_goal: str | None = None,
        target_window_days: int | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve peer ads (`ad_source == 'peer'`) and benchmark comparability checks."""
        if campaign_id is None and ad_id is not None:
            ref_ad = self.db.ads_by_id.get(ad_id)
            if ref_ad is None:
                return []
            campaign_id = ref_ad["campaign_id"]
        if campaign_id is None:
            raise ValueError("get_peers requires ad_id or campaign_id")

        brief = self.db.briefs.get(campaign_id, {})
        peers = [
            a
            for a in self.db.ads_by_campaign.get(campaign_id, [])
            if a["ad_source"] == "peer"
        ]
        out: list[dict[str, Any]] = []
        for peer in sorted(peers, key=lambda x: x["ad_id"]):
            deliveries = self.query_delivery(ad_id=peer["ad_id"], as_of=as_of)
            del_bundles: list[dict[str, Any]] = []
            for d in deliveries:
                did = d["delivery_id"]
                scope = self.db.scopes_by_id.get(d["scope_id"], {})
                outs = (
                    self.get_outcomes(as_of=as_of, delivery_id=did, include_funnel=True, include_operational_decoys=True)
                    if as_of is not None
                    else [dict(r) for r in self.db.outcomes_by_delivery.get(did, [])]
                )
                secs = (
                    self.get_secondary(as_of=as_of, delivery_id=did)
                    if as_of is not None
                    else [dict(r) for r in self.db.secondary_by_delivery.get(did, [])]
                )

                comparability = _check_peer_comparability(
                    peer_ad=peer,
                    peer_scope=scope,
                    peer_outcomes=outs,
                    peer_secondary=secs,
                    brief=brief,
                    target_audience=target_audience,
                    target_goal=target_goal,
                    target_window_days=target_window_days,
                )
                del_bundles.append(
                    {
                        "source_id": did,
                        "delivery": d,
                        "scope": _copy_dict(scope) if scope else None,
                        "outcomes": outs,
                        "secondary": secs,
                        "comparability": comparability,
                    }
                )
            out.append(
                {
                    "source_id": peer["ad_id"],
                    "ad": _copy_dict(peer),
                    "deliveries": del_bundles,
                }
            )
        return out


def _check_peer_comparability(
    peer_ad: dict[str, Any],
    peer_scope: dict[str, Any],
    peer_outcomes: list[dict[str, Any]],
    peer_secondary: list[dict[str, Any]],
    brief: dict[str, Any],
    target_audience: str | None,
    target_goal: str | None,
    target_window_days: int | None,
) -> dict[str, Any]:
    reasons: list[str] = []
    copy_low = (peer_ad.get("ad_copy") or "").lower()
    audience_peer = (peer_scope.get("audience") or "").lower()

    # Goal comparability: check whether peer only tracks funnel starts/clicks or bundles incentives/offers
    has_outcome_stage = any(o.get("stage") == "outcome" for o in peer_outcomes)
    if not has_outcome_stage:
        reasons.append("Peer reports only funnel/intermediate events, not client qualifying outcomes.")
    if any(w in copy_low for w in ("off", "discount", "code", "coupon", "free ", "grant", "bonus")):
        reasons.append("Peer copy bundles a promotional offer/discount that differs from the client baseline.")

    # Audience comparability
    if target_audience:
        t_tokens = {t for t in target_audience.lower().split() if len(t) > 3}
        p_tokens = {t for t in audience_peer.split() if len(t) > 3}
        if t_tokens and p_tokens and len(t_tokens & p_tokens) == 0:
            reasons.append(f"Audience mismatch: peer targeted '{peer_scope.get('audience')}' vs '{target_audience}'.")

    # Window comparability
    peer_windows = sorted({s.get("window_days") for s in peer_secondary if s.get("window_days") is not None})
    if target_window_days is not None and peer_windows and target_window_days not in peer_windows:
        reasons.append(f"Measurement window mismatch: peer {peer_windows}d vs client {target_window_days}d.")
    if any(o.get("is_partial_window") for o in peer_outcomes):
        reasons.append("Peer report uses a partial or incomplete reporting window.")

    return {
        "is_comparable": len(reasons) == 0,
        "reasons": reasons,
        "peer_audience": peer_scope.get("audience"),
        "peer_region": peer_scope.get("region"),
        "peer_windows_days": peer_windows,
        "campaign_title": brief.get("title", ""),
    }


_DEFAULT_TOOLBOX: ToolBox | None = None


def _get_default_toolbox() -> ToolBox:
    global _DEFAULT_TOOLBOX
    if _DEFAULT_TOOLBOX is None:
        _DEFAULT_TOOLBOX = ToolBox()
    return _DEFAULT_TOOLBOX


def get_request(case_id: str) -> dict[str, Any] | None:
    return _get_default_toolbox().get_request(case_id)


def get_brief(campaign_id: str) -> dict[str, Any] | None:
    return _get_default_toolbox().get_brief(campaign_id)


def get_scopes(case_id: str) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_scopes(case_id)


def get_ad_limits(ad_id: str, scope_id: str | None = None, as_of: str | None = None) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_ad_limits(ad_id=ad_id, scope_id=scope_id, as_of=as_of)


def query_delivery(
    scope_id: str | None = None,
    ad_id: str | None = None,
    filters: dict[str, Any] | None = None,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    return _get_default_toolbox().query_delivery(scope_id=scope_id, ad_id=ad_id, filters=filters, as_of=as_of)


def get_outcomes(
    as_of: str,
    ad_id: str | None = None,
    delivery_id: str | None = None,
    success_event: str | None = None,
    include_funnel: bool = False,
    include_operational_decoys: bool = False,
) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_outcomes(
        as_of=as_of,
        ad_id=ad_id,
        delivery_id=delivery_id,
        success_event=success_event,
        include_funnel=include_funnel,
        include_operational_decoys=include_operational_decoys,
    )


def get_secondary(
    as_of: str,
    ad_id: str | None = None,
    delivery_id: str | None = None,
    metric: str | None = None,
) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_secondary(as_of=as_of, ad_id=ad_id, delivery_id=delivery_id, metric=metric)


def get_ab_test(
    ad_id: str | None = None,
    test_id: str | None = None,
    case_id: str | None = None,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_ab_test(ad_id=ad_id, test_id=test_id, case_id=case_id, as_of=as_of)


def get_video_segments(
    delivery_id: str | None = None,
    ad_id: str | None = None,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_video_segments(delivery_id=delivery_id, ad_id=ad_id, as_of=as_of)


def get_peers(
    ad_id: str | None = None,
    campaign_id: str | None = None,
    as_of: str | None = None,
    target_audience: str | None = None,
    target_goal: str | None = None,
    target_window_days: int | None = None,
) -> list[dict[str, Any]]:
    return _get_default_toolbox().get_peers(
        ad_id=ad_id,
        campaign_id=campaign_id,
        as_of=as_of,
        target_audience=target_audience,
        target_goal=target_goal,
        target_window_days=target_window_days,
    )
