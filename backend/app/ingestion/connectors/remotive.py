"""Remotive public remote jobs API connector."""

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


class RemotiveConnector(BaseConnector):
    """Fetches public remote jobs from `remotive.com/api/remote-jobs`."""

    source_name = "remotive"
    endpoint_url = "https://remotive.com/api/remote-jobs"

    def __init__(
        self,
        categories: list[str] | None = None,
        *,
        filter_tech_roles: bool = True,
    ) -> None:
        self.categories = categories or ["software-dev", "data", "devops-sysadmin"]
        self.filter_tech_roles = filter_tech_roles

    async def fetch_raw(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        seen_ids: set[str] = set()
        results: list[dict[str, Any]] = []
        for cat in self.categories:
            payload = await fetch_json_with_backoff(
                client,
                self.endpoint_url,
                params={"category": cat},
            )
            jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
            for item in jobs:
                if not isinstance(item, dict):
                    continue
                job_id = str(item.get("id") or "")
                if job_id and job_id not in seen_ids:
                    seen_ids.add(job_id)
                    results.append(item)
        return results

    def normalize(self, raw: dict[str, Any]) -> NormalizedJob | None:
        title = str(raw.get("title") or "").strip()
        external_id = str(raw.get("id") or "").strip()
        url = str(raw.get("url") or "").strip()
        company = str(raw.get("company_name") or "").strip()
        if not title or not external_id or not url or not company:
            return None

        category = str(raw.get("category") or "")
        if self.filter_tech_roles and not is_target_tech_role(title, category):
            return None

        description = clean_html_to_text(str(raw.get("description") or ""))
        if not description:
            description = f"{title} at {company}".strip()

        location = str(raw.get("candidate_required_location") or "Remote").strip() or "Remote"

        return NormalizedJob(
            source=self.source_name,
            external_id=external_id,
            company=company,
            title=title,
            description_raw=description,
            location=location,
            remote_type="remote",
            role_type=infer_role_type(title, description),
            seniority=infer_seniority(title),
            domain=infer_domain(title, description),
            posted_at=_parse_iso_dt(raw.get("publication_date")),
            url=url,
            dedupe_hash=compute_dedupe_hash(company, title, location),
        )
