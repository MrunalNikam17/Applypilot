"""Adzuna Jobs API connector (skips gracefully when credentials are absent)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from app.core.logging import get_logger
from app.ingestion.base import BaseConnector, fetch_json_with_backoff
from app.ingestion.schemas import (
    NormalizedJob,
    clean_html_to_text,
    compute_dedupe_hash,
    infer_domain,
    infer_remote_type,
    infer_role_type,
    infer_seniority,
    is_target_tech_role,
)

logger = get_logger(__name__)

_DEFAULT_QUERIES = [
    "machine learning",
    "data scientist",
    "software engineer",
    "python developer",
    "ai intern",
]


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class AdzunaConnector(BaseConnector):
    """Fetches jobs from Adzuna API (`api.adzuna.com/v1/api/jobs/{country}/search/{page}`)."""

    source_name = "adzuna"

    def __init__(
        self,
        app_id: str,
        app_key: str,
        *,
        country: str = "in",
        queries: list[str] | None = None,
        max_pages: int = 2,
        results_per_page: int = 50,
        filter_tech_roles: bool = True,
    ) -> None:
        self.app_id = app_id.strip()
        self.app_key = app_key.strip()
        self.country = country
        self.queries = queries or _DEFAULT_QUERIES
        self.max_pages = max_pages
        self.results_per_page = results_per_page
        self.filter_tech_roles = filter_tech_roles

    @property
    def is_configured(self) -> bool:
        """Whether Adzuna credentials are present."""
        return bool(self.app_id and self.app_key)

    async def fetch_raw(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        if not self.is_configured:
            logger.info(
                "Skipping Adzuna connector: ADZUNA_APP_ID / ADZUNA_APP_KEY not configured. "
                "Register at https://developer.adzuna.com/ to enable."
            )
            return []

        all_results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for query in self.queries:
            for page in range(1, self.max_pages + 1):
                url = f"https://api.adzuna.com/v1/api/jobs/{self.country}/search/{page}"
                payload = await fetch_json_with_backoff(
                    client,
                    url,
                    params={
                        "app_id": self.app_id,
                        "app_key": self.app_key,
                        "what": query,
                        "results_per_page": self.results_per_page,
                    },
                )
                results = payload.get("results", []) if isinstance(payload, dict) else []
                if not results:
                    break
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    item_id = str(item.get("id") or "")
                    if item_id and item_id not in seen_ids:
                        seen_ids.add(item_id)
                        all_results.append(item)
        return all_results

    def normalize(self, raw: dict[str, Any]) -> NormalizedJob | None:
        title = str(raw.get("title") or "").strip()
        external_id = str(raw.get("id") or "").strip()
        url = str(raw.get("redirect_url") or "").strip()
        if not title or not external_id or not url:
            return None

        raw_cat = raw.get("category")
        category: dict[str, Any] = raw_cat if isinstance(raw_cat, dict) else {}
        cat_label = str(category.get("label") or "")
        if self.filter_tech_roles and not is_target_tech_role(title, cat_label):
            return None

        raw_comp = raw.get("company")
        comp_obj: dict[str, Any] = raw_comp if isinstance(raw_comp, dict) else {}
        company = str(comp_obj.get("display_name") or "Unknown").strip()

        raw_loc = raw.get("location")
        loc_obj: dict[str, Any] = raw_loc if isinstance(raw_loc, dict) else {}
        location = str(loc_obj.get("display_name") or "").strip() or None

        description = clean_html_to_text(str(raw.get("description") or ""))
        if not description:
            description = f"{title} at {company}".strip()

        return NormalizedJob(
            source=self.source_name,
            external_id=external_id,
            company=company,
            title=title,
            description_raw=description,
            location=location,
            remote_type=infer_remote_type(title, location, description),
            role_type=infer_role_type(title, description),
            seniority=infer_seniority(title),
            domain=infer_domain(title, description),
            posted_at=_parse_iso_dt(raw.get("created")),
            url=url,
            dedupe_hash=compute_dedupe_hash(company, title, location),
        )
