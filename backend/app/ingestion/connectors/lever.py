"""Lever public postings API connector."""

from __future__ import annotations

from datetime import UTC, datetime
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


class LeverConnector(BaseConnector):
    """Fetches public postings from `api.lever.co/v0/postings/{slug}?mode=json`."""

    source_name = "lever"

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
        return f"https://api.lever.co/v0/postings/{self.board_slug}"

    async def fetch_raw(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        payload = await fetch_json_with_backoff(
            client,
            self.endpoint_url,
            params={"mode": "json"},
        )
        if not isinstance(payload, list):
            return []
        return [item for item in payload if isinstance(item, dict)]

    def normalize(self, raw: dict[str, Any]) -> NormalizedJob | None:
        title = str(raw.get("text") or "").strip()
        external_id = str(raw.get("id") or "").strip()
        url = str(raw.get("hostedUrl") or raw.get("applyUrl") or "").strip()
        if not title or not external_id or not url:
            return None

        raw_categories = raw.get("categories")
        categories: dict[str, Any] = raw_categories if isinstance(raw_categories, dict) else {}
        department = " ".join(
            str(categories.get(k) or "") for k in ("department", "team")
        ).strip()
        if self.filter_tech_roles and not is_target_tech_role(title, department):
            return None

        parts: list[str] = []
        if raw.get("descriptionPlain"):
            parts.append(str(raw["descriptionPlain"]).strip())
        elif raw.get("description"):
            parts.append(clean_html_to_text(str(raw["description"])))

        for section in raw.get("lists") or []:
            if isinstance(section, dict):
                heading = str(section.get("text") or "").strip()
                content = clean_html_to_text(str(section.get("content") or ""))
                if heading:
                    parts.append(heading)
                if content:
                    parts.append(content)

        if raw.get("additionalPlain"):
            parts.append(str(raw["additionalPlain"]).strip())
        elif raw.get("additional"):
            parts.append(clean_html_to_text(str(raw["additional"])))

        description = "\n\n".join(p for p in parts if p).strip()
        if not description:
            description = f"{title} at {self.company_name}".strip()

        location = str(categories.get("location") or "").strip() or None
        workplace_type = str(raw.get("workplaceType") or "").lower()
        if workplace_type in {"remote", "hybrid", "onsite"}:
            remote_type = workplace_type
        else:
            remote_type = infer_remote_type(title, location, description)

        created_ms = raw.get("createdAt")
        posted_at: datetime | None = None
        if isinstance(created_ms, (int, float)) and created_ms > 0:
            posted_at = datetime.fromtimestamp(created_ms / 1000.0, tz=UTC)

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
            posted_at=posted_at,
            url=url,
            dedupe_hash=compute_dedupe_hash(self.company_name, title, location),
        )
