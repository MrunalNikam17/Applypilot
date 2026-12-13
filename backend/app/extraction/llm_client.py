"""Provider-agnostic OpenAI-compatible LLM client with JSON validation, retries, and Redis cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from redis import Redis

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)


class LLMClientError(RuntimeError):
    """Raised when an LLM call fails after retries or returns invalid JSON."""


class LLMRateLimitError(LLMClientError):
    """Raised when the provider continues rate-limiting after configured retries."""


class LLMClient:
    """Async OpenAI-compatible chat-completions client supporting Groq and other providers."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        default_model: str | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        redis_client: Redis | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.llm_base_url).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.effective_llm_api_key
        self.default_model = default_model or settings.llm_extraction_model
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.llm_timeout_seconds
        )
        self.max_retries = max_retries if max_retries is not None else settings.llm_max_retries
        self.redis_client = redis_client

    @property
    def is_configured(self) -> bool:
        """Whether an API key is available."""
        return bool(self.api_key)

    def _cache_key(self, model: str, system_prompt: str, user_prompt: str, schema_name: str) -> str:
        digest = hashlib.sha256(
            f"{model}|{schema_name}|{system_prompt}|{user_prompt}".encode()
        ).hexdigest()
        return f"applypilot:llm:v1:{model}:{digest}"

    def _get_cached(self, key: str) -> str | None:
        if self.redis_client is None:
            return None
        try:
            raw = self.redis_client.get(key)
            if isinstance(raw, bytes):
                return raw.decode("utf-8")
            if isinstance(raw, str):
                return raw
        except Exception as exc:  # pragma: no cover - fail-open cache
            logger.warning("Redis cache read failed: %s", exc)
        return None

    def _set_cached(self, key: str, value: str, ttl_seconds: int = 86400 * 14) -> None:
        if self.redis_client is None:
            return
        try:
            self.redis_client.setex(key, ttl_seconds, value)
        except Exception as exc:  # pragma: no cover - fail-open cache
            logger.warning("Redis cache write failed: %s", exc)

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        model: str | None = None,
        temperature: float = 0.0,
        client: httpx.AsyncClient | None = None,
    ) -> TModel:
        """Call chat completions and validate JSON output into `response_model`."""
        if not self.is_configured:
            raise LLMClientError("LLM API key is not configured.")

        chosen_model = model or self.default_model
        cache_key = self._cache_key(
            chosen_model, system_prompt, user_prompt, response_model.__name__
        )
        cached = self._get_cached(cache_key)
        if cached is not None:
            try:
                return response_model.model_validate_json(cached)
            except ValidationError:
                pass

        owns_client = client is None
        http = client or httpx.AsyncClient(timeout=self.timeout_seconds)
        try:
            url = f"{self.base_url}/chat/completions"
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": chosen_model,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }

            last_error: Exception | None = None
            for attempt in range(self.max_retries + 1):
                t0 = time.perf_counter()
                try:
                    resp = await http.post(url, headers=headers, json=payload)
                    if resp.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                        retry_after = resp.headers.get("Retry-After")
                        raw_delay = (
                            float(retry_after)
                            if retry_after and retry_after.isdigit()
                            else (1.5 * (2**attempt) + random.uniform(0.0, 0.5))
                        )
                        delay = min(raw_delay, 6.0)
                        logger.warning(
                            "LLM HTTP %s on attempt %d; backing off %.2fs",
                            resp.status_code,
                            attempt + 1,
                            delay,
                        )
                        await asyncio.sleep(delay)
                        continue

                    resp.raise_for_status()
                    data = resp.json()
                    content = str(data["choices"][0]["message"]["content"]).strip()
                    # Strip markdown code fences if a provider wraps JSON
                    if content.startswith("```"):
                        content = content.strip("`")
                        if content.lower().startswith("json"):
                            content = content[4:].strip()
                    parsed = response_model.model_validate_json(content)
                    self._set_cached(cache_key, parsed.model_dump_json())
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    logger.debug(
                        "LLM JSON extraction succeeded",
                        extra={
                            "extra": {"model": chosen_model, "latency_ms": round(elapsed_ms, 1)}
                        },
                    )
                    return parsed
                except httpx.HTTPStatusError as exc:
                    last_error = exc
                    # Do not retry permanent 4xx client errors (except 429 handled above)
                    if 400 <= exc.response.status_code < 500 and exc.response.status_code != 429:
                        raise LLMClientError(
                            f"LLM non-retryable HTTP {exc.response.status_code}: {exc}"
                        ) from exc
                    if attempt >= self.max_retries:
                        if exc.response.status_code == 429:
                            raise LLMRateLimitError(
                                f"LLM rate limit persisted after retries: {exc}"
                            ) from exc
                        break
                    delay = 1.0 * (2**attempt) + random.uniform(0.0, 0.4)
                    logger.warning(
                        "LLM attempt %d failed (%s); retrying in %.2fs",
                        attempt + 1,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
                except (
                    httpx.HTTPError,
                    KeyError,
                    IndexError,
                    json.JSONDecodeError,
                    ValidationError,
                ) as exc:
                    last_error = exc
                    if attempt >= self.max_retries:
                        break
                    delay = 1.0 * (2**attempt) + random.uniform(0.0, 0.4)
                    logger.warning(
                        "LLM attempt %d failed (%s); retrying in %.2fs",
                        attempt + 1,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)

            raise LLMClientError(f"LLM extraction failed after retries: {last_error}")
        finally:
            if owns_client:
                await http.aclose()
