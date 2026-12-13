"""Central configuration and pricing table for optional Gemini LLM execution."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent

# Public Gemini / cross-provider API rates in USD per 1M tokens:
# (input_usd, output_usd_incl_thinking, cached_input_usd)
# Note: Free Tier Gemini API usage incurs $0.00 billed cost while tracking token counts;
# paid-tier equivalent rates come from ai.google.dev/gemini-api/docs/pricing.
PRICING_PER_1M_USD: dict[str, tuple[float, float, float]] = {
    "gemini-3.1-flash-lite": (0.25, 1.50, 0.025),
    "gemini-3.5-flash-lite": (0.30, 2.50, 0.03),
    "gemini-3.5-flash": (1.50, 9.00, 0.15),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-4-carbon": (4.00, 20.00, 0.20),
    "gemini-2.5-flash-lite": (0.10, 0.40, 0.01),
    "gemini-2.5-flash": (0.30, 2.50, 0.03),
    "gemini-2.5-pro": (1.25, 10.00, 0.125),
    "gemini-2.0-flash": (0.10, 0.40, 0.025),
    "gpt-4.1-nano": (0.10, 0.40, 0.025),
    "gpt-4.1-mini": (0.40, 1.60, 0.10),
    "gpt-4o-mini": (0.15, 0.60, 0.075),
    "gpt-4o": (2.50, 10.00, 1.25),
    "claude-3-5-haiku-latest": (0.80, 4.00, 0.08),
    "claude-sonnet-4-20250514": (3.00, 15.00, 0.30),
}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0.1, float(raw))
    except ValueError:
        return default


@dataclass(frozen=True)
class GeminiConfig:
    """Runtime settings for Google Gemini rate-limiting, batching, caching, and retries."""

    default_model: str = os.environ.get("GEMINI_DEFAULT_MODEL", "gemini-3.1-flash-lite") or "gemini-3.1-flash-lite"
    strong_model: str = os.environ.get("GEMINI_STRONG_MODEL", "gemini-3.5-flash-lite") or "gemini-3.5-flash-lite"
    rpm_limit: int = _env_int("GEMINI_RPM_LIMIT", 12)
    batch_size: int = _env_int("GEMINI_BATCH_SIZE", 5)
    strong_batch_size: int = _env_int("GEMINI_STRONG_BATCH_SIZE", 5)
    timeout_sec: float = _env_float("GEMINI_TIMEOUT_SEC", 45.0)
    max_retries: int = _env_int("GEMINI_MAX_RETRIES", 4)
    backoff_base_sec: float = _env_float("GEMINI_BACKOFF_BASE_SEC", 5.0)
    backoff_max_sec: float = _env_float("GEMINI_BACKOFF_MAX_SEC", 60.0)
    strong_thinking_budget: int = _env_int("GEMINI_THINKING_BUDGET", 256)
    use_cache: bool = True
    api_key_env: str = "GEMINI_API_KEY"
    cache_path: Path = CODE_DIR / "cache" / "llm_cache.jsonl"
    usage_path: Path = CODE_DIR / "runs" / "usage.jsonl"
    traces_dir: Path = CODE_DIR / "runs" / "traces"
    failed_path: Path = CODE_DIR / "runs" / "failed.json"
    enable_multimodal: bool = True
    free_tier_mode: bool = os.environ.get("GEMINI_FREE_TIER", "1").strip().lower() not in ("0", "false", "no")


def load_gemini_config(**overrides: object) -> GeminiConfig:
    """Build a GeminiConfig applying explicit non-None keyword overrides cleanly."""
    base = GeminiConfig()
    clean = {k: v for k, v in overrides.items() if v is not None and hasattr(base, k)}
    if not clean:
        return base
    return GeminiConfig(**{**base.__dict__, **clean})
