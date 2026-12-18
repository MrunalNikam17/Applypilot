"""SQLAlchemy ORM models for ApplyPilot."""

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.db.base import Base


class VectorType(TypeDecorator[list[float]]):
    """pgvector on PostgreSQL, JSON fallback on non-Postgres dialects (e.g., SQLite tests)."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int = 384) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(JSON())


class StringListType(TypeDecorator[list[str]]):
    """PostgreSQL ARRAY(String) with JSON fallback for SQLite unit tests."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(ARRAY(String))
        return dialect.type_descriptor(JSON())


class JsonDictType(TypeDecorator[dict[str, Any]]):
    """PostgreSQL JSONB with JSON fallback for SQLite unit tests."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class Job(Base):
    """Normalized job posting ingested from legal job board APIs."""

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_jobs_source_external_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    company: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    description_raw: Mapped[str] = mapped_column(Text, nullable=False)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_tech: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    remote_type: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    role_type: Mapped[str] = mapped_column(String(32), nullable=False, default="other", index=True)
    seniority: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown", index=True
    )
    domain: Mapped[str] = mapped_column(String(32), nullable=False, default="other", index=True)
    min_exp: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_exp: Mapped[float | None] = mapped_column(Float, nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(VectorType(384), nullable=True)
    embedding_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dedupe_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    skills: Mapped[list["JobSkill"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class JobSkill(Base):
    """Canonical skill extracted for a job posting, tagged with extraction source."""

    __tablename__ = "job_skills"
    __table_args__ = (
        UniqueConstraint("job_id", "skill_canonical", "source", name="uq_job_skills_job_skill_src"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    skill_canonical: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="rule", index=True)

    job: Mapped["Job"] = relationship(back_populates="skills")


class SkillsTaxonomy(Base):
    """Canonical skills dictionary with aliases, category, and optional embedding."""

    __tablename__ = "skills_taxonomy"

    canonical: Mapped[str] = mapped_column(String(128), primary_key=True)
    aliases: Mapped[list[str]] = mapped_column(StringListType(), nullable=False, default=list)
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    embedding: Mapped[list[float] | None] = mapped_column(VectorType(384), nullable=True)
    embedding_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SkillStats(Base):
    """TECH-job document frequency and inverse-frequency weight per canonical skill."""

    __tablename__ = "skill_stats"
    __table_args__ = (
        CheckConstraint("tech_job_count >= 0", name="ck_skill_stats_nonnegative_job_count"),
        CheckConstraint("total_tech_jobs >= 0", name="ck_skill_stats_nonnegative_total"),
        CheckConstraint(
            "tech_job_count <= total_tech_jobs",
            name="ck_skill_stats_job_count_within_total",
        ),
    )

    skill_canonical: Mapped[str] = mapped_column(
        ForeignKey("skills_taxonomy.canonical", ondelete="CASCADE"), primary_key=True
    )
    tech_job_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_tech_jobs: Mapped[int] = mapped_column(Integer, nullable=False)
    idf_weight: Mapped[float] = mapped_column(Float, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Profile(Base):
    """Candidate resume and structured profile."""

    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    raw_resume_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    parsed_json: Mapped[dict[str, Any]] = mapped_column(
        JsonDictType(), nullable=False, default=dict
    )
    embedding: Mapped[list[float] | None] = mapped_column(VectorType(384), nullable=True)
    embedding_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_owner: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_ip: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    skills: Mapped[list["ProfileSkill"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan"
    )


class ProfileProjectEmbedding(Base):
    """Content-addressed embedding for one project in a candidate profile."""

    __tablename__ = "profile_project_embeddings"

    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True
    )
    project_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    embedding: Mapped[list[float]] = mapped_column(VectorType(384), nullable=False)
    embedding_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class ProfileSkill(Base):
    """Candidate skill linked to evidence references in the parsed profile."""

    __tablename__ = "profile_skills"
    __table_args__ = (
        UniqueConstraint("profile_id", "skill_canonical", name="uq_profile_skills_profile_skill"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    skill_canonical: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(32), nullable=False, default="intermediate")
    evidence_refs: Mapped[list[str]] = mapped_column(StringListType(), nullable=False, default=list)

    profile: Mapped["Profile"] = relationship(back_populates="skills")


class Match(Base):
    """Computed match score, component breakdown, and explanation for a profile-job pair."""

    __tablename__ = "matches"
    __table_args__ = (
        CheckConstraint(
            "explanation_source IS NULL OR explanation_source IN ('llm', 'template')",
            name="ck_matches_explanation_source",
        ),
        UniqueConstraint("profile_id", "job_id", name="uq_matches_profile_job"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    weights_version: Mapped[str] = mapped_column(
        String(64), nullable=False, default="legacy-v0", server_default="legacy-v0"
    )
    profile_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=""
    )
    components_json: Mapped[dict[str, Any]] = mapped_column(
        JsonDictType(), nullable=False, default=dict
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    explanation_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MatchRecomputeStatus(Base):
    """Per-profile progress record for background match recomputation."""

    __tablename__ = "match_recompute_status"

    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="idle")
    processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Application(Base):
    """Candidate application tracker entry and tailored artifacts."""

    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("profile_id", "job_id", name="uq_applications_profile_job"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="saved", index=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tailored_artifacts: Mapped[dict[str, Any]] = mapped_column(
        JsonDictType(), nullable=False, default=dict
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Label(Base):
    """Human relevance judgment (0/1/2) used for matching evaluation."""

    __tablename__ = "labels"
    __table_args__ = (
        UniqueConstraint("profile_id", "job_id", name="uq_labels_profile_job"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    relevance: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    labeled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LabelRecheck(Base):
    """Second, blind relevance judgment stored separately from the original label."""

    __tablename__ = "label_rechecks"
    __table_args__ = (
        UniqueConstraint("profile_id", "job_id", name="uq_label_rechecks_profile_job"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    relevance: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    relabeled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FrozenTestLabel(Base):
    """Isolated frozen-test sample; these rows never join the training Label table."""

    __tablename__ = "frozen_test_labels"
    __table_args__ = (
        CheckConstraint(
            "relevance IS NULL OR relevance IN (0, 1, 2)",
            name="ck_frozen_test_labels_relevance",
        ),
        UniqueConstraint("profile_id", "job_id", name="uq_frozen_test_labels_profile_job"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    relevance: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    sampled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    labeled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabelSkip(Base):
    """Persist explicit label-tool skips so resumed sessions do not repeat jobs."""

    __tablename__ = "label_skips"

    profile_id: Mapped[int] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
    )
    skipped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IngestionRun(Base):
    """Tracks connector ingestion runs and deduplication statistics."""

    __tablename__ = "ingestion_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    fetched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_duplicate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IngestionBoardRun(Base):
    """Tracks resumable progress and counters for one board within an ingestion run."""

    __tablename__ = "ingestion_board_runs"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "connector_key",
            name="uq_ingestion_board_runs_run_connector",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    connector_key: Mapped[str] = mapped_column(String(128), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    fetched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_duplicate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_calls_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_fallback_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
