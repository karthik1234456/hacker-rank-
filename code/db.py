"""Read-only SQLite, CSV, and campaign-brief data access layer."""

from __future__ import annotations

import csv
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

DEFAULT_DATASET_DIR = Path(__file__).resolve().parent.parent / "dataset"


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    return float(val)


def _to_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    return int(val)


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite database strictly in read-only URI mode."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


class DatasetDB:
    """Read-only indexed store across all challenge SQLite tables, briefs, and CSVs."""

    def __init__(self, dataset_dir: Path | str | None = None) -> None:
        self.dataset_dir = Path(dataset_dir) if dataset_dir is not None else DEFAULT_DATASET_DIR
        self.briefs: dict[str, dict[str, Any]] = {}
        self.requests_by_case: dict[str, dict[str, Any]] = {}
        self.sample_case_ids: list[str] = []
        self.scored_case_ids: list[str] = []

        self.scopes_by_id: dict[str, dict[str, Any]] = {}
        self.scopes_by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self.ads_by_id: dict[str, dict[str, Any]] = {}
        self.ads_by_campaign: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self.deliveries_by_id: dict[str, dict[str, Any]] = {}
        self.deliveries_by_scope: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.deliveries_by_ad: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self.limits_by_id: dict[str, dict[str, Any]] = {}
        self.limits_by_ad: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.limits_by_scope_ad: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

        self.outcomes_by_id: dict[str, dict[str, Any]] = {}
        self.outcomes_by_delivery: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self.secondary_by_id: dict[str, dict[str, Any]] = {}
        self.secondary_by_delivery: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self.ab_tests_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.ab_tests_by_delivery: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self.video_segments_by_id: dict[str, dict[str, Any]] = {}
        self.video_segments_by_delivery: dict[str, list[dict[str, Any]]] = defaultdict(list)

        self._load_all()

    def _query_all(self, filename: str, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        db_path = self.dataset_dir / filename
        with closing(connect_readonly(db_path)) as con:
            return [dict(row) for row in con.execute(sql, params).fetchall()]

    def _load_all(self) -> None:
        self._load_briefs()
        self._load_requests("sample_marketing_requests.csv", is_sample=True)
        self._load_requests("marketing_requests.csv", is_sample=False)
        self._load_scopes()
        self._load_ads()
        self._load_deliveries()
        self._load_limits()
        self._load_outcomes()
        self._load_secondary()
        self._load_ab_tests()
        self._load_video_segments()

    def _load_briefs(self) -> None:
        brief_dir = self.dataset_dir / "campaign_briefs"
        for path in sorted(brief_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            cid_m = re.search(r"Campaign ID\*\*\s+`(campaign_\d+)`", text)
            if not cid_m:
                continue
            cid = cid_m.group(1)
            lines = text.splitlines()
            title = lines[0].lstrip("# ").strip() if lines else cid
            about_m = re.search(r"## What the campaign is about\s+(.+?)(?=\n## |\Z)", text, re.S)
            pm_m = re.search(r"\*\*Primary metric\*\*\s+(.+)", text)
            qo_m = re.search(r"\*\*Qualifying outcome\*\*\s+(.+)", text)
            tot_m = re.search(r"\*\*Total budget\*\*\s+USD\s+([0-9]+(?:\.[0-9]+)?)", text)
            test_m = re.search(r"\*\*Testing allowance\*\*[^0-9]*([0-9]+(?:\.[0-9]+)?)", text)
            dl_m = re.search(r"\*\*Decision deadline\*\*\s+(.+)", text)
            self.briefs[cid] = {
                "source_id": cid,
                "campaign_id": cid,
                "filename": path.name,
                "title": title,
                "about": " ".join(about_m.group(1).split()) if about_m else "",
                "primary_metric_text": pm_m.group(1).strip() if pm_m else "",
                "qualifying_outcome_text": qo_m.group(1).strip() if qo_m else "",
                "total_budget_usd": float(tot_m.group(1)) if tot_m else None,
                "testing_allowance_usd": float(test_m.group(1)) if test_m else None,
                "decision_deadline_text": dl_m.group(1).strip() if dl_m else "",
                "raw_markdown": text,
            }

    def _load_requests(self, filename: str, is_sample: bool) -> None:
        path = self.dataset_dir / filename
        if not path.exists():
            return
        with path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                rec = {
                    "source_id": row["case_id"],
                    "case_id": row["case_id"],
                    "campaign_id": row["campaign_id"],
                    "question": row["question"],
                    "as_of": row["as_of"],
                    "decision_deadline": row["decision_deadline"],
                    "budget_usd": float(row["budget_usd"]),
                    "objective": row["objective"],
                    "success_event": row["success_event"],
                    "outcome_value_usd": _to_float(row.get("outcome_value_usd")),
                    "incentive_cost_usd": _to_float(row.get("incentive_cost_usd")),
                    "secondary_metric": row["secondary_metric"],
                    "secondary_operator": row["secondary_operator"],
                    "secondary_limit_pct": float(row["secondary_limit_pct"]),
                    "is_sample": is_sample,
                }
                self.requests_by_case[rec["case_id"]] = rec
                if is_sample:
                    self.sample_case_ids.append(rec["case_id"])
                else:
                    self.scored_case_ids.append(rec["case_id"])

    def load_requests_csv(self, csv_path: Path | str) -> list[dict[str, Any]]:
        """Load requests from an explicit CSV path or dataset filename."""
        candidate = Path(csv_path)
        path = candidate if candidate.is_absolute() or candidate.exists() else (self.dataset_dir / csv_path)
        out: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                out.append(
                    {
                        "source_id": row["case_id"],
                        "case_id": row["case_id"],
                        "campaign_id": row["campaign_id"],
                        "question": row["question"],
                        "as_of": row["as_of"],
                        "decision_deadline": row["decision_deadline"],
                        "budget_usd": float(row["budget_usd"]),
                        "objective": row["objective"],
                        "success_event": row["success_event"],
                        "outcome_value_usd": _to_float(row.get("outcome_value_usd")),
                        "incentive_cost_usd": _to_float(row.get("incentive_cost_usd")),
                        "secondary_metric": row["secondary_metric"],
                        "secondary_operator": row["secondary_operator"],
                        "secondary_limit_pct": float(row["secondary_limit_pct"]),
                    }
                )
        return out

    def _load_scopes(self) -> None:
        rows = self._query_all(
            "case_scopes.sqlite",
            "SELECT scope_id, case_id, country, region, audience, platform, channel, "
            "device, os, language, age_band, eligible, max_spend_usd FROM case_scopes",
        )
        for r in rows:
            r["source_id"] = r["scope_id"]
            self.scopes_by_id[r["scope_id"]] = r
            if r["case_id"] is not None:
                self.scopes_by_case[r["case_id"]].append(r)

    def _load_ads(self) -> None:
        rows = self._query_all(
            "ads.sqlite",
            "SELECT ad_id, campaign_id, ad_copy, cta, media_path, ad_source, brand FROM ads",
        )
        for r in rows:
            r["source_id"] = r["ad_id"]
            self.ads_by_id[r["ad_id"]] = r
            self.ads_by_campaign[r["campaign_id"]].append(r)

    def _load_deliveries(self) -> None:
        rows = self._query_all(
            "delivery_report.sqlite",
            "SELECT delivery_id, scope_id, delivery_date, impressions, clicks, "
            "interactions, video_starts, spend_usd, ad_id FROM delivery_report",
        )
        for r in rows:
            r["source_id"] = r["delivery_id"]
            self.deliveries_by_id[r["delivery_id"]] = r
            self.deliveries_by_scope[r["scope_id"]].append(r)
            self.deliveries_by_ad[r["ad_id"]].append(r)

    def _load_limits(self) -> None:
        rows = self._query_all(
            "ad_limits.sqlite",
            "SELECT limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity, "
            "effective_on, reported_on, reason FROM ad_limits",
        )
        for r in rows:
            r["source_id"] = r["limit_id"]
            self.limits_by_id[r["limit_id"]] = r
            self.limits_by_ad[r["ad_id"]].append(r)
            self.limits_by_scope_ad[(r["scope_id"], r["ad_id"])].append(r)

    def _load_outcomes(self) -> None:
        rows = self._query_all(
            "outcome_reports.sqlite",
            "SELECT report_id, delivery_id, event, stage, count, reported_on, "
            "settles_on, measurement_definition FROM outcome_reports",
        )
        for r in rows:
            r["source_id"] = r["report_id"]
            self.outcomes_by_id[r["report_id"]] = r
            self.outcomes_by_delivery[r["delivery_id"]].append(r)

    def _load_secondary(self) -> None:
        rows = self._query_all(
            "secondary_reports.sqlite",
            "SELECT report_id, delivery_id, metric, numerator, denominator, "
            "window_days, reported_on, settles_on FROM secondary_reports",
        )
        for r in rows:
            r["source_id"] = r["report_id"]
            self.secondary_by_id[r["report_id"]] = r
            self.secondary_by_delivery[r["delivery_id"]].append(r)

    def _load_ab_tests(self) -> None:
        rows = self._query_all(
            "ab_tests.sqlite",
            "SELECT comparison_id, arm_id, delivery_id, assignment_method, "
            "changed_element, held_fixed, reported_on FROM ab_tests",
        )
        for r in rows:
            r["source_id"] = r["comparison_id"]
            self.ab_tests_by_id[r["comparison_id"]].append(r)
            self.ab_tests_by_delivery[r["delivery_id"]].append(r)

    def _load_video_segments(self) -> None:
        rows = self._query_all(
            "video_segment_metrics.sqlite",
            "SELECT segment_report_id, delivery_id, segment_start_ms, segment_end_ms, "
            "playbacks_at_start, playbacks_at_end, cta_clicks, reported_on "
            "FROM video_segment_metrics",
        )
        for r in rows:
            r["source_id"] = r["segment_report_id"]
            self.video_segments_by_id[r["segment_report_id"]] = r
            self.video_segments_by_delivery[r["delivery_id"]].append(r)
