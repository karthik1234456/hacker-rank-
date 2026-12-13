"""Resumable, batched batch runner with Gemini multimodal + default/strong model routing, verify/repair, and CSV export."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignOrchestrator, LLMClient  # noqa: E402
from agent.orchestrator import BATCH_RESPONSE_SCHEMA, BATCH_SYSTEM_PROMPT  # noqa: E402
from config import load_gemini_config  # noqa: E402
from db import DatasetDB  # noqa: E402
from llm.gemini_client import GeminiClient, redact_secrets  # noqa: E402
from tools import ToolBox, describe_creative_frames, inspect_creative  # noqa: E402
from verify import verify_case_plan  # noqa: E402

LOGGER = logging.getLogger("campaign_agent.run")

OUTPUT_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]


def _format_scalar_money(val: float | int) -> int | float:
    return int(round(val)) if abs(float(val) - round(float(val))) < 1e-9 else round(float(val), 2)


def plan_to_csv_row(plan: dict[str, Any]) -> dict[str, Any]:
    """Serialize a verified plan dict to a single-line compact CSV row."""
    return {
        "case_id": plan["case_id"],
        "allocations_json": json.dumps(plan["allocations"], ensure_ascii=False, separators=(",", ":")),
        "unallocated_budget_usd": _format_scalar_money(plan["unallocated_budget_usd"]),
        "decision_metrics_json": json.dumps(plan["decision_metrics"], ensure_ascii=False, separators=(",", ":")),
        "creative_recommendations_json": json.dumps(plan["creative_recommendations"], ensure_ascii=False, separators=(",", ":")),
        "comparisons_json": json.dumps(plan["comparisons"], ensure_ascii=False, separators=(",", ":")),
        "evidence_refs_json": json.dumps(plan["evidence_refs"], ensure_ascii=False, separators=(",", ":")),
        "rationale": " ".join(str(plan["rationale"]).split()),
    }


def write_output_csv(plans: list[dict[str, Any]], output_path: Path) -> None:
    """Write plans to UTF-8 LF output.csv using exact header order."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for plan in plans:
            writer.writerow(plan_to_csv_row(plan))


def _resolve_repo_path(path_arg: str) -> Path:
    p = Path(path_arg)
    if p.is_absolute():
        return p
    if (REPO_ROOT / p).exists() or not Path.cwd().samefile(CODE_DIR):
        return REPO_ROOT / p
    return CODE_DIR / p


def _request_type_label(trace_record: dict[str, Any]) -> str:
    for step in trace_record.get("steps", []):
        if step.get("step") == "classify_request":
            cls = step["output"]
            tags: list[str] = [cls["objective"]]
            if cls.get("has_ab_tests"):
                tags.append("ab")
            if cls.get("needs_proposed_test"):
                tags.append("test")
            if cls.get("has_video_segments"):
                tags.append("video")
            if cls.get("needs_peer_benchmark"):
                tags.append("peer")
            if cls.get("needs_new_creative_brief"):
                tags.append("brief")
            return "+".join(tags)
    return "unknown"


def _build_llm_client(
    mode: str,
    provider: str,
    model: str | None,
    complex_model: str | None,
    usage_path: Path,
    use_cache: bool,
    rpm_limit: int | None,
    batch_size: int | None,
    strong_batch_size: int | None,
    timeout_sec: float | None,
    enable_multimodal: bool,
) -> Any:
    """Instantiate GeminiClient by default (for Gemini/auto), or LLMClient for other providers."""
    if mode != "deterministic" and provider in ("auto", "gemini"):
        cfg = load_gemini_config(
            default_model=model,
            strong_model=complex_model,
            rpm_limit=rpm_limit,
            batch_size=batch_size,
            strong_batch_size=strong_batch_size,
            timeout_sec=timeout_sec,
            usage_path=usage_path,
            use_cache=use_cache,
            enable_multimodal=enable_multimodal,
        )
        gclient = GeminiClient(config=cfg, mode=mode, use_cache=use_cache)
        if gclient.enabled or provider == "gemini":
            if not gclient.enabled:
                LOGGER.warning("GEMINI_API_KEY not found in environment; running on deterministic path.")
            return gclient

    return LLMClient(
        mode=mode,
        provider=provider,
        model=model,
        complex_model=complex_model,
        usage_path=usage_path,
        use_cache=use_cache,
        rpm_limit=rpm_limit,
        enable_multimodal=enable_multimodal,
    )


