"""Company board configuration loader and connector factory."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.core.config import get_settings
from app.ingestion.base import BaseConnector
from app.ingestion.connectors.ashby import AshbyConnector
from app.ingestion.connectors.greenhouse import GreenhouseConnector
from app.ingestion.connectors.lever import LeverConnector


@dataclass(frozen=True)
class CompanyBoard:
    """Single company board entry from data/companies.yaml."""

    name: str
    ats: str
    slug: str
    region: str = "global"


def resolve_config_path(path: Path | str | None = None) -> Path:
    """Resolve config file path whether called from repo root or backend/."""
    target = Path(path) if path is not None else get_settings().companies_config_path
    if not target.is_absolute() and not target.exists():
        candidate = Path(__file__).resolve().parents[3] / target
        if candidate.exists():
            return candidate
    return target


def load_companies(path: Path | str | None = None) -> list[CompanyBoard]:
    """Load configured ATS company boards from YAML."""
    resolved = resolve_config_path(path)
    with resolved.open("r", encoding="utf-8") as f:
        payload: dict[str, Any] = yaml.safe_load(f) or {}

    boards: list[CompanyBoard] = []
    for item in payload.get("companies", []):
        boards.append(
            CompanyBoard(
                name=str(item["name"]).strip(),
                ats=str(item["ats"]).strip().lower(),
                slug=str(item["slug"]).strip(),
                region=str(item.get("region", "global")).strip(),
            )
        )
    return boards


def build_board_connector(
    board: CompanyBoard,
    *,
    filter_tech_roles: bool = True,
) -> BaseConnector:
    """Instantiate the appropriate ATS connector for a CompanyBoard."""
    if board.ats == "greenhouse":
        return GreenhouseConnector(
            board.slug, board.name, filter_tech_roles=filter_tech_roles
        )
    if board.ats == "lever":
        return LeverConnector(board.slug, board.name, filter_tech_roles=filter_tech_roles)
    if board.ats == "ashby":
        return AshbyConnector(board.slug, board.name, filter_tech_roles=filter_tech_roles)
    raise ValueError(f"Unsupported ATS provider: {board.ats}")
