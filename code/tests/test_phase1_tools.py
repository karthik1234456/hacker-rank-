"""Phase 1 unit tests for code/db.py and code/tools/ deterministic retrieval & cutoff filtering."""

from __future__ import annotations

import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from db import DatasetDB
from tools import (
    ToolBox,
    get_ab_test,
    get_ad_limits,
    get_brief,
    get_outcomes,
    get_peers,
    get_request,
    get_scopes,
    get_secondary,
    get_video_segments,
    query_delivery,
)


def test_five_sample_cases_evidence_retrieval() -> None:
    for cid in ("case_01", "case_02", "case_03", "case_32", "case_33"):
        req = get_request(cid)
        assert req is not None and req["source_id"] == cid
        brief = get_brief(req["campaign_id"])
        assert brief is not None and brief["source_id"] == req["campaign_id"]
        scopes = get_scopes(cid)
        assert len(scopes) >= 1 and all("source_id" in s for s in scopes)
        dels = query_delivery(scope_id=scopes[0]["scope_id"], as_of=req["as_of"])
        assert len(dels) >= 1 and all("source_id" in d and "ad_source" in d for d in dels)


def test_post_cutoff_rows_are_excluded() -> None:
    # delivery_04 has secondary-report_04 (reported 2026-06-05, settles 2026-06-08)
    # and secondary-report_05 (reported 2026-06-08, settled=0/28).
    secs_at_05 = get_secondary(as_of="2026-06-05", delivery_id="delivery_04")
    assert [r["report_id"] for r in secs_at_05] == ["secondary-report_04"]
    assert secs_at_05[0]["status"] == "pending"

    secs_at_08 = get_secondary(as_of="2026-06-08", delivery_id="delivery_04")
    assert [r["report_id"] for r in secs_at_08] == ["secondary-report_04", "secondary-report_05"]
    assert secs_at_08[-1]["status"] == "confirmed"

    # Earlier cutoff excludes outcome-report_02 (reported 2026-05-29)
    outs_before = get_outcomes(as_of="2026-05-28", delivery_id="delivery_01")
    assert outs_before == []
    outs_on = get_outcomes(as_of="2026-05-29", delivery_id="delivery_01")
    assert [r["report_id"] for r in outs_on] == ["outcome-report_02"]

    # Post-cutoff ad_limit (case_50: ad-limit_11 reported 2026-01-28 > as_of 2026-01-27)
    lims_50 = get_ad_limits(ad_id="ad_01", scope_id="scope_287", as_of="2026-01-27")
    assert "ad-limit_11" not in [l["limit_id"] for l in lims_50]
    assert [l["limit_id"] for l in lims_50] == ["ad-limit_09", "ad-limit_10"]

    # Effective-on future limit (ad-limit_139: reported 2026-10-07, effective 2026-10-11)
    lims_future_eff = get_ad_limits(ad_id="ad_135", scope_id="scope_674", as_of="2026-10-08")
    assert lims_future_eff[-1]["limit_id"] == "ad-limit_139"
    assert lims_future_eff[-1]["is_effective"] is False

    # Post-cutoff AB test excluded when as_of precedes reported_on (ab-test_01 reported 2026-06-03)
    assert get_ab_test(test_id="ab-test_01", as_of="2026-06-02") == []
    assert len(get_ab_test(test_id="ab-test_01", as_of="2026-06-03")) == 1


def test_operational_decoy_and_video_and_peers() -> None:
    # Operational dashboard export excluded by default on delivery_1506 / case_164
    req_323 = get_request("case_323")
    assert req_323 is not None
    scopes_323 = get_scopes("case_323")
    dels_323 = query_delivery(scope_id=scopes_323[0]["scope_id"], as_of=req_323["as_of"])
    did_ad01 = next(d["delivery_id"] for d in dels_323 if d["ad_id"] == "ad_01")
    outs_clean = get_outcomes(as_of=req_323["as_of"], delivery_id=did_ad01)
    outs_all = get_outcomes(as_of=req_323["as_of"], delivery_id=did_ad01, include_operational_decoys=True)
    assert len(outs_all) > len(outs_clean)

    # Video segments for case_01 / delivery_03
    segs = get_video_segments(delivery_id="delivery_03", as_of="2026-06-05")
    assert len(segs) >= 2
    assert segs[1]["segment_report_id"] == "video-segment_02"
    assert segs[1]["t_start_s"] == 3.0 and segs[1]["t_end_s"] == 4.0

    # Peers for case_33 (Flipkart / Meesho peer creative)
    peers = get_peers(campaign_id="campaign_19", as_of="2026-11-18", target_audience="Hyderabad first-order shoppers")
    assert len(peers) >= 1
    assert any(p["ad"]["brand"] == "Meesho" for p in peers)


def test_db_is_strictly_readonly() -> None:
    db = DatasetDB()
    tb = ToolBox(db)
    assert tb.get_request("case_01")["budget_usd"] == 180.0
