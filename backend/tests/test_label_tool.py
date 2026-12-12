"""Tests for stratified, resumable human-label sampling."""

from __future__ import annotations

import pytest
from scripts.label_tool import (
    LabelCandidate,
    _prompt,
    save_label,
    save_skip,
    stratified_label_sample,
    undo_label,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import Job, Label, LabelSkip, Profile


def _candidates(count: int) -> list[LabelCandidate]:
    return [
        LabelCandidate(
            job_id=index,
            score=float(count - index),
            title=f"Engineer {index}",
            company=f"Company {index % 4}",
            location="India",
            domain=f"domain-{index % 3}",
            location_bucket=(
                "india",
                "remote",
                "outside_india_onsite",
            )[index % 3],
            remote_type="onsite",
            min_exp=None,
            max_exp=None,
            seniority="unknown",
            required_skills=("Python",),
        )
        for index in range(count)
    ]


def test_stratified_sample_respects_score_ranges_and_approximate_ratio() -> None:
    sample = stratified_label_sample(_candidates(100), 20)
    high_score_ids = {candidate.job_id for candidate in _candidates(100)[:30]}
    high_count = sum(candidate.job_id in high_score_ids for candidate in sample)

    assert len(sample) == 20
    assert high_count == 12
    assert len({candidate.job_id for candidate in sample}) == 20
    assert len({candidate.company for candidate in sample}) > 1
    assert len({candidate.domain for candidate in sample}) > 1
    assert len({candidate.location_bucket for candidate in sample}) == 3


def test_stratified_sample_handles_small_or_empty_candidate_sets() -> None:
    assert stratified_label_sample([], 5) == []
    assert stratified_label_sample(_candidates(2), 10) == _candidates(2)
    with pytest.raises(ValueError, match="nonnegative"):
        stratified_label_sample(_candidates(2), -1)


def test_label_prompt_shows_saved_count_and_experience_without_score(capsys) -> None:
    candidate = _candidates(1)[0]
    _prompt(candidate, 8, 10)
    output = capsys.readouterr().out

    assert "Labeled: 8 / 10" in output
    assert "min_exp=Unknown, max_exp=Unknown" in output
    assert "seniority=unknown" in output
    assert "remote_type: onsite" in output
    assert str(candidate.score) not in output


def test_labels_skips_and_undo_persist_without_repeating_jobs() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        profile = Profile(user_id="label-profile", raw_resume_text="", parsed_json={})
        job = Job(
            source="test",
            external_id="label-job",
            company="Example",
            title="Engineer",
            description_raw="",
            is_tech=True,
            remote_type="onsite",
            role_type="sde",
            seniority="mid",
            domain="backend",
            url="https://example.test/label",
            dedupe_hash="label-job",
        )
        db.add_all([profile, job])
        db.commit()

        save_label(db, profile.id, job.id, 2)
        with pytest.raises(ValueError, match="already has"):
            save_label(db, profile.id, job.id, 1)
        assert undo_label(db, profile.id, job.id) is True
        assert db.scalar(select(Label)) is None

        save_skip(db, profile.id, job.id)
        save_skip(db, profile.id, job.id)
        assert db.get(LabelSkip, (profile.id, job.id)) is not None
        with pytest.raises(ValueError, match="nonrelevant|Relevance"):
            save_label(db, profile.id, job.id, 3)
