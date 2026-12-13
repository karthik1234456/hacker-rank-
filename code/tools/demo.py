"""Demo CLI printing the full deterministic evidence bundle for a case_id."""

from __future__ import annotations

import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from tools import (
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


def build_evidence_bundle(case_id: str) -> dict:
    req = get_request(case_id)
    if req is None:
        raise ValueError(f"Unknown case_id: {case_id}")
    as_of = req["as_of"]
    brief = get_brief(req["campaign_id"])
    scopes = get_scopes(case_id)

    deliveries = []
    seen_ads: set[str] = set()
    for sc in scopes:
        for d in query_delivery(scope_id=sc["scope_id"], as_of=as_of):
            did = d["delivery_id"]
            seen_ads.add(d["ad_id"])
            deliveries.append(
                {
                    "delivery": d,
                    "limits": get_ad_limits(d["ad_id"], scope_id=sc["scope_id"], as_of=as_of),
                    "outcomes": get_outcomes(as_of=as_of, delivery_id=did, include_funnel=True),
                    "secondary": get_secondary(as_of=as_of, delivery_id=did),
                    "video_segments": get_video_segments(delivery_id=did, as_of=as_of),
                }
            )

    ab_tests = get_ab_test(case_id=case_id, as_of=as_of)
    first_elig = next((s for s in scopes if s.get("eligible") == 1), None)
    peers = get_peers(
        campaign_id=req["campaign_id"],
        as_of=as_of,
        target_audience=first_elig["audience"] if first_elig else None,
    )
    return {
        "request": req,
        "brief": {k: v for k, v in (brief or {}).items() if k != "raw_markdown"},
        "scopes": scopes,
        "deliveries": deliveries,
        "ab_tests": ab_tests,
        "peers": peers,
    }


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    case_id = args[0] if args else "case_01"
    bundle = build_evidence_bundle(case_id)
    print(json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
