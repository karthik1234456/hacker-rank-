"""Provider-agnostic stdlib LLM client with model routing, SHA-256 disk caching, and runs/usage.jsonl logging."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import GeminiConfig, PRICING_PER_1M_USD, load_gemini_config
from llm.gemini_client import GeminiClient, LLMResponse, estimate_cost_usd, redact_secrets

_CODE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_PATH = _CODE_DIR / "cache" / "llm_cache.jsonl"
DEFAULT_USAGE_PATH = _CODE_DIR / "runs" / "usage.jsonl"

DEFAULT_MODELS: dict[str, tuple[str, str]] = {
    # (routine_model, complex_multimodal_model)
    "gemini": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"),
    "openai": ("gpt-4.1-nano", "gpt-4o-mini"),
    "anthropic": ("claude-3-5-haiku-latest", "claude-sonnet-4-20250514"),
    "none": ("deterministic-engine", "deterministic-engine"),
}


def detect_available_provider() -> tuple[str, str | None]:
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return "gemini", val
    for env_name, prov in (("OPENAI_API_KEY", "openai"), ("ANTHROPIC_API_KEY", "anthropic")):
        val = os.environ.get(env_name, "").strip()
        if val:
            return prov, val
    return "none", None


def _resolve_api_key(provider: str) -> str | None:
    if provider == "gemini":
        return os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip() or None
    if provider == "openai":
        return os.environ.get("OPENAI_API_KEY", "").strip() or None
    if provider == "anthropic":
        return os.environ.get("ANTHROPIC_API_KEY", "").strip() or None
    return None


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        loaded = json.loads(cleaned)
    except json.JSONDecodeError:
        s, e = cleaned.find("{"), cleaned.rfind("}")
        if s == -1 or e <= s:
            raise
        loaded = json.loads(cleaned[s : e + 1])
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object, got {type(loaded).__name__}")
    return loaded


class LLMClient:
    """Provider-agnostic LLM client with tier routing, disk cache, and JSONL usage logging."""

    def __init__(
        self,
        mode: str = "auto",
        provider: str | None = None,
        model: str | None = None,
        complex_model: str | None = None,
        cache_path: Path = DEFAULT_CACHE_PATH,
        usage_path: Path = DEFAULT_USAGE_PATH,
        timeout_sec: float = 60.0,
        max_retries: int = 3,
        use_cache: bool = True,
        rpm_limit: int | None = None,
        enable_multimodal: bool = False,
    ) -> None:
        self.mode = mode.lower()
        self.cache_path = cache_path
        self.usage_path = usage_path
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.use_cache = use_cache
        self.enable_multimodal = enable_multimodal

        if self.mode == "deterministic":
            self.provider = "none"
            self.api_key: str | None = None
        elif provider and provider != "auto":
            norm = provider.lower()
            if norm not in DEFAULT_MODELS:
                raise ValueError(f"Unsupported provider: {provider}")
            self.provider = norm
            self.api_key = _resolve_api_key(norm)
            if norm != "none" and not self.api_key:
                if self.mode == "llm":
                    raise RuntimeError(f"Mode 'llm' with provider '{norm}' requires an API key env var.")
                self.provider = "none"
        else:
            prov, key = detect_available_provider()
            if self.mode == "llm" and prov == "none":
                raise RuntimeError("Mode 'llm' requested, but no API key env var is configured.")
            self.provider = prov
            self.api_key = key

        cfg = load_gemini_config(
            default_model=model,
            strong_model=complex_model,
            rpm_limit=rpm_limit,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
            cache_path=cache_path,
            usage_path=usage_path,
            use_cache=use_cache,
            enable_multimodal=enable_multimodal,
        )
        routine_default, complex_default = DEFAULT_MODELS[self.provider]
        self.config: GeminiConfig = cfg
        self.model = model or (cfg.default_model if self.provider == "gemini" else routine_default)
        self.complex_model = complex_model or model or (cfg.strong_model if self.provider == "gemini" else complex_default)
        self._cache: dict[str, dict[str, Any]] = self._load_cache()
        self._gemini_helper: GeminiClient | None = (
            GeminiClient(
                config=load_gemini_config(
                    default_model=self.model,
                    strong_model=self.complex_model,
                    rpm_limit=rpm_limit,
                    timeout_sec=timeout_sec,
                    max_retries=max_retries,
                    cache_path=cache_path,
                    usage_path=usage_path,
                    use_cache=use_cache,
                    enable_multimodal=enable_multimodal,
                ),
                mode=self.mode,
                use_cache=self.use_cache,
                api_key=self.api_key,
            )
            if self.provider == "gemini" and self.api_key
            else None
        )

    @property
    def enabled(self) -> bool:
        return self.provider != "none" and bool(self.api_key)

    def select_model(self, is_complex: bool = False) -> str:
        return self.complex_model if is_complex else self.model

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
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "cache_key": cache_key,
            "provider": resp.provider,
            "model": resp.model,
            "raw_text": resp.raw_text,
            "parsed": resp.parsed,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "cached_tokens": resp.cached_tokens,
        }
        self._cache[cache_key] = record
        with self.cache_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def log_usage(
        self,
        case_id: str,
        call_kind: str,
        resp: LLMResponse,
    ) -> None:
        self.usage_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "case_id": case_id,
            "call_kind": call_kind,
            "provider": resp.provider,
            "model": resp.model,
            "input_tokens": resp.input_tokens,
            "cached_tokens": resp.cached_tokens,
            "output_tokens": resp.output_tokens,
            "estimated_cost_usd": 0.0 if resp.from_cache else resp.estimated_cost_usd,
            "from_cache": resp.from_cache,
        }
        with self.usage_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _cache_key(self, model_name: str, system_prompt: str, user_prompt: str) -> str:
        payload = json.dumps(
            {"provider": self.provider, "model": model_name, "system": system_prompt, "user": user_prompt},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        case_id: str = "unknown",
        call_kind: str = "synthesis",
        is_complex: bool = False,
    ) -> LLMResponse:
        if not self.enabled:
            raise RuntimeError("LLMClient is disabled (provider='none').")

        target_model = self.select_model(is_complex=is_complex)
        ckey = self._cache_key(target_model, system_prompt, user_prompt)
        if self.use_cache and ckey in self._cache:
            c = self._cache[ckey]
            in_t, out_t, c_t = int(c.get("input_tokens", 0)), int(c.get("output_tokens", 0)), int(c.get("cached_tokens", 0))
            resp = LLMResponse(
                parsed=dict(c["parsed"]),
                raw_text=str(c.get("raw_text", "")),
                provider=self.provider,
                model=target_model,
                input_tokens=in_t,
                output_tokens=out_t,
                cached_tokens=c_t,
                estimated_cost_usd=0.0,
                from_cache=True,
            )
            self.log_usage(case_id, call_kind, resp)
            return resp

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                raw_text, in_t, out_t, c_t = self._dispatch_http(target_model, system_prompt, user_prompt)
                parsed = _parse_json_object(raw_text)
                cost = estimate_cost_usd(target_model, in_t, out_t, c_t)
                resp = LLMResponse(
                    parsed=parsed,
                    raw_text=raw_text,
                    provider=self.provider,
                    model=target_model,
                    input_tokens=in_t,
                    output_tokens=out_t,
                    cached_tokens=c_t,
                    estimated_cost_usd=cost,
                    from_cache=False,
                )
                self._append_cache(ckey, resp)
                self.log_usage(case_id, call_kind, resp)
                return resp
            except Exception as exc:
                last_err = exc
                status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
                retryable = (status in (429, 500, 502, 503, 504)) or GeminiClient._is_retryable(exc)
                if not retryable or attempt == self.max_retries:
                    break
                delay = min(16.0, float(2 ** (attempt - 1)))
                if self._gemini_helper is not None:
                    self._gemini_helper._rate_limiter.notify_backoff(delay)
                time.sleep(delay)

        raise RuntimeError(redact_secrets(f"LLM call failed after {self.max_retries} attempts: {last_err}")) from last_err

    def inspect_creative_frames(
        self,
        ad_id: str,
        media_type: str,
        ad_meta: dict[str, Any],
        frame_items: list[dict[str, Any]],
        segment_windows: list[dict[str, Any]] | None = None,
        focus_question: str | None = None,
    ) -> LLMResponse:
        if self._gemini_helper is None:
            raise RuntimeError("Multimodal creative frame inspection requires GeminiClient with GEMINI_API_KEY.")
        return self._gemini_helper.inspect_creative_frames(
            ad_id=ad_id,
            media_type=media_type,
            ad_meta=ad_meta,
            frame_items=frame_items,
            segment_windows=segment_windows,
            focus_question=focus_question,
        )

    def generate_batch_json(
        self,
        system_prompt: str,
        batch_payload: dict[str, Any],
        case_ids: list[str],
        is_complex: bool = False,
        call_kind: str = "batch_synthesis",
    ) -> LLMResponse:
        if self._gemini_helper is None:
            raise RuntimeError("Batched JSON generation requires GeminiClient with GEMINI_API_KEY.")
        return self._gemini_helper.generate_batch_json(
            system_prompt=system_prompt,
            batch_payload=batch_payload,
            case_ids=case_ids,
            is_complex=is_complex,
            call_kind=call_kind,
        )

    def _post_json(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _dispatch_http(self, model_name: str, system_prompt: str, user_prompt: str) -> tuple[str, int, int, int]:
        if self.provider == "gemini":
            if self._gemini_helper is not None:
                raw_text, in_t, cand_t, think_t, c_t = self._gemini_helper._call_api_raw(
                    model_name, system_prompt, user_prompt
                )
                return raw_text, in_t, cand_t + think_t, c_t
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            body = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
            }
            data = self._post_json(url, {"x-goog-api-key": str(self.api_key)}, body)
            cands = data.get("candidates", [])
            if not cands:
                raise ValueError(f"Gemini returned no candidates: {data}")
            text = "".join(str(p.get("text", "")) for p in cands[0].get("content", {}).get("parts", []))
            meta = data.get("usageMetadata", {})
            in_t = int(meta.get("promptTokenCount", 0))
            out_t = int(meta.get("candidatesTokenCount", 0)) + int(meta.get("thoughtsTokenCount", 0))
            c_t = int(meta.get("cachedContentTokenCount", 0))
            return text, in_t, out_t, c_t

        if self.provider == "openai":
            url = "https://api.openai.com/v1/chat/completions"
            headers = {"Authorization": f"Bearer {self.api_key}"}
            body = {
                "model": model_name,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            data = self._post_json(url, headers, body)
            choices = data.get("choices", [])
            if not choices:
                raise ValueError(f"OpenAI returned no choices: {data}")
            text = str(choices[0].get("message", {}).get("content", ""))
            usage = data.get("usage", {})
            return (
                text,
                int(usage.get("prompt_tokens", 0)),
                int(usage.get("completion_tokens", 0)),
                int(usage.get("prompt_tokens_details", {}).get("cached_tokens", 0)),
            )

        if self.provider == "anthropic":
            url = "https://api.anthropic.com/v1/messages"
            headers = {"x-api-key": str(self.api_key), "anthropic-version": "2023-06-01"}
            body = {
                "model": model_name,
                "max_tokens": 2048,
                "temperature": 0.0,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            data = self._post_json(url, headers, body)
            text = "".join(
                str(b.get("text", ""))
                for b in data.get("content", [])
                if isinstance(b, dict) and b.get("type") == "text"
            )
            usage = data.get("usage", {})
            return (
                text,
                int(usage.get("input_tokens", 0)),
                int(usage.get("output_tokens", 0)),
                int(usage.get("cache_read_input_tokens", 0)),
            )

        raise ValueError(f"Unsupported provider: {self.provider}")
