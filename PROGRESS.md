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

## Phase 1 continuation - 2026-12-11

### Step 0 - Housekeeping (complete)
- `.env` is listed in `.gitignore` and is not tracked.
- Ruff, mypy, and pytest pass: all checks passed, 33 source files, and 15 tests.
- The requested `taxonomy.py`, `schemas.py`, and `test_taxonomy.py` changes are already included in commit `bc91f6a`; the worktree was clean before this continuation.

### Step 1 - Missing source inserts (complete)
- Root cause: `--limit` sliced one concatenated list after all connectors fetched, so earlier sources exhausted the global limit and later sources fetched jobs but processed none.
- Changed `--limit` to cap processed normalized jobs per source.
- Added per-source `skipped_count` and `failed_count` to ingestion-run persistence; skipped includes limit-capped and cross-source duplicate jobs, while failed counts connector fetch failures. Existing duplicate/error fields remain for compatibility.
- CLI output now reports fetched, inserted, updated, skipped, and failed by source.
- Added coverage that uses multiple valid jobs from Greenhouse and Lever with `limit=1`; each source must insert one job and record one skipped job. Cross-source dedupe is also verified as skipped.
- Added Alembic revision `0002_ingestion_run_skip_fail_counts` for the two ingestion-run counters.
- Ruff passes, mypy reports no issues in 34 source files, and all 16 tests pass.
- `alembic heads` confirms the new revision is the sole head. Applying it to PostgreSQL was attempted but could not connect to `localhost:5432` (server not running); the migration is not yet applied to the local database.

### Step 0 - Database setup (complete)
- `docker compose up -d` completed; Postgres and Redis both reached healthy status.
- Fixed the `0002` revision identifier to fit Alembic's 32-character version column.
- `alembic upgrade head` applied successfully; `alembic current` reports `0002_run_counts (head)`.

### Step 1 - Separate skipped counts (complete)
- Added `skipped_limit` and `skipped_duplicate` counters while retaining aggregate `skipped_count`.
- The new `0003_split_skips` migration backfills duplicate skips from existing duplicate counts and derives capped skips from recorded totals.
- CLI and data-quality report now show the split, including source-level totals in the report.
- Ruff and mypy pass; all 16 tests pass. Postgres is at `0003_split_skips (head)`.

### Step 2 - Tech classification and seniority (complete)
- Added `jobs.is_tech`, computed during upsert, and added a migration that backfilled all 99 existing rows. Postgres now reports 64 tech and 35 non-tech jobs.
- Split explicit new-graduate titles from junior/entry-level titles; migration recomputed seniority for existing rows. Data-quality output now includes tech/non-tech totals and percentages, plus its existing seniority distribution.
- Added 24 classifier title cases and seniority boundary tests. Edge decisions: “Technical Recruiter” is non-tech because recruiting is the job function; “Sales Engineer” is non-tech because sales is the function; “Data Analyst” is tech; unqualified “Solutions Architect” is conservatively non-tech, while “Cloud Solutions Architect” is tech; “QA Engineer” and “SDET” are tech.
- Ruff passes, mypy reports no issues in 36 source files, and all 41 tests pass. `alembic current` reports `0004_job_tech_seniority (head)`.

### Step 3 - Stage 1 ingest and quality report (complete)
- Ran `python scripts/ingest.py --limit 100 --llm-smart`.
- Source summary: Greenhouse fetched 3,457 / inserted 1 / updated 98; Lever fetched 352 / inserted 100; Ashby fetched 1,025 / inserted 100; Remotive fetched and inserted 4; Adzuna fetched 0; no failed connectors.

- Per-source 100-job caps worked; limit-skipped totals were Greenhouse 3,357, Lever 252, and Ashby 925. There was 1 cross-source duplicate.
- LLM: 58 succeeded, 0 fell back, 246 stayed rule-only. Three HTTP 429 responses occurred during retries.
- Quality report: 304 total jobs, 233 tech (76.6%), 98.7% with skills, 59.9% with experience; full output captured in the session.

### Remaining
- Step 4: prove Stage 1 idempotency against real PostgreSQL and add a real-Postgres integration test.
- Step 5: capture the complete Stage 1 quality report, TECH-only geography, Remotive category findings, and India-hiring board rankings.
- Step 6: implement resumable, rule-first full ingestion with bounded/retried LLM calls, network retries, and per-board progress.
- Step 7: run the full ingest and report final quality, skills, TECH count, geography, seniority, and any target gaps.
