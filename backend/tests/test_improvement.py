"""Tests for demand-first ranking of honest skill improvement suggestions."""

from __future__ import annotations

import pytest

from app.matching.improvement import rank_missing_skill_suggestions


def test_demand_ranks_above_idf_and_idf_breaks_demand_ties() -> None:
    suggestions = rank_missing_skill_suggestions(
        [
            {"canonical": "Skill A", "required": True},
            {"canonical": "Skill B", "required": True},
            {"canonical": "Skill C", "required": True},
            {"canonical": "Nice Skill", "required": False},
        ],
        {"Skill A": 8, "Skill B": 8, "Skill C": 9, "Nice Skill": 100},
        {"Skill A": 0.8, "Skill B": 2.0, "Skill C": 0.5, "Nice Skill": 3.0},
    )

    assert [item["canonical"] for item in suggestions] == ["Skill C", "Skill B", "Skill A"]
    assert all("documented evidence" in item["suggestion"] for item in suggestions)
    assert all("claim" not in item["suggestion"].casefold() for item in suggestions)


def test_suggestions_limit_and_empty_required_skills() -> None:
    missing = [
        {"canonical": "Python", "required": True},
        {"canonical": "Redis", "required": True},
    ]
    weights = {"Python": 1.0, "Redis": 1.0}

    assert len(
        rank_missing_skill_suggestions(
            missing, {"Python": 1, "Redis": 0}, weights, limit=1
        )
    ) == 1
    assert rank_missing_skill_suggestions(
        [{"canonical": "Python", "required": False}], {}, weights
    ) == []
    with pytest.raises(ValueError, match="nonnegative"):
        rank_missing_skill_suggestions(missing, {}, weights, limit=-1)
