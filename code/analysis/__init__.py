"""Deterministic quantitative analysis engine (no LLM calls)."""

from .ab import analyze_ab_comparison, analyze_case_ab_tests
from .allocator import (
    empirical_bayes_rate,
    evaluate_candidates_and_allocate,
    parse_discrete_booking_options,
    parse_min_outcomes_threshold,
    parse_shared_ad_cap,
    verify_allocation_optimality,
    wilson_interval,
)
from .metrics import (
    build_candidate_evaluations,
    build_decision_metrics,
    compute_placement_funnel_and_primary,
    parse_ad_unit_values_from_question,
    resolve_active_limit,
)
from .secondary import check_secondary_operator, evaluate_secondary_guardrail
from .test_planner import plan_proposed_test

__all__ = [
    "analyze_ab_comparison",
    "analyze_case_ab_tests",
    "empirical_bayes_rate",
    "evaluate_candidates_and_allocate",
    "parse_discrete_booking_options",
    "parse_min_outcomes_threshold",
    "parse_shared_ad_cap",
    "verify_allocation_optimality",
    "wilson_interval",
    "build_candidate_evaluations",
    "build_decision_metrics",
    "compute_placement_funnel_and_primary",
    "parse_ad_unit_values_from_question",
    "resolve_active_limit",
    "check_secondary_operator",
    "evaluate_secondary_guardrail",
    "plan_proposed_test",
]
