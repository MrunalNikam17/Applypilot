"""Greenhouse public job-board API connector."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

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


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class GreenhouseConnector(BaseConnector):
    """Fetches public jobs from `boards-api.greenhouse.io/v1/boards/{token}/jobs`."""

    source_name = "greenhouse"

    def __init__(
        self,
        board_token: str,
        company_name: str,
        *,
        filter_tech_roles: bool = True,
    ) -> None:
        self.board_token = board_token
        self.company_name = company_name
        self.filter_tech_roles = filter_tech_roles

    @property
    def connector_key(self) -> str:
        return f"{self.source_name}:{self.board_token}"

    @property
    def endpoint_url(self) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{self.board_token}/jobs"

    async def fetch_raw(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        payload = await fetch_json_with_backoff(
            client,
            self.endpoint_url,
            params={"content": "true"},
        )
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
        return [j for j in jobs if isinstance(j, dict)]

    def normalize(self, raw: dict[str, Any]) -> NormalizedJob | None:
        title = str(raw.get("title") or "").strip()
        external_id = str(raw.get("id") or "").strip()
        url = str(raw.get("absolute_url") or "").strip()
        if not title or not external_id or not url:
            return None

        departments = raw.get("departments") or []
        dept_names = " ".join(
            str(d.get("name", "")) for d in departments if isinstance(d, dict)
        ).strip()
        if self.filter_tech_roles and not is_target_tech_role(title, dept_names):
            return None

        description = clean_html_to_text(raw.get("content"))
        if not description:
            description = f"{title} at {self.company_name}".strip()

        loc_obj = raw.get("location")
        location = (
            str(loc_obj.get("name")).strip()
            if isinstance(loc_obj, dict) and loc_obj.get("name")
            else None
        )
        posted_at = _parse_iso_dt(raw.get("first_published") or raw.get("updated_at"))

        return NormalizedJob(
            source=self.source_name,
            external_id=f"{self.board_token}:{external_id}",
            company=self.company_name,
            title=title,
            description_raw=description,
            location=location,
            remote_type=infer_remote_type(title, location, description),
            role_type=infer_role_type(title, description),
            seniority=infer_seniority(title),
            domain=infer_domain(title, description),
            posted_at=posted_at,
            url=url,
            dedupe_hash=compute_dedupe_hash(self.company_name, title, location),
        )
