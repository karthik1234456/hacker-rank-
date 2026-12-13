"""Google Gemini client with RPM throttle, exponential backoff, prompt-hash disk cache, and usage.jsonl logging."""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import logging
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_CODE_DIR = Path(__file__).resolve().parent.parent
if str(_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(_CODE_DIR))

from config import GeminiConfig, PRICING_PER_1M_USD, load_gemini_config  # noqa: E402

LOGGER = logging.getLogger("campaign_agent.gemini")

DEFAULT_MODELS: tuple[str, str] = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")

_SECRET_PATTERNS = (
    re.compile(r"AQ\.[A-Za-z0-9_\-]{12,}"),
    re.compile(r"AIza[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(key=)[^&\s'\"]+"),
)


def redact_secrets(text: str) -> str:
    """Remove any accidental API key tokens from logs, traces, or error strings."""
    cleaned = str(text)
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            cleaned = pat.sub(r"\1[REDACTED]", cleaned)
        else:
            cleaned = pat.sub("[REDACTED_KEY]", cleaned)
    return cleaned


@dataclass(frozen=True)
class LLMResponse:
    parsed: dict[str, Any]
    raw_text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    estimated_cost_usd: float
    from_cache: bool = False
    thoughts_tokens: int = 0
    candidates_tokens: int = 0
    latency_ms: int = 0


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Estimate paid-tier list USD cost from PRICING_PER_1M_USD."""
    rates = PRICING_PER_1M_USD.get(model)
    if rates is None:
        for prefix, candidate_rates in PRICING_PER_1M_USD.items():
            if model.startswith(prefix):
                rates = candidate_rates
                break
    if rates is None:
        return 0.0
    in_rate, out_rate, cache_rate = rates
    billable_uncached = max(0, int(input_tokens) - int(cached_tokens))
    cost = (
        (billable_uncached * in_rate)
        + (int(cached_tokens) * cache_rate)
        + (int(output_tokens) * out_rate)
    ) / 1_000_000.0
    return round(cost, 8)


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _repair_trailing_commas(text: str) -> str:
    return re.sub(r",\s*([}\]])", r"\1", text)


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = _strip_code_fences(text)
    candidates = [cleaned]
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s != -1 and e > s:
        sliced = cleaned[s : e + 1]
        if sliced != cleaned:
            candidates.append(sliced)

    last_err: Exception | None = None
    for cand in candidates:
        for attempt_txt in (cand, _repair_trailing_commas(cand)):
            try:
                loaded = json.loads(attempt_txt)
                if not isinstance(loaded, dict):
                    raise ValueError(f"Expected JSON object, got {type(loaded).__name__}")
                return loaded
            except (json.JSONDecodeError, ValueError) as exc:
                last_err = exc
    assert last_err is not None
    raise last_err


def _extract_balanced_json_objects(text: str) -> list[str]:
    """Scan potentially truncated/malformed JSON text and extract balanced {...} candidates."""
    cleaned = _strip_code_fences(text)
    # Prefer scanning from the start of "results" array if present so nested child dicts aren't confused.
    m_res = re.search(r'"results"\s*:\s*\[', cleaned)
    start_pos = m_res.end() if m_res else 0

    objects: list[str] = []
    in_str = False
    esc = False
    depth = 0
    obj_start = -1

    for idx in range(start_pos, len(cleaned)):
        ch = cleaned[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            if depth == 0:
                obj_start = idx
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and obj_start != -1:
                    objects.append(cleaned[obj_start : idx + 1])
                    obj_start = -1
        elif m_res and ch == "]" and depth == 0:
            break
    return objects


def salvage_batch_results_json(
    text: str,
    expected_case_ids: list[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Parse batch JSON or salvage complete case result objects from truncated/malformed output.

    Returns (salvaged_by_case_id, is_complete).
    """
    expected_set = set(expected_case_ids) if expected_case_ids else None
    salvaged: dict[str, dict[str, Any]] = {}

    try:
        full_obj = _parse_json_object(text)
        res_list = full_obj.get("results")
        if isinstance(res_list, list):
            for item in res_list:
                if not isinstance(item, dict):
                    continue
                cid = item.get("case_id")
                if not isinstance(cid, str):
                    continue
                if expected_set is not None and cid not in expected_set:
                    continue
                if cid not in salvaged:
                    salvaged[cid] = item
            is_complete = expected_set is None or expected_set.issubset(salvaged.keys())
            return salvaged, is_complete
    except (json.JSONDecodeError, ValueError):
        pass

    for frag in _extract_balanced_json_objects(text):
        try:
            item = _parse_json_object(frag)
        except (json.JSONDecodeError, ValueError):
            continue
        cid = item.get("case_id")
        if not isinstance(cid, str):
            continue
        if expected_set is not None and cid not in expected_set:
            continue
        if not any(k in item for k in ("rationale", "comparisons", "creative_recommendations")):
            continue
        if cid not in salvaged:
            salvaged[cid] = item

    # Last resort if truncated text before "results" skipped opening wrapper at depth mismatch
    if not salvaged and '"results"' in text:
        for m in re.finditer(r'\{\s*"case_id"\s*:', text):
            sub_objs = _extract_balanced_json_objects(text[m.start() :])
            for frag in sub_objs[:1]:
                try:
                    item = _parse_json_object(frag)
                except (json.JSONDecodeError, ValueError):
                    continue
                cid = item.get("case_id")
                if isinstance(cid, str) and (expected_set is None or cid in expected_set):
                    if any(k in item for k in ("rationale", "comparisons", "creative_recommendations")):
                        salvaged.setdefault(cid, item)

    return salvaged, False


