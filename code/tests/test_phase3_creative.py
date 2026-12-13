"""Phase 3 tests for lazy creative inspection, OpenCV video frame extraction, and clearance gates."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from analysis import build_candidate_evaluations, evaluate_candidates_and_allocate
from tools import ToolBox, describe_creative_frames, evaluate_creative_clearance, inspect_creative


def test_video_frame_extraction_and_timestamp_observations() -> None:
    tb = ToolBox()
    with tempfile.TemporaryDirectory() as tmpdir:
        data = inspect_creative(
            "ad_13",
            window=(3.0, 4.0),
            delivery_id="delivery_03",
            as_of="2026-06-05",
            toolbox=tb,
            frames_dir=Path(tmpdir),
        )
        assert data["ad_id"] == "ad_13"
        assert data["media_type"] == "video"
        assert len(data["copy_lines"]) >= 1
        assert len(data["segment_engagement"]) >= 4
        assert any(s["segment_report_id"] == "video-segment_02" for s in data["segment_engagement"])
        assert len(data["frames"]) >= 2
        for fr in data["frames"]:
            assert fr["t_seconds"] is not None
            assert 2.9 <= fr["t_seconds"] <= 4.1
            assert Path(fr["path"]).exists()

        desc = describe_creative_frames(data)
        assert any(o.get("t_seconds") is not None for o in desc["observations"])
        assert "Order ahead" in desc["summary"] or "pickup-time" in desc["summary"]


def test_image_creative_inspection_and_storefront_crop_gate() -> None:
    tb = ToolBox()
    img_data = inspect_creative("ad_71", toolbox=tb)
    assert img_data["media_type"] == "image"
    assert len(img_data["frames"]) == 1
    assert Path(img_data["frames"][0]["path"]).exists()

    img_desc = describe_creative_frames(img_data)
    assert "Sambhajinagar" in img_desc["summary"] or "76%" in img_desc["summary"]

    # case_638 allows top 76% crop -> clears ad_188; case_639 requires full image -> blocks ad_188
    for cid, exp_ads in (("case_638", ["ad_188"]), ("case_639", [])):
        req = tb.get_request(cid)
        assert req is not None
        cands = build_candidate_evaluations(tb, req)
        for c in cands:
            vsegs = tb.get_video_segments(delivery_id=c["deliveries"][0]["delivery_id"], as_of=req["as_of"])
            cleared, reasons, _ = evaluate_creative_clearance(req, c["ad"], c["active_limit"], vsegs)
            c["creative_cleared"] = cleared
            c["creative_block_reasons"] = reasons
        allocs, _, _, _ = evaluate_candidates_and_allocate(req, cands)
        assert [a["ad_variant_id"] for a in allocs] == exp_ads


def test_video_window_and_visual_gates_sample() -> None:
    tb = ToolBox()
    expected = {
        "case_71": ["ad_200"],
        "case_192": ["ad_201"],
        "case_78": ["ad_219"],
        "case_588": ["ad_218"],
        "case_103": ["ad_55"],
        "case_75": ["ad_54"],
        "case_162": ["ad_75"],
        "case_625": ["ad_76"],
        "case_188": ["ad_34"],
        "case_303": ["ad_33"],
        "case_249": ["ad_192"],
        "case_394": ["ad_193"],
        "case_388": ["ad_216"],
        "case_455": ["ad_217"],
        "case_516": ["ad_11"],
        "case_132": ["ad_09"],
    }
    for cid, exp_ads in expected.items():
        req = tb.get_request(cid)
        assert req is not None
        cands = build_candidate_evaluations(tb, req)
        for c in cands:
            vsegs = [
                s
                for d in c["deliveries"]
                for s in tb.get_video_segments(delivery_id=d["delivery_id"], as_of=req["as_of"])
            ]
            cleared, reasons, _ = evaluate_creative_clearance(req, c["ad"], c["active_limit"], vsegs)
            c["creative_cleared"] = cleared
            c["creative_block_reasons"] = reasons
        allocs, _, _, _ = evaluate_candidates_and_allocate(req, cands)
        assert [a["ad_variant_id"] for a in allocs] == exp_ads, cid
