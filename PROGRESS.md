# ApplyPilot Progress

## Audit - 2026-12-10

### Done
- Repository initialized on `main`; working tree has three modified Phase 1 files:
  - `backend/app/extraction/taxonomy.py`
  - `backend/app/ingestion/schemas.py`
  - `backend/tests/test_taxonomy.py`
- Repo tree inspected through two levels.
- Docker Compose is running:
  - `applypilot-postgres`: healthy
  - `applypilot-redis`: healthy
- Ruff: all checks passed.
- Mypy: no issues in 33 source files.
- Pytest: 15 tests collected and passed.
- Alembic `upgrade head` completed.
- Postgres has 10 application/migration tables:
  - `alembic_version`
  - `applications`
  - `ingestion_runs`
  - `job_skills`
  - `jobs`
  - `labels`
  - `matches`
  - `profile_skills`
  - `profiles`
  - `skills_taxonomy`
- Baseline Postgres counts:
  - `jobs`: 99
  - `job_skills`: 627
  - `job_skills` source `rule`: 506
  - `job_skills` source `llm`: 121
  - `ingestion_runs`: 5
- Latest ingestion run rows show 99 jobs inserted from an earlier Greenhouse stage; Lever, Ashby, Remotive, and Adzuna rows are fetch summaries but no inserted/updated counts were recorded in the latest run.
- Company validation: 73/73 live boards, 0 dead/empty, 13,040 raw jobs configured.
- Python byte-compilation completed without syntax errors.
- No TODO, FIXME, or NotImplemented stubs found.

### Partial
- Live ingest has started previously and 99 jobs are already persisted.
- Three dirty files contain prior agent edits for token boundary and tech-role classification; all are passing tests and are not being rewritten.
- Domain classification exists for `ai_ml`, `data`, `fullstack`, `backend`, and `other`.
- Seniority classification exists for intern, new-grad, mid, senior, staff, and unknown; junior is currently folded into the new-grad class.
- Data-quality reporting exists but still needs final-stage validation against live data.

### Missing / not yet verified
- Stage 1 100-job ingest output and second-run idempotency proof.
- Full live ingest across all 73 configured boards.
- Final live data-quality distribution and top-20 skill report.
- Confirmed 5,000+ tech-job target in Postgres.
- Resumable full-ingest behavior across interruption is not yet explicit if rate limits or process restarts occur.

## Exact next steps
1. Run Stage 1 ingest with `--limit 100 --llm-smart`, capture the full summary, and run the quality report.
2. Reconcile the ingested tech/non-tech, India/remote/global, LLM/fallback, and seniority distributions.
3. Run the same Stage 1 ingest again and prove jobs/job_skills counts do not grow due to duplicates.
4. Add or adjust resumable/rate-limit behavior only if live ingest exposes a gap.
5. Run the full rule-first ingest, with smart LLM extraction limited to weak/priority roles.
6. Run final quality report and Postgres verification.
