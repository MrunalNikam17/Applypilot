"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for ApplyPilot services and pipelines."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database & Redis
    database_url: str = Field(
        default="postgresql+psycopg://applypilot:applypilot@localhost:5432/applypilot"
    )
    redis_url: str = Field(default="redis://localhost:6379/0")
    cors_allowed_origins: str = "http://localhost:5173"

    # Embeddings
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5")
    embedding_dim: int = Field(default=384)

    # Retrieval pre-filters; seniority is only a coarse gate before experience scoring.
    retrieval_tech_only: bool = True
    retrieval_location_bucket: Literal[
        "all", "india", "remote", "outside_india_onsite", "global"
    ] = "all"
    retrieval_target_domains: str = "ai_ml,data,backend,fullstack"
    retrieval_max_min_exp_years: float | None = Field(default=2.0, ge=0.0, le=30.0)
    retrieval_include_unknown_experience: bool = True
    retrieval_exclude_staff: bool = True
    retrieval_exclude_senior: bool = True
    retrieval_senior_min_exp_override: float = Field(default=3.0, ge=0.0, le=30.0)
    retrieval_reranker_enabled: bool = False
    retrieval_reranker_model: str = "BAAI/bge-reranker-base"

    # Match scoring
    match_idf_min_weight: float = Field(default=0.5, ge=0.0)
    match_idf_max_weight: float = Field(default=3.0, ge=0.0)
    match_skill_semantic_threshold: float = Field(default=0.95, ge=0.0, le=1.0)
    match_weights_version: str = Field(default="v2", min_length=1, max_length=32)
    match_weights_file: Path | None = None
    match_score_mode: Literal["skill_match", "legacy"] = "skill_match"
    match_skill_calibration_file: Path = Path("data/skill_match_calibration_v2.json")
    match_required_skill_weight: float = Field(default=0.45, ge=0.0)
    match_nice_to_have_weight: float = Field(default=0.25, ge=0.0)
    match_semantic_weight: float = Field(default=0.15, ge=0.0)
    match_level_weight: float = Field(default=0.10, ge=0.0)
    match_location_weight: float = Field(default=0.05, ge=0.0)
    match_candidate_min_experience_years: float = Field(default=0.0, ge=0.0, le=30.0)
    match_candidate_max_experience_years: float = Field(default=1.0, ge=0.0, le=30.0)
    match_candidate_has_internship: bool = True
    match_location_india_weight: float = Field(default=1.0, ge=0.0, le=1.0)
    match_location_remote_weight: float = Field(default=0.75, ge=0.0, le=1.0)
    match_location_global_weight: float = Field(default=0.25, ge=0.0, le=1.0)
    match_strong_band_threshold: float = Field(default=60.0, ge=0.0, le=100.0)
    match_moderate_band_threshold: float = Field(default=30.0, ge=0.0, le=100.0)

    # Public deployment safety & visitor limits
    environment: Literal["local", "staging", "production"] = "local"
    public_demo: bool = False
    public_llm_enabled: bool = False
    public_profile_editing_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=60, ge=1)
    rate_limit_per_profile_per_minute: int = Field(default=60, ge=1)
    max_profiles_per_ip_per_day: int = Field(default=20, ge=1)
    visitor_profile_ttl_days: int = Field(default=14, ge=1)

    # LLM Provider (OpenAI-compatible; defaults to Groq)
    llm_base_url: str = Field(default="https://api.groq.com/openai/v1")
    groq_api_key: str = Field(default="")
    llm_api_key: str = Field(default="")
    llm_extraction_model: str = Field(default="qwen/qwen3.8-27b")
    llm_reasoning_model: str = Field(default="openai/gpt-oss-120b")
    llm_timeout_seconds: float = Field(default=30.0)
    llm_max_retries: int = Field(default=1)
    llm_enable_extraction: bool = Field(default=True)

    # Adzuna API
    adzuna_app_id: str = Field(default="")
    adzuna_app_key: str = Field(default="")
    adzuna_country: str = Field(default="in")
    adzuna_max_pages: int = Field(default=10)

    # Ingestion
    ingest_concurrency: int = Field(default=6)
    ingest_request_timeout: float = Field(default=20.0)
    ingest_log_level: str = Field(default="INFO")
    llm_max_calls_per_run: int = Field(default=100, ge=0)
    companies_config_path: Path = Field(default=Path("data/companies.yaml"))
    taxonomy_config_path: Path = Field(default=Path("data/skills_taxonomy.yaml"))

    @property
    def effective_llm_api_key(self) -> str:
        """Return configured LLM API key, falling back from LLM_API_KEY to GROQ_API_KEY."""
        return self.llm_api_key or self.groq_api_key

    @property
    def adzuna_configured(self) -> bool:
        """Whether Adzuna API credentials are available."""
        return bool(self.adzuna_app_id and self.adzuna_app_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