def _subset_batch_payload(batch_payload: dict[str, Any], keep_case_ids: list[str]) -> dict[str, Any]:
    """Shrink a batch payload cleanly to only missing case_ids and their referenced shared entries."""
    keep_set = set(keep_case_ids)
    kept_cases = [c for c in (batch_payload.get("cases") or []) if isinstance(c, dict) and c.get("case_id") in keep_set]
    used_camps = {c.get("campaign_id") for c in kept_cases if c.get("campaign_id")}
    used_ads = {aid for c in kept_cases for aid in (c.get("creative_ids") or [])}
    out = dict(batch_payload)
    if "shared_campaigns" in batch_payload and isinstance(batch_payload["shared_campaigns"], dict):
        out["shared_campaigns"] = {k: v for k, v in batch_payload["shared_campaigns"].items() if k in used_camps}
    if "shared_creatives" in batch_payload and isinstance(batch_payload["shared_creatives"], dict):
        out["shared_creatives"] = {k: v for k, v in batch_payload["shared_creatives"].items() if k in used_ads}
    out["cases"] = kept_cases
    return out


def _extract_retry_delay_sec(exc: Exception) -> float | None:
    msg = str(exc)
    for pat in (
        r"retry\s+in\s+([0-9]+(?:\.[0-9]+)?)\s*s",
        r"retryDelay['\"]?\s*:\s*['\"]?([0-9]+(?:\.[0-9]+)?)s?",
        r"Retry-After:\s*([0-9]+(?:\.[0-9]+)?)",
    ):
        m = re.search(pat, msg, re.I)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                pass
    hdrs = getattr(exc, "headers", None)
    if hdrs and hasattr(hdrs, "get"):
        ra = hdrs.get("Retry-After")
        if ra:
            try:
                return float(ra)
            except ValueError:
                pass
    return None


class SlidingWindowRateLimiter:
    """Thread-safe requests-per-minute throttle with cooldown propagation."""

    def __init__(self, rpm_limit: int = 12, window_sec: float = 60.0) -> None:
        self.rpm_limit = max(1, int(rpm_limit))
        self.window_sec = float(window_sec)
        self._min_gap_sec = max(0.25, (self.window_sec / self.rpm_limit) * 0.55)
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()
        self._last_ts: float = 0.0
        self._cooldown_until: float = 0.0

    def notify_backoff(self, delay_sec: float) -> None:
        with self._lock:
            now = time.monotonic()
            self._cooldown_until = max(self._cooldown_until, now + max(0.0, float(delay_sec)))

    def acquire(self) -> None:
        while True:
            wait_for = 0.0
            with self._lock:
                now = time.monotonic()
                while self._timestamps and (now - self._timestamps[0]) >= self.window_sec:
                    self._timestamps.popleft()

                if now < self._cooldown_until:
                    wait_for = self._cooldown_until - now
                elif len(self._timestamps) >= self.rpm_limit:
                    wait_for = max(0.05, self.window_sec - (now - self._timestamps[0]) + 0.05)
                elif self._last_ts > 0.0 and (now - self._last_ts) < self._min_gap_sec:
                    wait_for = self._min_gap_sec - (now - self._last_ts)
                else:
                    self._timestamps.append(now)
                    self._last_ts = now
                    return
            time.sleep(min(wait_for, 10.0))


