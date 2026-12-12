"""Tests for reciprocal-rank fusion and retrieval ranking behavior."""

from __future__ import annotations

import pytest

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