def _chunked(items: list[Any], size: int) -> list[list[Any]]:
    step = max(1, int(size))
    return [items[i : i + step] for i in range(0, len(items), step)]


def run_batch(
    input_csv: str = "marketing_requests.csv",
    output_csv: str = "output.csv",
    mode: str = "auto",
    provider: str = "auto",
    model: str | None = None,
    complex_model: str | None = None,
    limit: int | None = None,
    cases: list[str] | None = None,
    workers: int = 4,
    resume: bool = False,
    retry_fallbacks: bool = False,
    fresh: bool = False,
    use_cache: bool = True,
    rpm_limit: int | None = None,
    batch_size: int | None = None,
    strong_batch_size: int | None = None,
    timeout_sec: float | None = None,
    enable_multimodal: bool = True,
    traces_dir: Path | None = None,
    usage_path: Path | None = None,
    failed_path: Path | None = None,
    print_table: bool = False,
    llm_client_override: Any | None = None,
) -> dict[str, Any]:
    """Execute batch campaign planning across CSV requests with concurrency, batching, resume, and verification."""
    db = DatasetDB()
    toolbox = ToolBox(db)

    t_dir = traces_dir if traces_dir is not None else (CODE_DIR / "runs" / "traces")
    u_path = usage_path if usage_path is not None else (CODE_DIR / "runs" / "usage.jsonl")
    f_path = failed_path if failed_path is not None else (CODE_DIR / "runs" / "failed.json")

    if fresh:
        if t_dir.exists():
            for p in t_dir.glob("*.json"):
                p.unlink()
        if u_path.exists():
            u_path.unlink()
        if f_path.exists():
            f_path.unlink()

    requests = db.load_requests_csv(input_csv)
    if cases:
        case_set = set(cases)
        requests = [r for r in requests if r["case_id"] in case_set]
    if limit is not None:
        requests = requests[:limit]

    llm_client = (
        llm_client_override
        if llm_client_override is not None
        else _build_llm_client(
            mode=mode,
            provider=provider,
            model=model,
            complex_model=complex_model,
            usage_path=u_path,
            use_cache=use_cache,
            rpm_limit=rpm_limit,
            batch_size=batch_size,
            strong_batch_size=strong_batch_size,
            timeout_sec=timeout_sec,
            enable_multimodal=enable_multimodal,
        )
    )

    orchestrator = CampaignOrchestrator(
        toolbox=toolbox,
        llm_client=llm_client,
        traces_dir=t_dir,
        save_traces=True,
    )

    results_by_cid: dict[str, dict[str, Any]] = {}
    failures: list[dict[str, Any]] = []
    pending_reqs: list[dict[str, Any]] = []
    prior_vision_steps_by_ad: dict[str, dict[str, Any]] = {}
    resumed_count = 0

    for req in requests:
        cid = req["case_id"]
        trace_file = t_dir / f"{cid}.json"
        loaded = False
        if resume and trace_file.exists():
            try:
                cached_trace = json.loads(trace_file.read_text(encoding="utf-8"))
                ver_ok = bool((cached_trace.get("verification") or {}).get("passed"))
                should_retry_fb = bool(retry_fallbacks and cached_trace.get("llm_fallback"))
                if ver_ok and not should_retry_fb:
                    results_by_cid[cid] = cached_trace
                    resumed_count += 1
                    loaded = True
                elif should_retry_fb:
                    for st in cached_trace.get("steps", []):
                        if isinstance(st, dict) and st.get("tool") == "gemini_multimodal_inspect":
                            aid = (st.get("args") or {}).get("ad_id")
                            if isinstance(aid, str) and aid not in prior_vision_steps_by_ad:
                                prior_vision_steps_by_ad[aid] = st
            except Exception:
                loaded = False
        if not loaded:
            pending_reqs.append(req)

    if pending_reqs:
        if not getattr(llm_client, "enabled", False):
            # Deterministic fast path (parallel or sequential)
            def _solve_det(req: dict[str, Any]) -> tuple[str, dict[str, Any]]:
                cid = req["case_id"]
                return cid, orchestrator.solve_case(cid, verifier_fn=verify_case_plan)

            if workers <= 1:
                for req in pending_reqs:
                    cid, tr = _solve_det(req)
                    results_by_cid[cid] = tr
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = {pool.submit(_solve_det, req): req["case_id"] for req in pending_reqs}
                    for fut in as_completed(futs):
                        cid = futs[fut]
                        try:
                            _, tr = fut.result()
                            results_by_cid[cid] = tr
                        except Exception as exc:
                            failures.append({"case_id": cid, "error": redact_secrets(str(exc))})
        else:
            # Stage 1: Prepare deterministic evidence & routing flags for all pending cases
            ctxs: list[dict[str, Any]] = [orchestrator.prepare_case_context(req["case_id"]) for req in pending_reqs]

            # Stage 2: Deduplicated multimodal inspection across unique visual assets (strong_model)
            if getattr(llm_client, "enable_multimodal", False):
                unique_specs: dict[str, tuple[tuple[float, float] | None, str | None, str, str]] = {}
                for ctx in ctxs:
                    for aid, win, deliv_id in ctx["multimodal_ad_specs"]:
                        if aid not in unique_specs:
                            unique_specs[aid] = (win, deliv_id, ctx["as_of"], ctx["request"]["question"])
                vision_cache: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
                if unique_specs:
                    def _inspect_one(aid: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
                        win, deliv_id, as_of_v, q_v = unique_specs[aid]
                        if retry_fallbacks and aid in prior_vision_steps_by_ad:
                            prev_st = prior_vision_steps_by_ad[aid]
                            cinfo = inspect_creative(
                                aid,
                                window=win,
                                delivery_id=deliv_id,
                                as_of=as_of_v,
                                toolbox=toolbox,
                                extract_frames=False,
                                cover_all_segments=True,
                            )
                            cdesc = {
                                "mode": "gemini_multimodal",
                                "model": (prev_st.get("args") or {}).get("model"),
                                "from_cache": True,
                                "frames_inspected": prev_st.get("frames_inspected", []),
                                "observations": prev_st.get("observations", []),
                                "summary": prev_st.get("summary", ""),
                            }
                            return aid, cinfo, cdesc
                        cinfo = inspect_creative(
                            aid,
                            window=win,
                            delivery_id=deliv_id,
                            as_of=as_of_v,
                            toolbox=toolbox,
                            extract_frames=True,
                            cover_all_segments=True,
                        )
                        cdesc = describe_creative_frames(
                            cinfo,
                            question=q_v,
                            gemini_client=llm_client,
                            ad_meta=toolbox.db.ads_by_id.get(aid),
                        )
                        return aid, cinfo, cdesc

                    for idx_mm, aid in enumerate(sorted(unique_specs.keys()), 1):
                        aid_res, cinfo_res, cdesc_res = _inspect_one(aid)
                        vision_cache[aid_res] = (cinfo_res, cdesc_res)
                        LOGGER.info("Multimodal %d/%d (%s): mode=%s", idx_mm, len(unique_specs), aid_res, cdesc_res.get("mode"))

                    for ctx in ctxs:
                        for aid, _, _ in ctx["multimodal_ad_specs"]:
                            if aid in vision_cache:
                                ci, cd = vision_cache[aid]
                                orchestrator.attach_multimodal_observation(ctx, aid, ci, cd)

            # Stage 3: Batched drafting (default_model for routine, strong_model for ambiguous/multimodal)
            cfg = getattr(llm_client, "config", load_gemini_config())
            routine_batch_sz = batch_size if batch_size is not None else cfg.batch_size
            strong_batch_sz = strong_batch_size if strong_batch_size is not None else cfg.strong_batch_size
            if retry_fallbacks:
                routine_batch_sz = min(5, routine_batch_sz)
                strong_batch_sz = min(5, strong_batch_sz)

            routine_ctxs = [c for c in ctxs if not c["is_ambiguous"]]
            ambig_ctxs = [c for c in ctxs if c["is_ambiguous"]]
            batches: list[tuple[bool, list[dict[str, Any]]]] = []
            for ch in _chunked(routine_ctxs, routine_batch_sz):
                batches.append((False, ch))
            for ch in _chunked(ambig_ctxs, strong_batch_sz):
                batches.append((True, ch))

            def _run_batch_chunk(is_ambig: bool, chunk: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
                cids = [c["case_id"] for c in chunk]
                batch_payload = orchestrator.build_batch_payload(chunk)
                draft_by_cid: dict[str, dict[str, Any]] = {}
                batch_err: str | None = None
                model_used: str | None = llm_client.select_model(is_complex=is_ambig)
                from_cache = False

                try:
                    if hasattr(llm_client, "generate_batch_json"):
                        try:
                            resp = llm_client.generate_batch_json(
                                BATCH_SYSTEM_PROMPT,
                                batch_payload,
                                case_ids=cids,
                                is_complex=is_ambig,
                                call_kind="batch_synthesis",
                                response_json_schema=BATCH_RESPONSE_SCHEMA,
                            )
                        except TypeError:
                            resp = llm_client.generate_batch_json(
                                BATCH_SYSTEM_PROMPT,
                                batch_payload,
                                case_ids=cids,
                                is_complex=is_ambig,
                                call_kind="batch_synthesis",
                            )
                    else:
                        resp = llm_client.generate_json(
                            BATCH_SYSTEM_PROMPT,
                            json.dumps(batch_payload, ensure_ascii=False, separators=(",", ":")),
                            case_id=f"batch:{cids[0]}..{cids[-1]}({len(cids)})",
                            call_kind="batch_synthesis",
                            is_complex=is_ambig,
                        )
                    model_used = resp.model
                    from_cache = resp.from_cache
                    res_list = (resp.parsed or {}).get("results", [])
                    if isinstance(res_list, list):
                        for item in res_list:
                            if isinstance(item, dict) and isinstance(item.get("case_id"), str):
                                draft_by_cid[item["case_id"]] = item
                except Exception as exc:
                    batch_err = redact_secrets(str(exc))
                    LOGGER.warning("Batch LLM call failed (%s), falling back cleanly: %s", cids[0], batch_err[:180])

                finished: list[tuple[str, dict[str, Any]]] = []
                for c in chunk:
                    cid = c["case_id"]
                    draft = draft_by_cid.get(cid)
                    fb_reason = None
                    if draft is None:
                        fb_reason = batch_err or f"case_omitted_from_batch_response:{cid}"
                    tr = orchestrator.finalize_with_llm_draft(
                        ctx=c,
                        raw_draft=draft,
                        verifier_fn=verify_case_plan,
                        fallback_reason=fb_reason,
                        llm_model_used=model_used,
                        llm_from_cache=from_cache,
                    )
                    finished.append((cid, tr))
                return finished

            for idx_b, (is_a, ch) in enumerate(batches, 1):
                finished_chunk = _run_batch_chunk(is_a, ch)
                for cid, tr in finished_chunk:
                    results_by_cid[cid] = tr
                LOGGER.info(
                    "Batch %d/%d (%s, %d cases): used=%d rep=%d fb=%d",
                    idx_b,
                    len(batches),
                    "strong" if is_a else "default",
                    len(finished_chunk),
                    sum(1 for _, tr in finished_chunk if tr.get("llm_used")),
                    sum(1 for _, tr in finished_chunk if tr.get("auto_repaired")),
                    sum(1 for _, tr in finished_chunk if tr.get("llm_fallback")),
                )

    ordered_plans: list[dict[str, Any]] = []
    summary_rows: list[dict[str, Any]] = []
    auto_repaired_count = 0
    fallback_count = 0
    llm_used_count = 0
    multimodal_count = 0
    verifier_initial_failed_count = 0

    for req in requests:
        cid = req["case_id"]
        tr = results_by_cid.get(cid)
        if tr is None:
            continue
        if tr.get("llm_used"):
            llm_used_count += 1
        if tr.get("multimodal_used"):
            multimodal_count += 1
        if tr.get("verifier_initial_passed") is False:
            verifier_initial_failed_count += 1
        if tr.get("auto_repaired"):
            auto_repaired_count += 1
        if tr.get("llm_fallback") or tr.get("fell_back_conservative"):
            fallback_count += 1
        ver = tr.get("verification") or {}
        if not ver.get("passed", False):
            failures.append({"case_id": cid, "errors": ver.get("errors", [])})
        plan = tr["final_plan"]
        ordered_plans.append(plan)
        alloc_tot = sum(float(a["allocation_usd"]) for a in plan["allocations"])
        summary_rows.append(
            {
                "case_id": cid,
                "request_type": _request_type_label(tr),
                "verifier_status": "PASS" if ver.get("passed") else "FAIL",
                "allocation_total": _format_scalar_money(alloc_tot),
                "unallocated": _format_scalar_money(plan["unallocated_budget_usd"]),
            }
        )

    out_path = _resolve_repo_path(output_csv)
    write_output_csv(ordered_plans, out_path)

    if not u_path.exists():
        u_path.parent.mkdir(parents=True, exist_ok=True)
        u_path.write_text("", encoding="utf-8", newline="\n")

    f_path.parent.mkdir(parents=True, exist_ok=True)
    f_path.write_text(json.dumps(failures, indent=2, ensure_ascii=False), encoding="utf-8")

    if print_table:
        print(f"{'case_id':<10} | {'request_type':<34} | {'verifier':<8} | {'alloc_usd':>9} | {'unalloc_usd':>11}")
        print("-" * 84)
        for row in summary_rows:
            print(
                f"{row['case_id']:<10} | {row['request_type']:<34} | {row['verifier_status']:<8} | "
                f"{str(row['allocation_total']):>9} | {str(row['unallocated']):>11}"
            )

    return {
        "total_requests": len(requests),
        "written_rows": len(ordered_plans),
        "resumed_count": resumed_count,
        "llm_used_count": llm_used_count,
        "multimodal_count": multimodal_count,
        "verifier_initial_failed": verifier_initial_failed_count,
        "verifier_passed": sum(1 for r in summary_rows if r["verifier_status"] == "PASS"),
        "auto_repaired": auto_repaired_count,
        "fallback_count": fallback_count,
        "failures": failures,
        "output_path": str(out_path),
        "traces_dir": str(t_dir),
        "usage_path": str(u_path),
        "failed_path": str(f_path),
        "provider": llm_client.provider,
        "model": llm_client.model,
        "complex_model": llm_client.complex_model,
        "summary_rows": summary_rows,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Batch runner for Campaign Budget Agent.")
    p.add_argument("--input", default="marketing_requests.csv", help="Input CSV filename under dataset/ or explicit path.")
    p.add_argument("--sample", action="store_true", help="Shortcut to run sample_marketing_requests.csv.")
    p.add_argument("--output", default="output.csv", help="Output CSV destination path.")
    p.add_argument("--mode", choices=("auto", "llm", "deterministic"), default="auto")
    p.add_argument("--provider", choices=("auto", "gemini", "openai", "anthropic", "none"), default="auto")
    p.add_argument("--model", default=None, help="Default routine model override (e.g. gemini-3.5-flash-lite).")
    p.add_argument("--complex-model", default=None, help="Stronger multimodal/ambiguous model override (e.g. gemini-3.5-flash).")
    p.add_argument("--rpm", type=int, default=None, help="Requests-per-minute throttle limit for API calls.")
    p.add_argument("--batch-size", type=int, default=None, help="Cases per batched prompt for routine model.")
    p.add_argument("--strong-batch-size", type=int, default=None, help="Cases per batched prompt for strong model.")
    p.add_argument("--timeout", type=float, default=None, help="Per-request HTTP timeout in seconds.")
    p.add_argument("--no-multimodal", action="store_true", help="Disable multimodal image/video frame LLM inspection.")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--cases", default=None, help="Comma-separated case_ids to run.")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--resume", action="store_true", help="Skip cases with passing traces already saved.")
    p.add_argument("--retry-fallbacks", action="store_true", help="With --resume, re-run only cases that previously fell back.")
    p.add_argument("--fresh", action="store_true", help="Clear traces, usage.jsonl, and failed.json before running.")
    p.add_argument("--no-cache", action="store_true", help="Disable LLM disk prompt cache.")
    p.add_argument("--table", action="store_true", help="Print per-case summary table.")
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    input_csv = "sample_marketing_requests.csv" if args.sample else args.input
    case_list = [c.strip() for c in args.cases.split(",") if c.strip()] if args.cases else None
    summary = run_batch(
        input_csv=input_csv,
        output_csv=args.output,
        mode=args.mode,
        provider=args.provider,
        model=args.model,
        complex_model=args.complex_model,
        limit=args.limit,
        cases=case_list,
        workers=args.workers,
        resume=args.resume,
        retry_fallbacks=args.retry_fallbacks,
        fresh=args.fresh,
        use_cache=not args.no_cache,
        rpm_limit=args.rpm,
        batch_size=args.batch_size,
        strong_batch_size=args.strong_batch_size,
        timeout_sec=args.timeout,
        enable_multimodal=not args.no_multimodal,
        print_table=args.table,
    )
    print(
        f"Completed {summary['written_rows']}/{summary['total_requests']} rows -> {summary['output_path']} | "
        f"resumed={summary['resumed_count']} | llm_used={summary['llm_used_count']} | "
        f"multimodal={summary['multimodal_count']} | initial_verify_fail={summary['verifier_initial_failed']} | "
        f"repaired={summary['auto_repaired']} | fallback={summary['fallback_count']} | "
        f"verified={summary['verifier_passed']}/{summary['total_requests']} | "
        f"failures={len(summary['failures'])} | provider={summary['provider']}"
    )
    return 1 if summary["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
