"""Tests for the isolated frozen test sample."""

from __future__ import annotations

import pytest
from scripts.freeze_test_set import select_frozen_jobs
from scripts.label_tool import save_frozen_label
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import FrozenTestLabel, Job, Label, Profile


def test_frozen_sampler_is_reproducible_and_oversamples_both_strata() -> None:
    candidates = [
        (
            index,
            "india" if index < 25 else "remote",
            "new_grad" if index % 2 == 0 else "mid",
        )
        for index in range(50)
    ]

    sample = select_frozen_jobs(candidates)

    assert sample == select_frozen_jobs(candidates)
    assert len(sample) == len(set(sample)) == 40
    by_id = {job_id: (bucket, level) for job_id, bucket, level in candidates}
    assert sum(by_id[job_id][0] == "india" for job_id in sample) >= 20
    assert sum(by_id[job_id][1] == "new_grad" for job_id in sample) >= 20


def test_frozen_label_is_stored_separately_from_training_label() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        profile = Profile(user_id="frozen-profile", raw_resume_text="", parsed_json={})
        job = Job(
            source="test",
            external_id="frozen-job",
            company="Example",
            title="Engineer",
            description_raw="",
            is_tech=True,
            remote_type="onsite",
            role_type="sde",
            seniority="new_grad",
            domain="backend",
            url="https://example.test/frozen",
            dedupe_hash="frozen-job",
        )
        db.add_all([profile, job])
        db.commit()
        db.add(FrozenTestLabel(profile_id=profile.id, job_id=job.id))
        db.commit()

        save_frozen_label(db, profile.id, job.id, 2)

        frozen = db.scalar(select(FrozenTestLabel))
        assert frozen is not None and frozen.relevance == 2
        assert db.scalar(select(Label)) is None
        with pytest.raises(ValueError, match="already has"):
            save_frozen_label(db, profile.id, job.id, 1)
