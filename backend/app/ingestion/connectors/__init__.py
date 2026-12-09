"""Legal job-board API connectors."""

from app.ingestion.connectors.adzuna import AdzunaConnector
from app.ingestion.connectors.ashby import AshbyConnector
from app.ingestion.connectors.greenhouse import GreenhouseConnector
from app.ingestion.connectors.lever import LeverConnector
from app.ingestion.connectors.remotive import RemotiveConnector

__all__ = [
    "AdzunaConnector",
    "AshbyConnector",
    "GreenhouseConnector",
    "LeverConnector",
    "RemotiveConnector",
]
