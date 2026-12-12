"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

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

    # Embeddings
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5")
    embedding_dim: int = Field(default=384)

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