class GeminiClient:
    """Google Gemini client using GEMINI_API_KEY, RPM limiter, backoff, disk cache, and usage.jsonl."""

    def __init__(
        self,
        config: GeminiConfig | None = None,
        mode: str = "auto",
        use_cache: bool | None = None,
        api_key: str | None = None,
        **overrides: Any,
    ) -> None:
        base_cfg = config if config is not None else load_gemini_config(**overrides)
        self.config = base_cfg
        self.mode = mode.lower()
        self.provider = "gemini"
        self.model = base_cfg.default_model
        self.complex_model = base_cfg.strong_model
        self.cache_path = Path(base_cfg.cache_path)
        self.usage_path = Path(base_cfg.usage_path)
        self.timeout_sec = float(base_cfg.timeout_sec)
        self.max_retries = int(base_cfg.max_retries)
        self.use_cache = base_cfg.use_cache if use_cache is None else bool(use_cache)
        self.enable_multimodal = bool(base_cfg.enable_multimodal)

        if self.mode == "deterministic":
            self._api_key: str | None = None
            self.provider = "none"
        else:
            raw_key = api_key if api_key is not None else os.environ.get(base_cfg.api_key_env, "").strip()
            if not raw_key and base_cfg.api_key_env == "GEMINI_API_KEY":
                raw_key = os.environ.get("GOOGLE_API_KEY", "").strip()
            self._api_key = raw_key or None
            if not self._api_key:
                if self.mode == "llm":
                    raise RuntimeError("Mode 'llm' requested, but GEMINI_API_KEY is not set.")
                self.provider = "none"

        self._io_lock = threading.Lock()
        self._rate_limiter = SlidingWindowRateLimiter(rpm_limit=base_cfg.rpm_limit)
        self._cache: dict[str, dict[str, Any]] = self._load_cache()
        self._sdk_local = threading.local()

    def __repr__(self) -> str:
        return (
            f"GeminiClient(provider={self.provider!r}, default_model={self.model!r}, "
            f"strong_model={self.complex_model!r}, rpm_limit={self.config.rpm_limit}, enabled={self.enabled})"
        )

    @property
    def enabled(self) -> bool:
        return self.provider == "gemini" and bool(self._api_key)

    def select_model(self, is_complex: bool = False) -> str:
        return self.complex_model if is_complex else self.model

    def _get_sdk_client(self) -> Any:
        cached_client = getattr(self._sdk_local, "client", None)
        if cached_client is not None:
            return cached_client
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore

        timeout_ms = max(1000, int(self.timeout_sec * 1000))
        http_opts = types.HttpOptions(
            api_version="v1beta",
            timeout=timeout_ms,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        client = genai.Client(api_key=self._api_key, http_options=http_opts)
        self._sdk_local.client = client
        return client

    def _load_cache(self) -> dict[str, dict[str, Any]]:
        cache: dict[str, dict[str, Any]] = {}
        if not self.use_cache or not self.cache_path.exists():
            return cache
        for line in self.cache_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                item = json.loads(s)
                if isinstance(item.get("cache_key"), str):
                    cache[item["cache_key"]] = item
            except json.JSONDecodeError:
                continue
        return cache

    def _append_cache(self, cache_key: str, resp: LLMResponse) -> None:
        if not self.use_cache:
            return
        with self._io_lock:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "cache_key": cache_key,
                "provider": resp.provider,
                "model": resp.model,
                "raw_text": resp.raw_text,
                "parsed": resp.parsed,
                "input_tokens": resp.input_tokens,
                "cached_tokens": resp.cached_tokens,
                "candidates_tokens": resp.candidates_tokens,
                "thoughts_tokens": resp.thoughts_tokens,
                "output_tokens": resp.output_tokens,
            }
            self._cache[cache_key] = record
            with self.cache_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def log_usage(
        self,
        case_id: str,
        call_kind: str,
        resp: LLMResponse,
        case_ids: list[str] | None = None,
    ) -> None:
        with self._io_lock:
            self.usage_path.parent.mkdir(parents=True, exist_ok=True)
            rec: dict[str, Any] = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "case_id": case_id,
                "call_kind": call_kind,
                "provider": resp.provider,
                "model": resp.model,
                "input_tokens": resp.input_tokens,
                "cached_tokens": resp.cached_tokens,
                "candidates_tokens": resp.candidates_tokens,
                "thoughts_tokens": resp.thoughts_tokens,
                "output_tokens": resp.output_tokens,
                "estimated_cost_usd": 0.0 if resp.from_cache else resp.estimated_cost_usd,
                "from_cache": resp.from_cache,
                "latency_ms": resp.latency_ms,
            }
            if case_ids is not None:
                rec["case_ids"] = case_ids
                rec["batch_size"] = len(case_ids)
            with self.usage_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    @staticmethod
    def compute_cache_key(
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        media_parts: list[dict[str, Any]] | None = None,
        response_json_schema: dict[str, Any] | None = None,
    ) -> str:
        media_hashes = []
        for mp in media_parts or []:
            raw = mp.get("bytes") or b""
            media_hashes.append(
                {
                    "label": mp.get("label", ""),
                    "mime_type": mp.get("mime_type", "image/jpeg"),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
        key_obj: dict[str, Any] = {
            "provider": "gemini",
            "model": model_name,
            "system": system_prompt,
            "user": user_prompt,
            "media": media_hashes,
        }
        if response_json_schema is not None:
            key_obj["response_json_schema"] = response_json_schema
        payload = json.dumps(key_obj, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _call_api_raw(
        self,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        media_parts: list[dict[str, Any]] | None = None,
        response_json_schema: dict[str, Any] | None = None,
    ) -> tuple[str, int, int, int, int]:
        """Dispatch single Gemini API call via google-genai SDK (or urllib fallback with x-goog-api-key header)."""
        self._rate_limiter.acquire()
        try:
            from google.genai import types  # type: ignore

            client = self._get_sdk_client()
            contents: list[Any] = [types.Part.from_text(text=user_prompt)]
            for mp in media_parts or []:
                lbl = mp.get("label")
                if lbl:
                    contents.append(types.Part.from_text(text=str(lbl)))
                contents.append(types.Part.from_bytes(data=mp["bytes"], mime_type=mp.get("mime_type", "image/jpeg")))

            think_cfg = None
            if model_name != self.model and "lite" not in model_name:
                think_cfg = types.ThinkingConfig(thinking_budget=self.config.strong_thinking_budget)

            cfg_kwargs: dict[str, Any] = {
                "temperature": 0.0,
                "response_mime_type": "application/json",
                "system_instruction": system_prompt,
                "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
                "thinking_config": think_cfg,
            }
            if response_json_schema is not None:
                cfg_kwargs["response_json_schema"] = response_json_schema
            cfg = types.GenerateContentConfig(**cfg_kwargs)
            resp = client.models.generate_content(model=model_name, contents=contents, config=cfg)
            text = (resp.text or "").strip()
            if not text:
                raise ValueError("Gemini SDK returned empty text response")
            meta = resp.usage_metadata
            in_t = int(getattr(meta, "prompt_token_count", 0) or 0)
            c_t = int(getattr(meta, "cached_content_token_count", 0) or 0)
            cand_t = int(getattr(meta, "candidates_token_count", 0) or 0)
            think_t = int(getattr(meta, "thoughts_token_count", 0) or 0)
            return text, in_t, cand_t, think_t, c_t
        except ImportError:
            parts: list[dict[str, Any]] = [{"text": user_prompt}]
            for mp in media_parts or []:
                if mp.get("label"):
                    parts.append({"text": str(mp["label"])})
                parts.append(
                    {
                        "inlineData": {
                            "mimeType": mp.get("mime_type", "image/jpeg"),
                            "data": base64.b64encode(mp["bytes"]).decode("ascii"),
                        }
                    }
                )
            gen_cfg: dict[str, Any] = {"temperature": 0.0, "responseMimeType": "application/json"}
            if response_json_schema is not None:
                gen_cfg["responseJsonSchema"] = response_json_schema
            if model_name != self.model and "lite" not in model_name:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": self.config.strong_thinking_budget}
            body = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": gen_cfg,
            }
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": str(self._api_key),
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as r:
                data = json.loads(r.read().decode("utf-8"))
            cands = data.get("candidates", [])
            if not cands:
                raise ValueError("Gemini REST returned no candidates")
            text = "".join(str(p.get("text", "")) for p in cands[0].get("content", {}).get("parts", []))
            meta = data.get("usageMetadata", {})
            in_t = int(meta.get("promptTokenCount", 0))
            c_t = int(meta.get("cachedContentTokenCount", 0))
            cand_t = int(meta.get("candidatesTokenCount", 0))
            think_t = int(meta.get("thoughtsTokenCount", 0))
            return text, in_t, cand_t, think_t, c_t

    def _dispatch_api_raw(
        self,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        media_parts: list[dict[str, Any]] | None = None,
        response_json_schema: dict[str, Any] | None = None,
    ) -> tuple[str, int, int, int, int]:
        if response_json_schema is not None:
            try:
                sig = inspect.signature(self._call_api_raw)
                accepts = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD or name == "response_json_schema"
                    for name, p in sig.parameters.items()
                )
            except (TypeError, ValueError):
                accepts = False
            if accepts:
                return self._call_api_raw(
                    model_name,
                    system_prompt,
                    user_prompt,
                    media_parts=media_parts,
                    response_json_schema=response_json_schema,
                )
        return self._call_api_raw(
            model_name,
            system_prompt,
            user_prompt,
            media_parts=media_parts,
        )

    @staticmethod
    def _is_daily_quota_exhausted(exc: Exception) -> bool:
        msg = str(exc)
        return (
            "PerDay" in msg
            or "per day limit exceeded" in msg.lower()
            or "daily" in msg.lower() and "resource_exhausted" in msg.lower()
        )

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        if GeminiClient._is_daily_quota_exhausted(exc):
            return False
        code = getattr(exc, "code", None)
        if code is None:
            code = getattr(exc, "status_code", None)
        if code in (429, 500, 502, 503, 504):
            return True
        if isinstance(exc, (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError)):
            return code is None or code in (429, 500, 502, 503, 504)
        msg_low = str(exc).lower()
        return any(tok in msg_low for tok in ("429", "503", "504", "502", "500", "unavailable", "resource_exhausted", "timed out", "timeout"))

    def _backoff_sleep_or_break(self, exc: Exception, call_kind: str, case_id: str, target_model: str, attempt: int, max_attempts: int) -> bool:
        safe_msg = redact_secrets(str(exc))
        retryable = self._is_retryable(exc)
        if not retryable or attempt >= max_attempts:
            LOGGER.warning(
                "Gemini %s failed permanently for %s on %s (attempt %d/%d): %s",
                call_kind,
                case_id,
                target_model,
                attempt,
                max_attempts,
                safe_msg[:220],
            )
            return False
        hint_delay = _extract_retry_delay_sec(exc)
        if hint_delay is not None and hint_delay > 180.0:
            LOGGER.warning(
                "Gemini %s hit long quota cooldown (%.1fs > 180s) for %s on %s; failing fast to fallback.",
                call_kind,
                hint_delay,
                case_id,
                target_model,
            )
            return False
        exp_delay = min(
            self.config.backoff_max_sec,
            self.config.backoff_base_sec * float(2 ** (attempt - 1)),
        )
        is_quota_or_busy = any(k in safe_msg.lower() for k in ("429", "503", "resource_exhausted", "unavailable"))
        min_wait = 12.0 if is_quota_or_busy else 0.0
        capped_hint = min(self.config.backoff_max_sec, hint_delay) if hint_delay is not None else 0.0
        delay = min(self.config.backoff_max_sec, max(min_wait, exp_delay, capped_hint) * random.uniform(0.85, 1.15))
        self._rate_limiter.notify_backoff(delay)
        LOGGER.info(
            "Gemini %s retry %d/%d for %s on %s in %.2fs (%s)",
            call_kind,
            attempt,
            max_attempts,
            case_id,
            target_model,
            delay,
            safe_msg[:140],
        )
        time.sleep(delay)
        return True

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        case_id: str = "unknown",
        case_ids: list[str] | None = None,
        call_kind: str = "synthesis",
        is_complex: bool = False,
        model_override: str | None = None,
        media_parts: list[dict[str, Any]] | None = None,
        response_json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Execute a cached, rate-limited, retried Gemini JSON call and log exact usage."""
        if not self.enabled:
            raise RuntimeError("GeminiClient is disabled (missing GEMINI_API_KEY or deterministic mode).")

        target_model = model_override or self.select_model(is_complex=is_complex)
        ckey = self.compute_cache_key(
            target_model,
            system_prompt,
            user_prompt,
            media_parts=media_parts,
            response_json_schema=response_json_schema,
        )
        if self.use_cache and ckey in self._cache:
            c = self._cache[ckey]
            in_t = int(c.get("input_tokens", 0))
            c_t = int(c.get("cached_tokens", 0))
            cand_t = int(c.get("candidates_tokens", c.get("output_tokens", 0)))
            think_t = int(c.get("thoughts_tokens", 0))
            out_t = int(c.get("output_tokens", cand_t + think_t))
            resp = LLMResponse(
                parsed=dict(c["parsed"]),
                raw_text=str(c.get("raw_text", "")),
                provider="gemini",
                model=target_model,
                input_tokens=in_t,
                output_tokens=out_t,
                cached_tokens=c_t,
                estimated_cost_usd=0.0,
                from_cache=True,
                thoughts_tokens=think_t,
                candidates_tokens=cand_t,
                latency_ms=0,
            )
            self.log_usage(case_id, call_kind, resp, case_ids=case_ids)
            return resp

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            t0 = time.monotonic()
            try:
                raw_text, in_t, cand_t, think_t, c_t = self._dispatch_api_raw(
                    target_model,
                    system_prompt,
                    user_prompt,
                    media_parts=media_parts,
                    response_json_schema=response_json_schema,
                )
                parsed = _parse_json_object(raw_text)
                out_t = cand_t + think_t
                cost = estimate_cost_usd(target_model, in_t, out_t, c_t)
                resp = LLMResponse(
                    parsed=parsed,
                    raw_text=raw_text,
                    provider="gemini",
                    model=target_model,
                    input_tokens=in_t,
                    output_tokens=out_t,
                    cached_tokens=c_t,
                    estimated_cost_usd=cost,
                    from_cache=False,
                    thoughts_tokens=think_t,
                    candidates_tokens=cand_t,
                    latency_ms=int((time.monotonic() - t0) * 1000),
                )
                self._append_cache(ckey, resp)
                self.log_usage(case_id, call_kind, resp, case_ids=case_ids)
                return resp
            except Exception as exc:
                last_err = exc
                if not self._backoff_sleep_or_break(exc, call_kind, case_id, target_model, attempt, self.max_retries):
                    break

        raise RuntimeError(
            f"Gemini {call_kind} failed after {self.max_retries} attempts for {case_id}: {redact_secrets(str(last_err))}"
        )

    def inspect_creative_frames(
        self,
        ad_id: str,
        media_type: str,
        ad_meta: dict[str, Any],
        frame_items: list[dict[str, Any]],
        segment_windows: list[dict[str, Any]] | None = None,
        focus_question: str | None = None,
    ) -> LLMResponse:
        """Run multimodal vision inspection on decoded image or video frames using strong_model."""
        sys_prompt = (
            "You are a factual ad-creative visual inspector. Inspect the attached image(s) or video keyframes "
            "labeled with exact timestamps. Return strict JSON with keys: "
            "'ad_id' (string), 'observations' (array of objects with keys 'timestamp' [string like '00:00-00:03' or 'still_image'], "
            "'t_start_s' [number or null], 't_end_s' [number or null], 'visual_elements' [string array], "
            "'on_screen_text' [string array], 'description' [concise factual sentence]), "
            "and 'overall_summary' (concise 1-2 sentence factual visual summary). "
            "Report ONLY visual details actually visible in the frames; NEVER mention campaign budgets, metrics, or pending text; "
            "never invent timestamps beyond the supplied frames."
        )
        media_parts: list[dict[str, Any]] = []
        frame_index: list[dict[str, Any]] = []
        chosen_frames = list(frame_items)
        if len(chosen_frames) > 5:
            # Uniformly sample up to 5 keyframes while always retaining first & last frames
            step = (len(chosen_frames) - 1) / 4.0
            idxs = sorted({min(len(chosen_frames) - 1, int(round(i * step))) for i in range(5)})
            chosen_frames = [chosen_frames[i] for i in idxs]

        for idx, fr in enumerate(chosen_frames):
            p = Path(fr["path"])
            if not p.exists() or p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            raw_bytes = p.read_bytes()
            mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
            try:
                import cv2
                import numpy as np

                arr = np.frombuffer(raw_bytes, dtype=np.uint8)
                img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if img is not None:
                    h, w = img.shape[:2]
                    if max(h, w) > 768:
                        scale = 768.0 / max(h, w)
                        img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                    ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
                    if ok:
                        raw_bytes = enc.tobytes()
                        mime = "image/jpeg"
            except Exception:
                pass
            t_s = fr.get("t_seconds")
            lbl = f"Frame {idx + 1} at t={t_s:.2f}s" if t_s is not None else f"Still image {idx + 1} ({p.name})"
            media_parts.append({"label": lbl, "mime_type": mime, "bytes": raw_bytes})
            frame_index.append({"frame": idx + 1, "t_seconds": t_s, "file": p.name})

        if not media_parts:
            raise ValueError(f"No readable image/video frame files found on disk for {ad_id}")

        prompt_obj = {
            "ad_id": ad_id,
            "media_type": media_type,
            "brand": ad_meta.get("brand"),
            "cta": ad_meta.get("cta"),
            "ad_copy": ad_meta.get("ad_copy"),
            "frames_attached": frame_index,
            "video_segments": segment_windows or [],
            "focus": focus_question or "Inspect product visuals, framing, addresses, on-screen text, counts, and CTA/visual alignment.",
        }
        return self.generate_json(
            system_prompt=sys_prompt,
            user_prompt=json.dumps(prompt_obj, ensure_ascii=False, separators=(",", ":")),
            case_id=ad_id,
            call_kind="multimodal_vision",
            is_complex=True,
            media_parts=media_parts,
        )

    def generate_batch_json(
        self,
        system_prompt: str,
        batch_payload: dict[str, Any],
        case_ids: list[str],
        is_complex: bool = False,
        call_kind: str = "batch_synthesis",
        response_json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Draft structured plans for a batch of cases with partial JSON salvage before retrying missing case_ids."""
        if not self.enabled:
            raise RuntimeError("GeminiClient is disabled (missing GEMINI_API_KEY or deterministic mode).")
        if not case_ids:
            return LLMResponse(
                parsed={"results": []},
                raw_text='{"results":[]}',
                provider="gemini",
                model=self.select_model(is_complex=is_complex),
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                estimated_cost_usd=0.0,
                from_cache=False,
            )

        target_model = self.select_model(is_complex=is_complex)
        full_label = f"batch:{case_ids[0]}..{case_ids[-1]}({len(case_ids)})"
        full_user_prompt = json.dumps(batch_payload, ensure_ascii=False, separators=(",", ":"))
        full_ckey = self.compute_cache_key(
            target_model,
            system_prompt,
            full_user_prompt,
            response_json_schema=response_json_schema,
        )
        if self.use_cache and full_ckey in self._cache:
            c = self._cache[full_ckey]
            in_t = int(c.get("input_tokens", 0))
            c_t = int(c.get("cached_tokens", 0))
            cand_t = int(c.get("candidates_tokens", c.get("output_tokens", 0)))
            think_t = int(c.get("thoughts_tokens", 0))
            out_t = int(c.get("output_tokens", cand_t + think_t))
            resp = LLMResponse(
                parsed=dict(c["parsed"]),
                raw_text=str(c.get("raw_text", "")),
                provider="gemini",
                model=target_model,
                input_tokens=in_t,
                output_tokens=out_t,
                cached_tokens=c_t,
                estimated_cost_usd=0.0,
                from_cache=True,
                thoughts_tokens=think_t,
                candidates_tokens=cand_t,
                latency_ms=0,
            )
            self.log_usage(full_label, call_kind, resp, case_ids=case_ids)
            return resp

        accumulated: dict[str, dict[str, Any]] = {}
        remaining_cids = list(case_ids)
        total_in = total_cand = total_think = total_cached = total_latency = 0
        total_cost = 0.0
        raw_fragments: list[str] = []
        last_err: Exception | None = None
        max_rounds = self.max_retries + 2
        failure_attempts = 0

        for round_idx in range(1, max_rounds + 1):
            if not remaining_cids:
                break
            sub_payload = (
                batch_payload
                if len(remaining_cids) == len(case_ids)
                else _subset_batch_payload(batch_payload, remaining_cids)
            )
            sub_user_prompt = json.dumps(sub_payload, ensure_ascii=False, separators=(",", ":"))
            sub_label = f"batch:{remaining_cids[0]}..{remaining_cids[-1]}({len(remaining_cids)})"
            t0 = time.monotonic()
            try:
                raw_text, in_t, cand_t, think_t, c_t = self._dispatch_api_raw(
                    target_model,
                    system_prompt,
                    sub_user_prompt,
                    response_json_schema=response_json_schema,
                )
                salvaged_map, _ = salvage_batch_results_json(raw_text, expected_case_ids=remaining_cids)
                newly_recovered = {
                    cid: obj for cid, obj in salvaged_map.items() if cid not in accumulated
                }
                if not newly_recovered:
                    raise ValueError(f"Gemini batch response yielded 0 valid case items for {sub_label}")

                out_t = cand_t + think_t
                cost = estimate_cost_usd(target_model, in_t, out_t, c_t)
                lat_ms = int((time.monotonic() - t0) * 1000)
                sub_resp = LLMResponse(
                    parsed={"results": [newly_recovered[c] for c in remaining_cids if c in newly_recovered]},
                    raw_text=raw_text,
                    provider="gemini",
                    model=target_model,
                    input_tokens=in_t,
                    output_tokens=out_t,
                    cached_tokens=c_t,
                    estimated_cost_usd=cost,
                    from_cache=False,
                    thoughts_tokens=think_t,
                    candidates_tokens=cand_t,
                    latency_ms=lat_ms,
                )
                self.log_usage(sub_label, call_kind, sub_resp, case_ids=list(remaining_cids))

                accumulated.update(newly_recovered)
                total_in += in_t
                total_cand += cand_t
                total_think += think_t
                total_cached += c_t
                total_cost = round(total_cost + cost, 8)
                total_latency += lat_ms
                raw_fragments.append(raw_text)

                remaining_cids = [c for c in case_ids if c not in accumulated]
                if not remaining_cids:
                    break
                LOGGER.info(
                    "Salvaged %d/%d case(s) for %s; retrying only remaining %d case(s): %s",
                    len(newly_recovered),
                    len(sub_payload.get("cases") or []),
                    sub_label,
                    len(remaining_cids),
                    remaining_cids,
                )
            except Exception as exc:
                last_err = exc
                failure_attempts += 1
                if not self._backoff_sleep_or_break(exc, call_kind, sub_label, target_model, failure_attempts, self.max_retries):
                    break

        if accumulated:
            ordered_results = [accumulated[c] for c in case_ids if c in accumulated]
            final_resp = LLMResponse(
                parsed={"results": ordered_results},
                raw_text="\n".join(raw_fragments),
                provider="gemini",
                model=target_model,
                input_tokens=total_in,
                output_tokens=total_cand + total_think,
                cached_tokens=total_cached,
                estimated_cost_usd=total_cost,
                from_cache=False,
                thoughts_tokens=total_think,
                candidates_tokens=total_cand,
                latency_ms=total_latency,
            )
            if len(ordered_results) == len(case_ids):
                self._append_cache(full_ckey, final_resp)
            return final_resp

        raise RuntimeError(
            f"Gemini {call_kind} failed after {self.max_retries} attempts for {full_label}: {redact_secrets(str(last_err))}"
        )
