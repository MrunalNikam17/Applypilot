"""Ashby public job-board API connector."""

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


class AshbyConnector(BaseConnector):
    """Fetches public postings from `api.ashbyhq.com/posting-api/job-board/{slug}`."""

    source_name = "ashby"

    def __init__(
        self,
        board_slug: str,
        company_name: str,
        *,
        filter_tech_roles: bool = True,
    ) -> None:
        self.board_slug = board_slug
        self.company_name = company_name
        self.filter_tech_roles = filter_tech_roles

    @property
    def connector_key(self) -> str:
        return f"{self.source_name}:{self.board_slug}"

    @property
    def endpoint_url(self) -> str:
        return f"https://api.ashbyhq.com/posting-api/job-board/{self.board_slug}"

    async def fetch_raw(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        payload = await fetch_json_with_backoff(client, self.endpoint_url)
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
        return [j for j in jobs if isinstance(j, dict)]

    def normalize(self, raw: dict[str, Any]) -> NormalizedJob | None:
        if raw.get("isListed") is False:
            return None

        title = str(raw.get("title") or "").strip()
        external_id = str(raw.get("id") or "").strip()
        url = str(raw.get("jobUrl") or raw.get("applyUrl") or "").strip()
        if not title or not external_id or not url:
            return None

        department = str(raw.get("department") or raw.get("team") or "").strip()
        if self.filter_tech_roles and not is_target_tech_role(title, department):
            return None

        description = str(raw.get("descriptionPlain") or "").strip()
        if not description and raw.get("descriptionHtml"):
            description = clean_html_to_text(str(raw["descriptionHtml"]))
        if not description:
            description = f"{title} at {self.company_name}".strip()

        location = str(raw.get("location") or "").strip() or None
        is_remote = raw.get("isRemote")
        workplace_type = str(raw.get("workplaceType") or "").lower()
        if workplace_type in {"remote", "hybrid", "onsite"}:
            remote_type = workplace_type
        elif is_remote is True:
            remote_type = "remote"
        else:
            remote_type = infer_remote_type(title, location, description)

        return NormalizedJob(
            source=self.source_name,
            external_id=f"{self.board_slug}:{external_id}",
            company=self.company_name,
            title=title,
            description_raw=description,
            location=location,
            remote_type=remote_type,
            role_type=infer_role_type(title, description),
            seniority=infer_seniority(title),
            domain=infer_domain(title, description),
            posted_at=_parse_iso_dt(raw.get("publishedAt")),
            url=url,
            dedupe_hash=compute_dedupe_hash(self.company_name, title, location),
        )
