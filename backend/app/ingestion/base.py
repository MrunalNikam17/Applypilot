"""Common ingestion connector interface and resilient HTTP helper."""

from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.core.logging import get_logger
from app.ingestion.schemas import NormalizedJob

logger = get_logger(__name__)

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


async def fetch_json_with_backoff(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    max_retries: int = 3,
    base_delay: float = 1.0,
) -> Any:
    """GET JSON with exponential backoff + jitter on transient HTTP or network errors."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = await client.get(url, params=params, headers=headers)
            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < max_retries:
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = float(retry_after)
                else:
                    delay = base_delay * (2**attempt) + random.uniform(0.0, 0.5)
                logger.warning(
                    "Retryable HTTP status from %s (%s); sleeping %.2fs",
                    url,
                    resp.status_code,
                    delay,
                )
                await asyncio.sleep(delay)
                continue
            resp.raise_for_status()
            return resp.json()
        except httpx.RequestError as exc:
            last_exc = exc
            if attempt >= max_retries:
                raise
            delay = base_delay * (2**attempt) + random.uniform(0.0, 0.5)
            logger.warning("Request error on %s (%s); retrying in %.2fs", url, exc, delay)
            await asyncio.sleep(delay)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Failed to fetch JSON from {url}")


class BaseConnector(ABC):
    """Abstract base class implemented by all legal job-board connectors."""

    source_name: str

    @property
    def connector_key(self) -> str:
        """Return a stable identity for resumable progress tracking."""
        return self.source_name

    @abstractmethod
    async def fetch_raw(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        """Fetch raw job dictionaries from the upstream API."""

    @abstractmethod
    def normalize(self, raw: dict[str, Any]) -> NormalizedJob | None:
        """Convert one raw job payload into a NormalizedJob, or None to skip."""

    async def fetch_normalized(self, client: httpx.AsyncClient) -> list[NormalizedJob]:
        """Fetch raw records and normalize all valid target jobs."""
        raw_items = await self.fetch_raw(client)
        normalized: list[NormalizedJob] = []
        for item in raw_items:
            job = self.normalize(item)
            if job is not None:
                normalized.append(job)
        return normalized
