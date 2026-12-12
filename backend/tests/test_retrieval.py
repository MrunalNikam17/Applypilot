"""Tests for reciprocal-rank fusion and retrieval ranking behavior."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import Job
from app.matching import retrieval
from app.matching.retrieval import reciprocal_rank_fusion, tokenize


def test_rrf_fuses_ranks_with_one_based_reciprocal_scores() -> None:
    fused = reciprocal_rank_fusion([["a", "b"], ["b", "c"]], k=60)
    scores = dict(fused)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["c"] == pytest.approx(1 / 62)
    assert [item for item, _ in fused] == ["b", "a", "c"]


def test_rrf_counts_each_item_once_per_ranking_and_honors_limit() -> None:
    fused = reciprocal_rank_fusion([["x", "x", "y"], ["y", "z"]], limit=2)
    assert [item for item, _ in fused] == ["y", "x"]
    assert dict(fused)["x"] == pytest.approx(1 / 61)


@pytest.mark.parametrize("k,limit", [(-1, 10), (60, -1)])
def test_rrf_rejects_negative_options(k: int, limit: int) -> None:
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["job"]], k=k, limit=limit)


def test_tokenizer_is_case_insensitive_and_preserves_technical_symbols() -> None:
    assert tokenize("Python, C++, Node.js & FastAPI") == [
        "python",
        "c++",
        "node.js",
        "fastapi",
    ]


def test_bm25_index_is_cached_and_rebuilt_when_job_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    settings = Settings(
        _env_file=None,
        retrieval_tech_only=False,
        retrieval_max_min_exp_years=None,
        retrieval_include_unknown_experience=False,
        retrieval_exclude_staff=False,
        retrieval_exclude_senior=False,
    )
    original_build = retrieval._build_bm25_model
    builds = 0

    def count_builds(documents: list[list[str]]) -> object:
        nonlocal builds
        builds += 1
        return original_build(documents)

    monkeypatch.setattr(retrieval, "_build_bm25_model", count_builds)
    monkeypatch.setattr(retrieval, "_BM25_INDEX_CACHE", {})
    with Session(engine) as db:
        job = Job(
            source="test",
            external_id="1",
            company="Example",
            title="Python Engineer",
            description_raw="Build Python services",
            is_tech=True,
            remote_type="onsite",
            role_type="sde",
            seniority="mid",
            domain="backend",
            min_exp=1.0,
            url="https://example.test/1",
            dedupe_hash="1",
        )
        db.add(job)
        db.commit()
        first_ids, _ = retrieval._rank_bm25(db, "Python", settings, 10)
        second_ids, _ = retrieval._rank_bm25(db, "services", settings, 10)
        assert first_ids == [job.id]
        assert second_ids == [job.id]
        assert builds == 1

        job.description_raw = "Build distributed Python services"
        job.updated_at = datetime.now(UTC)
        db.commit()
        retrieval._rank_bm25(db, "distributed", settings, 10)
        assert builds == 2
