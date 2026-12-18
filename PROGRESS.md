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

### Step 4 - Idempotency proof (complete)
- Pre-replay PostgreSQL counts: 304 jobs; 2,565 `job_skills` (rule 2,403; LLM 162).
- Re-ran the identical command `python scripts/ingest.py --limit 100 --llm-smart`.
- Replay result: 0 inserts, 303 updates, 1 cross-source duplicate; 4,837 fetched, 4,533 limit-skipped, and 0 failed.
- Post-replay counts remained exactly 304 jobs and 2,565 `job_skills` (rule 2,403; LLM 162).
- Replay LLM totals: 53 succeeded, 5 fell back after rate-limit/error, and 246 were skipped for rule-only extraction.
- Added `@pytest.mark.integration` coverage against the configured live PostgreSQL database; the repeated upsert leaves `job_skills` unchanged. The full suite passes (42 tests).
- Ruff and mypy pass.

### Step 5 - Stage 1 quality and source investigation (complete)
- Updated Remotive to query `software-dev`, `data`, `devops`, and `ai-ml`. The live endpoint returned the same 14 job IDs for each category query; the tech-role filter retained 4 jobs. This is upstream category-filter behavior, not pipeline pagination: the endpoint exposed no pagination cursor/parameter in these responses.
- Queried all 73 configured Greenhouse/Lever/Ashby boards with tech filtering disabled. All 73 succeeded; 34 had India-location jobs. Top 10 by normalized India-location job count:

  | Board | ATS | India-location jobs |
  | --- | --- | ---: |
  | PayTM | Lever | 155 |
  | Okta | Greenhouse | 103 |
  | Zscaler | Greenhouse | 84 |
  | MongoDB | Greenhouse | 83 |
  | Meesho | Lever | 61 |
  | Databricks | Greenhouse | 59 |
  | Stripe | Greenhouse | 49 |
  | Sarvam AI | Ashby | 48 |
  | Rubrik | Greenhouse | 36 |
  | GitLab | Greenhouse | 17 |

- Stage 1 TECH geography (exclusive buckets): India 6; Remote outside India 13; Global-only 214.
- Full Stage 1 data-quality report:

  ```text
  === ApplyPilot Data Quality Report ===
  Total jobs in DB          : 304
  Tech / non-tech jobs      : 233 (76.6%) / 71 (23.4%)
  % with extracted skills   : 98.7% (rule: 98.7%, llm: 19.1%)
  % with experience range   : 59.9%
  Geography summary         : India-tagged=6, remote_type=='remote'=14
  TECH-only geography       : India=6, Remote outside India=13, Global-only=214
  Logged duplicate rate     : 0.02% (6/29017 fetched)
  Logged skipped counts     : limit=13602, duplicate=6
  Skipped counts by source:
    - adzuna      : limit=0, duplicate=0
    - ashby       : limit=2774, duplicate=0
    - greenhouse  : limit=10072, duplicate=6
    - lever       : limit=756, duplicate=0
    - remotive    : limit=0, duplicate=0

  Jobs per source:
    - ashby       : 100
    - greenhouse  : 100
    - lever       : 100
    - remotive    : 4

  role_type distribution:
    - intern      : 23
    - other       : 8
    - research    : 10
    - sde         : 263

  seniority distribution:
    - intern      : 23
    - mid         : 180
    - new_grad    : 13
    - senior      : 30
    - staff       : 52
    - unknown     : 6

  domain distribution:
    - ai_ml       : 111
    - backend     : 45
    - data        : 3
    - fullstack   : 10
    - other       : 135

  Top 20 skills by job frequency:
     1. Security                  : 198
     2. Python                    : 185
     3. Large Language Models     : 117
     4. Caching                   : 103
     5. OpenAI API                : 100
     6. JavaScript                : 92
     7. Machine Learning          : 92
     8. TypeScript                : 89
     9. Java                      : 79
    10. Data Structures & Algorithms: 76
    11. C++                       : 71
    12. Distributed Systems       : 69
    13. Go                        : 60
    14. Operating Systems         : 46
    15. Kubernetes                : 41
    16. LLM Evaluation            : 36
    17. System Design             : 35
    18. AWS                       : 33
    19. CI/CD                     : 32
    20. RLHF                      : 32
  ```
- Ruff, mypy, and pytest pass (43 tests).

### Step 6 - Resumable rule-first full ingestion (implementation complete)
- Added `ingestion_board_runs` with a migration and stable per-board keys. Every run prints a run ID; `--resume-run <id>` skips boards marked completed while retrying unfinished/failed boards. Board counters are persisted and printed as each board completes.
- The default full run processes all normalized jobs from all configured boards (no source limit unless `--limit` is explicitly supplied).
- Smart LLM extraction is the CLI default and targets weak rule results or AI/ML, SDE/SWE, intern, research, and new-grad roles. `LLM_MAX_CALLS_PER_RUN` defaults to 100 and is a hard per-run cap, including resumed runs.
- Existing shared HTTP helper retries transient request errors with exponential backoff; added a regression test for retrying network errors. Existing LLM handling uses exponential backoff for Groq 429s and falls back to rule extraction after retries.
- Added resume and LLM priority/cap coverage. PostgreSQL migrated to `0005_ingestion_board_runs`; Ruff passes, mypy has no issues in 37 source files, and all 46 tests pass.

### Step 7 - Full ingest and final report (complete)
- Completed uncapped full ingestion across all 75 connectors using run ID `27a99045-4151-4265-932b-ae31e5c9b32e`. The first attempt exposed an overlong multi-location value; after migrating `jobs.location` to `TEXT`, resumed the same run. All 75 boards completed, 0 failed.
- Full-run summary: 4,832 fetched; 4,428 inserted; 303 updated; 101 cross-source duplicates skipped; 0 limit-skipped; 0 failed. LLM: 94 succeeded, 6 fell back after rate-limit errors, and 4,732 remained rules-only. The 100-call cap was observed across the resume.
- Final database: 4,732 jobs, 3,273 TECH and 1,459 non-tech. TECH India=185; remote outside India=602; global-only=2,486. India + Remote is 787/3,273 = 24.0%, above the ~20% threshold.
- TECH is below the 5,000 target. Largest TECH board contributors:

  | Board | ATS | TECH jobs |
  | --- | --- | ---: |
  | OpenAI | Ashby | 296 |
  | Anthropic | Greenhouse | 228 |
  | Palantir | Lever | 173 |
  | Databricks | Greenhouse | 161 |
  | Waymo | Greenhouse | 125 |
  | Elastic | Greenhouse | 124 |
  | Affirm | Greenhouse | 123 |
  | Okta | Greenhouse | 119 |
  | Cloudflare | Greenhouse | 114 |
  | Stripe | Greenhouse | 110 |

- Possible India-focused employers to investigate: Razorpay, PhonePe, Swiggy, BrowserStack, Freshworks, and Postman. No company was added. Guessed Greenhouse/Lever/Ashby slugs for those candidates were dead or empty in `scripts/validate_companies.py`; Navi's validated Ashby board had only 4 US-located jobs. Locate official ATS slugs and validate again before adding.
- Final full data-quality report:

  ```text
  === ApplyPilot Data Quality Report ===
  Total jobs in DB          : 4732
  Tech / non-tech jobs      : 3273 (69.2%) / 1459 (30.8%)
  % with extracted skills   : 99.2% (rule: 99.2%, llm: 1.3%)
  % with experience range   : 73.2%
  Geography summary         : India-tagged=264, remote_type=='remote'=829
  TECH-only geography       : India=185, Remote outside India=602, Global-only=2486
  Logged duplicate rate     : 0.32% (107/33849 fetched)
  Logged skipped counts     : limit=13602, duplicate=107
  Skipped counts by source:
    - adzuna      : limit=0, duplicate=0
    - ashby       : limit=2774, duplicate=3
    - greenhouse  : limit=10072, duplicate=103
    - lever       : limit=756, duplicate=1
    - remotive    : limit=0, duplicate=0

  Jobs per source:
    - ashby       : 1021
    - greenhouse  : 3356
    - lever       : 351
    - remotive    : 4

  role_type distribution:
    - intern      : 392
    - other       : 68
    - research    : 168
    - sde         : 4104

  seniority distribution:
    - intern      : 392
    - junior      : 6
    - mid         : 1314
    - new_grad    : 65
    - senior      : 1369
    - staff       : 1497
    - unknown     : 89

  TECH-only seniority distribution:
    - intern      : 205
    - junior      : 1
    - mid         : 1055
    - new_grad    : 44
    - senior      : 850
    - staff       : 1039
    - unknown     : 79

  domain distribution:
    - ai_ml       : 1203
    - backend     : 749
    - data        : 172
    - fullstack   : 182
    - other       : 2426

  Top 20 skills by job frequency:
     1. Security                  : 2422
     2. Python                    : 2319
     3. Machine Learning          : 1766
     4. Distributed Systems       : 1487
     5. Large Language Models     : 1461
     6. AWS                       : 1271
     7. Go                        : 1154
     8. Operating Systems         : 1124
     9. Kubernetes                : 968
    10. AI Agents                 : 914
    11. Java                      : 908
    12. Data Structures & Algorithms: 866
    13. Computer Networks         : 855
    14. GCP                       : 826
    15. TypeScript                : 764
    16. CI/CD                     : 758
    17. Azure                     : 742
    18. RLHF                      : 736
    19. SQL                       : 718
    20. C++                       : 671
  ```
- Ruff passes, mypy reports no issues in 38 source files, and all 46 tests pass.
- No Phase 2 work was started.

### Revalidation - 2026-12-12
- Confirmed the live PostgreSQL report still matches the Step 7 totals above: 4,732 jobs, 3,273 TECH jobs, India=185, remote outside India=602, global-only=2,486, and the same top-20 skill counts.
- Current `job_skills` rows: 47,214 total (rule=47,044; LLM=170). The Step 4 pre/post replay counts above refer to the earlier Stage 1 dataset; the current counts are after the completed full ingest.
- The live PostgreSQL idempotency integration test passes; it rolls back its fixture and confirms the repeated upsert does not increase `job_skills`.
- Ruff passes, mypy reports no issues in 40 source files, and all 46 tests pass.
- No additional ingest was started; Steps 4-7 were already completed and recorded above. No Phase 2 work was started.

## Data-correctness pass - 2026-12-12

### Step 1 - Seniority audit (complete)
- Sampled 25 random TECH jobs labeled `staff` and 25 labeled `senior`; the sample included Modal's `Member of Technical Staff - Machines` (5+ years) labeled `staff`, illustrating the false positive.
- Changed seniority inference so Member/Technical Staff titles default to `mid`; explicit title levels take precedence, and extracted experience of 5+ years maps to `senior`, 8+ years to `staff`. Explicit `Staff Engineer`-style titles remain `staff`.
- The initial title/min-exp pass changed 150 of 4,732 rows. After rule re-extraction refreshed experience fields and the remaining classifier fixes, the final TECH-only seniority distribution is intern=209, new_grad=44, junior=1, mid=1,147, senior=1,021, staff=792, unknown=83.
- Added real-title cases from Databricks, Modal, Zoox, and Reddit. Ruff passes, mypy reports no issues in 40 source files, and all 54 tests pass.

### Step 2 - Skill false-positive cleanup (complete)
- Sampled 10 descriptions per noisy skill before cleanup. Generic triggers included EEO/security boilerplate, “processes” for Operating Systems, URLs/networking events for Computer Networks, ordinary consensus for Distributed Systems, and generic problem-solving references for DSA.
- Added context gates for Security, Operating Systems, Computer Networks, Distributed Systems, and Data Structures & Algorithms, plus removal of EEO, benefits, and about-the-company sections before rule extraction.
- Re-extracted all 4,732 stored descriptions without fetching postings. Rebuilt 40,499 rule skill rows while preserving 170 LLM-source rows.
- New top 20 by job frequency: Python 2,247; Machine Learning 1,523; Large Language Models 1,375; Distributed Systems 1,334; Security 1,329; AWS 1,130; Go 1,100; Kubernetes 945; Java 874; AI Agents 760; CI/CD 735; TypeScript 725; GCP 698; SQL 684; RLHF 672; C++ 657; Azure 616; Linear Algebra 598; JavaScript 565; Databricks 526.
- Ruff passes, mypy reports no issues in 40 source files, and all 87 tests pass.

### Step 3 - Required versus nice-to-have (complete)
- The rule extractor defaults unsectioned skills to required; `Requirements`, `What you'll need`, and `Qualifications` switch to required, while `Nice to have`, `Preferred`, `Bonus`, and `Plus` switch to nice-to-have. A skill found in both sections is retained as required.
- After re-extraction, 1,207 of 4,535 jobs with rule-extracted skills have both required and nice-to-have types. Counting all sources, 1,234 of 4,536 jobs with skills have both types.
- Added heading and default-behavior tests. Ruff, mypy, and pytest pass (87 tests).

### Step 4 - Role and domain backfill (complete)
- Recomputed role type, domain, seniority, and TECH status from stored job data; no postings were refetched. All 1,435 non-TECH jobs now have `role_type=other`; no non-TECH job remains labeled `sde`.
- Added `devops`, `security`, `mobile`, and `frontend` domains and added matching mobile/security roles to the TECH classifier and target filter.
- TECH domain counts: ai_ml=922, backend=513, data=149, devops=255, frontend=47, fullstack=136, mobile=81, other=921, security=273.
- Added classifier coverage for non-TECH role types and new domains. Ruff, mypy, and pytest pass (87 tests).

### Step 5 - Remotive categories (complete)
- Queried `software-dev`, `data`, `devops`, and `ai-ml` live: 13 jobs in each category, 13 unique jobs across the four responses, and 4 surviving tech-role normalization.

### Step 6 - Idempotency evidence (complete)
- Using the recorded repeated Stage 1 command `python scripts/ingest.py --limit 100 --llm-smart`: jobs were 304 before and 304 after; `job_skills` were 2,565 before and after (rule=2,403; LLM=162).
- Replay inserted 0 jobs, updated 303, skipped 1 cross-source duplicate, and failed 0. The live PostgreSQL integration test still passes after the data-correctness changes.

### Step 7 - Entry-level report and final checks (complete)
- Final TECH-only seniority distribution: intern=209, new_grad=44, junior=1, mid=1,147, senior=1,021, staff=792, unknown=83 (3,297 TECH jobs).
- The previous entry-level summary incorrectly included mid-level jobs (India + Remote=224 was not an entry-level count). Corrected totals are recorded in the Phase 2A Step 0 pre-check below.
- Current data quality: 4,732 jobs; 3,297 TECH and 1,435 non-TECH; 95.9% have skills; India=185, Remote outside India=608, Global-only=2,504 for TECH.
- Ruff passes, mypy reports no issues in 40 source files, and all 88 tests pass. No Phase 2 work was started.

### Remaining
- None in Phase 2A. Stop before Phase 2B and wait for approval.

## Phase 2A - Profile and retrieval foundation

### Step 0 - Pre-check (complete)
- Correct strict early-career TECH counts (intern + new_grad + junior): India=4, Remote=28, Global-only=222, total=254.
- Separate experience-screen bucket (TECH, min_exp <= 2 or null, and title-only seniority not senior/staff): India=17, Remote=129, Global-only=821, total=967. This is not equivalent to student eligibility.
- Audited 15 random bucket examples. Some are clear internships or early-career postings, but others require production experience or graduate degrees; the filter alone cannot confirm student suitability.
- Replaced the prior entry-level summary that included mid-level roles. No Phase 2B work started.

### Step 1 - Profile seed (complete)
- Created `data/profile_seed.yaml` with the supplied education, Reliance experience, and four projects. Project metrics remain empty because none were provided.
- Added missing canonical taxonomy mappings for Lua, Microsoft SQL Server, Mistral-7B, DistilBERT, Isolation Forest, and Angular 17; verified all supplied skill technologies through `SkillNormalizer`.
- Every canonical profile skill has evidence references to the experience or project IDs. Chrome extension is retained as a project format, not treated as a skill.
- After approval, upserted 312 taxonomy entries and created one profile with 23 `profile_skills` rows. Skill proficiency is `unassessed` because no levels were provided.
- Ruff, mypy, and pytest pass (111 tests). Phase 2A Steps 2-7 and Phase 2B have not started.

### Step 2 - Resume parser and profile API (complete)
- Added bounded PDF text extraction with `pypdf`, common-heading section splitting, taxonomy-based rule skill extraction, and an optional LLM-to-`ProfileSchema` pass. Unsupported, encrypted, oversized, and textless PDFs return explicit errors; scanned PDFs require OCR.
- Skills without evidence references are marked `unverified`; schema validation rejects references that do not identify an experience or project.
- Added JSON and raw `application/pdf` PUT handling and GET `/profile`; optional LLM use is explicit and requires configuration. The single local profile endpoint returns 404 when no profile exists.
- Verified GET `/profile` against PostgreSQL: HTTP 200 and 23 evidence-linked skills.
- Ruff passes, mypy reports no issues in 44 source files, and all 127 tests pass. Phase 2A Steps 3-7 and Phase 2B remain.

### Step 3 - Skill rarity weights (complete)
- Added the `skill_stats` table and refresh script. IDF uses `ln((N + 1) / (df + 1))`, where `N` is every TECH job (including jobs without extracted skills) and `df` is the distinct number of TECH jobs containing the skill. Rule/LLM duplicate rows count once.
- Applied migration `0007_skill_stats` and computed weights for 312 taxonomy skills across 3,297 TECH jobs; 281 skills occur in at least one TECH job.
- Common examples: Python 0.7246 (1,597 jobs), Distributed Systems 1.1814 (1,011), Security 1.2659 (929). Rare examples with one posting—BM25, FAISS, and several others—have weight 7.4079. Taxonomy skills with zero postings receive the maximum `ln(3298)` weight.
- Planned Phase 2B use: required-skill coverage is job-centric (matched required-skill weight divided by all required-skill weight for that job); jobs with no extracted required skills receive null coverage and that component is excluded and renormalized. Raw IDF remains stored, while scoring clips it to configurable bounds (default 0.5–3.0). “Improve your match” ranks missing required skills by demand among the profile's top 100 matched jobs, using clipped IDF only as a tie-breaker. The LLM will not compute match scores.
- Ruff passes, mypy reports no issues in 46 source files, and all 132 tests pass. Phase 2A Steps 4-7 and Phase 2B remain.

### Step 4 - Embeddings (complete)
- Added resumable embeddings for TECH jobs, taxonomy skills, and profiles using `BAAI/bge-small-en-v1.5`; job input is title + a deterministic boilerplate-stripped description summary + deduplicated required skills.
- Added model-and-content hashes so only changed inputs are embedded, committing job vectors in batches. Added profile vectors and hash columns in migration `0008_embedding_fingerprints`.
- The existing `ix_jobs_embedding_hnsw` HNSW cosine index from the initial schema was verified in PostgreSQL.
- First batch: 3,297 TECH jobs, 312 taxonomy skills, and 1 profile embedded. Job throughput was 6.87 jobs/sec (484.06 seconds for the full batch).
- Re-run: 0 jobs re-embedded (3,297 skipped), 0 taxonomy skills re-embedded (312 skipped), and 0 profiles re-embedded (1 skipped).
- Ruff and mypy pass; pytest passed after the implementation (136 tests at that point). Phase 2A Steps 5-7 and Phase 2B remained.

### Step 5 - Hard retrieval filters (complete)
- Added configurable TECH-only, India/Remote/Global bucket, minimum-experience, unknown-experience, staff exclusion, and senior exception filters. Defaults: TECH only, all locations, min_exp <= 2 or unknown, exclude staff, and allow senior only when min_exp <= 3.
- Location buckets apply India location matching first, then remote type, then Global-only. These seniority labels are only pre-filters; Step 2B level-fit scoring remains out of scope.
- Ruff and mypy pass; all 139 tests passed after filter implementation. Phase 2A Steps 6-7 and Phase 2B remain.

### Step 6 - Hybrid retrieval (complete)
- Added BM25 (`rank_bm25`) and pgvector cosine retrieval, each limited to 100 candidates and using Step 5 hard filters. Reciprocal-rank fusion uses `1 / (60 + rank)` and returns up to 100 candidates.
- Added optional `BAAI/bge-reranker-base` cross-encoder reranking to the top 20; it is disabled by default and controlled by `RETRIEVAL_RERANKER_ENABLED`. RRF/reranker output is retrieval ranking only, not a match score; no LLM generates scores.
- PostgreSQL end-to-end run: BM25=1,719.5 ms; dense pgvector=6.1 ms; RRF=15.7 ms; reranker=0.0 ms (disabled); total=1,741.4 ms. BM25 and dense each returned 100, fused to 100, then 20 shown.
- Ruff and mypy pass, and all 144 tests pass. Phase 2A Step 7 remains; Phase 2B has not started.

### Step 7 - Final report and retrieval (complete)
- Final data report: 4,732 total jobs; 3,297 TECH (69.7%); 95.9% have skills; 73.2% have an experience range. TECH geography: India=185, Remote outside India=608, Global-only=2,504. TECH seniority: intern=209, junior=1, mid=1,147, new_grad=44, senior=1,021, staff=792, unknown=83.
- Full data-quality output and all top 20 skill frequencies were printed from `scripts/data_quality_report.py`. India + Remote is 24.1%, above the ~20% guideline, while TECH volume remains below the 5,000 target.
- Listed the largest overall and India-contributing boards in the final report. No companies were added. Seven India-hiring candidates were tested across Greenhouse, Lever, and Ashby using `scripts/validate_companies.py`; all 21 guessed board combinations returned 404, so none were safe to add without discovering their actual supported ATS board URLs.
- Final profile retrieval returned 100 BM25 and 100 dense candidates, fused to 100; top 10 were printed. RRF is ranking-only; no match score was generated.
- Ruff passes, mypy reports no issues in 50 source files, and all 144 tests pass. Phase 2A is complete; Phase 2B was not started.

## Phase 2B - Component-based match scoring

### Step 0 - Plan corrections and retrieval performance (complete)
- Corrected the Phase 2A IDF/coverage plan: coverage is job-centric, null when the job has no extracted required skills, and null components are excluded with score weights renormalized. Raw IDF stays unchanged; score-time clipping defaults to [0.5, 3.0].
- Added configurable score-time IDF bounds and semantic skill-match threshold (default 0.95, raised after review of cross-skill false positives).
- Reworked BM25 retrieval to cache the built index per engine/filter set and reuse it while its job-update and required-skill fingerprint is unchanged.
- Real PostgreSQL retrieval: cold BM25=1,848.1 ms; warm BM25=85.8 ms (same process, cached corpus); dense=6.8 ms and RRF=14.8 ms on the warm run.
- CPU cross-encoder benchmark on 20 candidates: model load=231,207.3 ms; inference=10,021.4 ms; total cold call=241,228.7 ms. The reranker remains disabled by default.

### Step 1 - Match components (complete)
- Added job-centric required and nice-to-have coverage, with null for an empty skill set. Exact and alias matches get full credit; taxonomy-vector semantic matches above the configurable 0.95 default threshold get linear partial credit from 0 at the threshold to 1 at cosine 1.0.
- Score-time IDF is clipped to configurable bounds (default 0.5–3.0); stored IDF remains raw. Components include matched/missing/partial skills, evidence refs, per-skill clipped weights, raw and min-max-scaled semantic similarity, best project/source, level fit, location fit, and candidate-set hash.
- Semantic fit uses the best cosine between each job and the whole profile or one of its projects, then min-max scales over the hard-filtered candidate set. A constant observed distribution maps to neutral 0.5; unavailable vectors produce null and are excluded from final-score normalization.
- Added separately fingerprinted project embeddings and migration `0009_match_scoring_foundation`; embedded all 4 profile projects. The level component uses the configured 0–1 year candidate band (midpoint 0.5), min/max job experience, and internship/role labels only as soft adjustments.
- Added configurable score weights in component order: required=0.45, nice-to-have=0.25, semantic=0.15, level=0.10, location=0.05. Ruff passes, mypy reports no issues in 50 source files, and all 158 tests pass.

### Step 2 - Deterministic final score and fit-weight training (complete)
- Final score is a deterministic weighted sum on a 0–100 scale; null components are omitted and remaining weights renormalized. The component weight order and defaults are required=0.45, nice-to-have=0.25, semantic=0.15, level=0.10, location=0.05.
- Match rows now persist `weights_version`, `profile_hash`, and `computed_at`. The effective version includes the explicit version plus a digest of weights and score-affecting settings, so weight/config changes invalidate cached matches.
- Added `scripts/fit_weights.py`: when at least 50 labels exist, it uses stratified cross-validation, reports mean AUC and per-component logistic coefficients/normalized weights, and saves a numbered JSON weight file. Relevance >= 1 is the positive class.
- Training was not run: PostgreSQL currently has 0 labels, below the 50-label minimum. No fitted weight file was written. Ruff passes, mypy reports no issues in 50 source files, and all 162 tests pass.

### Step 3 - Grounded explanations (complete)
- Added Groq/OpenAI-compatible explanation generation using the configured reasoning model. The prompt receives only the computed component facts and is explicitly forbidden from introducing facts/skills or generating an overall score/rank.
- Added taxonomy-backed skill-mention validation and 2–3 sentence validation. Invalid output is retried once, then replaced by a two-sentence deterministic template; provider failures also log and use the template.
- Validator attempts/rejections and the cumulative rejection rate are logged without logging explanation text. Explanations are stored on match rows and reused for the same job/profile hash/weights version; cache-invalidating changes clear old text.
- Ruff passes, mypy reports no issues in 51 source files, and all 169 tests pass.

### Step 4 - Demand-based match improvement (complete)
- Added demand ranking over the profile's current top 100 matches. Demand is the number of those distinct jobs listing each missing required skill; clipped IDF is only the secondary sort key.
- Returns at most three one-line suggestions to build a project using the skill and add it to the profile only when documented evidence exists. Nice-to-have skills are not suggested.
- Ruff passes, mypy reports no issues in 52 source files, and all 171 tests pass.

### Step 5 - Match APIs (complete)
- Added `POST /matches/compute` with bounded commits, cache-aware resume, optional `max_jobs` continuation, force recomputation, progress counts/percentage, and elapsed time. It scores only jobs passing the configured hard filters.
- Added `GET /jobs?sort=match&filters=...` with allowlisted JSON filter overrides and current-version cached scores, plus `GET /jobs/{id}/match` with the full components, cached/lazy explanation, and improvement suggestions.
- Explanation generation is lazy on detail reads so a full batch does not trigger unbounded LLM calls; no score is generated by the LLM.
- Ruff passes, mypy reports no issues in 53 source files, and all 176 tests pass.

### Step 6 - Relevance label CLI (complete)
- Added `scripts/label_tool.py`: presents one job at a time with title, company, location, and key required skills; the computed score is never printed. Supports 0/1/2, skip, quit, and undo-last-label.
- Samples about 60% from the top 30% by score and 40% from the remainder, balancing company, domain, and location bucket. Existing labels and persistent skips are excluded on resume; undo removes only a label created in the current session.
- Applied migration `0010_label_skips`. Ruff passes, mypy reports no issues in 54 source files, and all 179 tests pass.

### Step 7 - Focused tests and real-data report (complete)
- Added focused coverage for score determinism, null-component renormalization, job-centric coverage math, alias and semantic skill matches, explanation skill validation, demand ranking, weights-version invalidation, and related matching behavior. Final validation: Ruff passed, mypy passed for 54 source files, and pytest reported 184 passed.
- Audited the real-data semantic skill partials after the initial 0.90 threshold: several were cross-skill false positives (for example LangGraph/LangChain and speech recognition/computer vision). Raised the configurable default to 0.95 and recomputed all 1,126 eligible TECH matches in 17.702 seconds. The final set has 0 semantic partial skill matches; recomputing every stored score from its components produced 0 mismatches.
- Final score distribution for 1,126 hard-filter-passing TECH jobs: min 9.1574, median 24.22285, max 89.3963. Histogram: 00–09=2, 10–19=313, 20–29=479, 30–39=226, 40–49=65, 50–59=25, 60–69=10, 70–79=1, 80–89=5, 90–100=0.
- No senior/staff jobs appear in the top 15. There are 46 jobs with no extracted required skills; their highest score is 70.3658 (Full-Stack Engineer, ElevenLabs), where null skill components are excluded and the remaining weights are renormalized. None of those jobs scores 80 or higher.
- Top 15 titles and scores: Asana Software Engineer Intern (89.3963, 89.0186, 88.8906); OpenAI Frontend Software Engineer, ChatGPT Space (86.0375) and Codex App (85.1100); ElevenLabs Full-Stack Engineer (70.3658); Anthropic Hardware Systems Engineer, Signal Integrity (65.2407); OpenAI Frontend Software Engineer, Dots (65.2350); Rubrik Software Engineer - Data Protection (64.5733); Affirm Software Engineer Intern (64.4807); Stripe Software Engineer, Money Movement (64.4042); Mercury Software Engineer - Product (64.3744); Zoox AI Engineering Intern, Operational Safety (64.1958); OpenAI Full Stack Software Engineer, Dots for Companies (63.2872) and Agent Enablement (62.7587).
- Bottom five, lowest first: Ramp Software Engineer, Production Engineering (9.1574); OpenAI Research Scientist (9.2545); Stripe Specialist Solutions Architect, Data (10.2252); SambaNova Senior AI Performance Engineer (10.4100); Anthropic Research Scientist, Life Sciences (10.5446).
- Review flags: 13 of the top 15 are Global-only, reflecting the configured location weight of 0.05; all five 80+ scores are skill-coverage-backed, but 46 jobs have no extracted required skills and can still rank moderately after null-component renormalization. The Anthropic Signal Integrity posting ranked 65.2407 because the extractor interpreted “BERT” (bit-error-rate tester equipment) as the NLP skill BERT; the job also requires Machine Learning, which is missing. This is an upstream skill-extraction ambiguity, not a score-calculation error. PostgreSQL still has 0 relevance labels, so fitted weights were not trained.

## Cleanup before Phase 3 (complete)
- Renamed the non-India, non-remote bucket to `outside_india_onsite`; legacy `global` values and filters normalize to the new bucket, and `remote_type` remains separate.
- Updated the label CLI to count persisted labels toward its target and show experience/seniority without exposing the computed score. Added default target-domain filtering and reporting without changing existing labels.
- Live label count: 100 (class 0=29, 1=42, 2=29), with no duplicate job labels. Phase 3 may proceed after cleanup validation.
- Validation: Ruff passed, mypy passed for 54 source files, and pytest passed (186 tests).

## Phase 3 - Evaluation harness
### Step 0 - Label audit (complete)
- PostgreSQL labels: total=100; class 0=29, class 1=42, class 2=29.
- Location buckets: India=14, remote=28, outside_india_onsite=58 (`remote_type` remains a separate attribute).
- Duplicate labels per job: 0. All minimums are met, so evaluation proceeds.
- Target-domain filter retains 1,720 of 3,297 TECH jobs and removes 1,577. Existing labeled TECH sample outside the target domains: 53. These rows and their scores were not recomputed; evaluation uses the existing labeled matches as requested.
- Explicit hardware/firmware/silicon/FPGA/ASIC job titles are classified into the excluded `hardware` domain before AI/ML title matches.
- Stratified sample limitation noted: score/domain/location selection is not representative of the full job population.
- Validation after cleanup and audit: Ruff passed, mypy passed, pytest passed (186 tests).

### Step 1 - Evaluation split (complete)
- Evaluation protocol: deterministic 5-fold stratified cross-validation with seed 42. Every learned-weight score will be produced from a model fitted only on its other four folds; default and fixed retrieval ablations are not tuned on labels.
- Added deterministic stratified index folds and metric primitives with paired bootstrap support. Added 11 hand-calculated/reproducibility/guard tests.
- Validation: Ruff passed, mypy passed for 55 source files, and pytest passed (197 tests).

### Step 2 - Ranking metrics (complete)
- Evaluated all 100 already-labeled saved matches without recomputation. Added nDCG@10, Precision@5 (positive means relevance >= 1), Spearman, five-band calibration, and 1,000 paired-bootstrap 95% confidence intervals.
- Stored full tables in `docs/eval_results.md`. Explanation validation on the 100 saved explanations rejected all 100; zero explanations mentioned a skill absent from `components_json`.
- Results are sample-conditional: this score-aware stratified sample overrepresents the selection strata and is not a population estimate.
- Validation: Ruff passed, mypy passed, pytest passed (197 tests).

### Step 3 - Ablations and learned weights (complete)
- Same 100 labels: BM25, dense cosine, RRF, top-20 RRF cross-encoder rerank, existing default component scores, and out-of-fold learned component scores.
- Ran `scripts/fit_weights.py`: cross-validated AUC=0.6504; output weights saved locally to `data/fit_weights_v2.json`. Learned weights: required=0.2804, nice-to-have=0.0515, semantic=0.0601, level=0.2734, location=0.3346 (default: 0.45/0.25/0.15/0.10/0.05).
- All paired nDCG delta intervals are shown in the report. Deltas for BM25, dense, RRF, and reranking include zero; learned-vs-default excludes zero for this sample.
- Validation: Ruff passed, mypy passed, pytest passed (197 tests).

### Step 4 - Blind relabel check (complete; user run pending)
- Added `scripts/relabel_check.py`, defaulting to 20 random previously labeled jobs (allowed range 15–20). The original relevance value is never selected or shown during prompting.
- Second-pass responses are stored in the separate `label_rechecks` table via migration `0011_label_rechecks`; the migration is applied locally. The script prints percent agreement and Cohen's kappa after labels are entered.
- Hand-calculation tests cover agreement, kappa, and invalid input. No second-pass labels have been collected yet; run the script tomorrow.
- Validation: Ruff passed, mypy passed for 57 source files, pytest passed (200 tests).

### Step 5 - Skill-extraction annotation (complete; hand-labeling pending)
- Added `scripts/label_extraction.py` for resumable hand annotation of 50 seeded-random TECH jobs, with required and nice-to-have fields stored separately.
- `--report` compares rule-only, LLM-only, and their union using `JobSkill.source`; each field reports micro precision, recall, and F1. Local labels are written to an ignored file under `data/eval_sets/`.
- Metric tests cover a hand-computed example and zero-division behavior. The 50-job annotation has not yet been completed, so field scores remain pending.
- Validation: Ruff passed, mypy passed for 58 source files, pytest passed (202 tests).

### Step 6 - Explanation faithfulness (complete)
- Revalidated 100 saved explanations. Validator rejection rate=100%; all 100 were rejected for sentence-count shape, and none mentioned an ungrounded skill outside `components_json`.
- This evaluates stored explanations only; it does not call an LLM or modify saved explanations.
- Validation: Ruff passed, mypy passed, pytest passed (202 tests).

### Step 7 - Latency (complete)
- 100 repeated profile searches: p50=122.20 ms, p95=171.20 ms.
- 100 single-job match-compute queries (DB read + deterministic score calculation): p50=2.6194 ms, p95=3.5545 ms. This isolates the per-job path rather than a full 1,126-job batch.
- Cross-encoder batch inference for 20 RRF candidates: 12,998.45 ms total (warm model; model load excluded).
- Results are included in `docs/eval_results.md`. Ruff, mypy, and pytest pass (202 tests).

### Step 8 - CI regression gate (complete)
- Stored default-score nDCG@10 baseline=0.464 with absolute tolerance=0.030 in `data/eval_baseline.json`.
- Added `scripts/check_eval_baseline.py` and a GitHub Actions workflow. CI fails when the default-score row in the refreshed evaluation report falls below baseline minus tolerance.
- The gate passes locally against the current report. Ruff passed, mypy passed, and pytest passed (204 tests).

### Step 9 - Evaluation tests (complete; stop here)
- Added 18 evaluation tests: hand-computed nDCG, Precision@5, Spearman, calibration and extraction metrics; split reproducibility; bootstrap reproducibility; agreement/kappa; and baseline-gate thresholds/validation. Added hardware-domain classification regression tests.
- Final validation: Ruff passed, mypy passed, pytest passed (206 tests), and the nDCG CI gate passed.
- Phase 3 implementation stops here; no Phase 4 work started. User actions still pending: complete the 20 blind relabels and the 50-job extraction annotation to replace the explicitly marked pending results in `docs/eval_results.md`.

## Phase 3.5 - Scoring-quality pass
### Step 1 - Strict metric primitives (complete)
- Added AUC and precision helpers that support both relevance >= 1 and label == 2, including hand-checked tie behavior.
- Validation: Ruff, mypy, and pytest pass (208 tests).

### Step 2 - Component diagnostics and strict thresholds (complete)
- Added component-only AUC/Spearman with bootstrap intervals and null rates, strict Precision@5/AUC thresholds, and paired learned-vs-BM25/RRF deltas.
- Reported diagnostics in `docs/eval_results.md`; existing labels and match scores were not recomputed.

### Step 3 - Weight stability and regularization (complete)
- Added 200 class-stratified bootstrap fits and nonnegative L2 logistic weights with deterministic stratified CV AUC.
- Existing fit-weight trainer continues to use only the training `labels` table.

### Step 4 - Two-score design (complete)
- Evaluated skill_match separately, defined eligibility, documented the composite ranking function, and recommended the skill_match badge.

### Step 5 - UI calibration (complete)
- Added cross-fitted isotonic calibration and a 0-100 badge calibration table/breakpoints; uncertainty is explicitly wide at 100 labels.

### Step 6 - Explanation validator audit (complete)
- Protected common abbreviations such as `e.g.` from false sentence splits; regression tests cover `Node.js`, `C++`, and `e.g.`.
- All 100 saved explanation fields are blank. No stored text was changed; provenance cannot be inferred. Five blank rejected records and reasons are listed in the report.

### Step 7 - Target-domain audit (complete)
- Reported outside-domain counts for label 2 and label >=1, plus a seeded random sample of 30 `other` titles; proposed retaining SWE-titled `other` jobs.

### Step 8 - Cross-encoder latency (complete)
- Separated model-load time from warm batch inference after one warm-up prediction.

### Step 9 - Frozen holdout (complete)
- Added migration, separate frozen-label table, fixed-seed 40-job sampler, `label_tool.py --frozen`, and `evaluate.py --frozen-only`.
- Sampled 40 new unlabeled TECH jobs (20 India, 22 entry-level). Primary label count remained 100; holdout metrics await independent labeling.
- Frozen labels are isolated from fitting/tuning; no Phase 4 work started.

### Step 10 - Report and validation (complete)
- Updated `docs/eval_results.md` with diagnostics, limitations, and frozen-set instructions.
- Ruff and mypy pass; pytest passes (214 tests). Frozen-only mode currently reports 0/40 labeled and intentionally produces no metrics yet.

## Phase 3.6 - Scoring and evaluation cleanup
### Step 1 - Calibrated skill-match output (complete)
- Default ranking percentage now uses fixed 0.85 required-skill coverage / 0.15 semantic-fit weights, excluding nice-to-have, level, and location values.
- Added a stored monotone calibration map and `MATCH_SCORE_MODE=legacy` for reproducing the old five-component score.
- API now returns eligibility separately and exposes matched nice-to-have skills only as `bonus_skills_matched`.
- Validation: Ruff, mypy, and pytest pass (216 tests).

### Step 2 - Safe `other` domain exception (complete)
- Target filtering now retains SWE/SDE/software-engineering titles in `other`, but still rejects explicit security, DevOps, mobile, and hardware-like titles.
- Applied the same SQL predicate to matching, label-candidate selection, and data-quality/evaluation counts.
- Added SQL and pure-function coverage for the inclusion and exclusion cases.

### Step 3 - Explanation provenance (complete)
- Added the nullable provenance field and migration, source-aware lazy generation, and a seeded template-only regeneration script for 100 labeled TECH matches. Migration `0013_explanation_source` is applied.
- Regenerated 100 explanations locally from saved components: template provenance=100, validator rejections=0, ungrounded skills=0. No external LLM calls were made; five prior blank explanations were rejected for having zero sentences.
- Label rows remain 100 and frozen-set rows remain 40/40 unlabeled.
- Ruff, mypy, and pytest pass (217 tests).

### Step 4 - Fixed-score and semantic-fit experiment (complete)
- Evaluated the fixed `0.85 * required_skill_coverage + 0.15 * semantic_fit` score with deterministic 5-fold stratified OOF accounting (seed 42; no fitting): AUC=0.608 and Spearman=0.099.
- Compared max-over-project vectors, whole-profile cosine, and title-only cosine on the same 100 labels. AUCs were 0.581 [0.462, 0.706], 0.536 [0.412, 0.647], and 0.601 [0.469, 0.717], respectively; every 95% CI includes chance (0.5). Semantic weight remains 0.15.
- Bootstrap Spearman CIs also include zero for all three variants. No label or frozen-set values were changed.

### Step 5 - Report and stop (complete)
- Updated `docs/eval_results.md` with the fixed-weight and semantic tables, post-exception domain counts, explanation provenance/rejection results, five prior blank-explanation rejection examples, and current limitations.
- Updated the domain audit: 18/29 label-2 and 44/71 label>=1 jobs are retained; 759/3,297 TECH jobs are excluded.
- Existing training labels remain 100; frozen holdout remains 40 rows with 0 labeled. Stopped at Phase 3.6 as requested; Phase 4 was not started.
- Final validation: Ruff passed, mypy passed (60 files), and pytest passed (217 tests).

## Phase 3.7 - Required-skill display score
### Step 1 - Scoring contract and domain filter (complete)
- Displayed `match_pct` now uses only calibrated required-skill coverage; semantic fit remains stored for retrieval/information, and nice-to-have remains bonus-only.
- Missing required-skill coverage is persisted as null and returned with `reason="insufficient_data"`. Eligibility is now a separate object with location bucket, remote type, level fit, minimum experience, and seniority.
- Legacy composite scoring remains available with `MATCH_SCORE_MODE=legacy`. All TECH jobs are computed; `GET /jobs?domain_filter=true|false` controls target-domain filtering and defaults to true.
- Added migration `0014_nullable_match_score` and advanced the weights version to invalidate prior cached matches.
- Validation: Ruff passed, mypy passed (61 files), and pytest passed (219 tests).

### Step 2 - OOF calibration and score report (complete)
- Added versioned `data/skill_match_calibration_v2.json` with calibration date, n=100, fit_n=89, and an explicit rough-display-scale note. The mapping fits only required-skill coverage with deterministic 5-fold OOF evaluation.
- Reported new `match_pct` metrics on the 89 scored labeled rows: AUC(label>=1)=0.685, AUC(label==2)=0.526, Spearman=0.198, nDCG@10=0.394; 11/100 labeled jobs have null scores.
- Added the calibrated score-band table to `docs/eval_results.md`. No label rows were changed; frozen-set rows were not read or changed.
- Validation: Ruff passed, mypy passed (61 files), and pytest passed (220 tests).

### Step 3 - Recompute stored matches (complete)
- Applied migration `0014_nullable_match_score` and recomputed all 3,297 TECH matches under weights version `v2:24bf33e562b3`; all 3,297 now use the current profile hash and version.
- 109 TECH matches have null scores because required skills were not extracted; the 100 existing labels remain unchanged.
- Validation: Ruff passed, mypy passed (61 files), pytest passed (220 tests); database check confirmed 100 labels and 3,297 current-version matches.

### Step 4 - Groq explanation audit (complete)
- Generated explanations for a seeded sample of 100 current TECH matches and persisted source provenance: 15 `llm`, 85 `template`.
- Groq rate-limited the sample; as requested, the report contains no LLM faithfulness rates.
- Frozen-set rows and label rows were not accessed or changed.

### Step 5 - Evaluation report and limitations (complete)
- `docs/eval_results.md` now reports the OOF calibrated-score table (AUC>=1 0.685, AUC==2 0.526, Spearman 0.198, nDCG@10 0.394; n=89 scored, 11 null) and calibration bands.
- Marked prior Phase 3.5/3.6 score/explanation results historical. Limitations state single labeler, N=100, stratified sample, no held-out set, and no signal for semantic fit/nice-to-have.
- Final validation: Ruff passed, mypy passed (63 files), and pytest passed (220 tests).
- Stopped at Phase 3.7 as requested; Phase 4 and Phase 5 were not started.

## Lean Phase 5 - Application MVP
### Step 0 - Database pre-check (complete)
- Verified database access before Phase 5 work: 100 labels (29 label-0, 42 label-1, 29 label-2), 4,732 jobs, Alembic revision `0014_nullable_match_score` (head).
- No labels or frozen/relabel/extraction-labeling data were changed or used.

### Step 1 - Backend API gaps (complete)
- Added job search filters, domain-filter toggle (default on), match/recent sorting, pagination, and a complete job detail response; retained existing matching behavior.
- Added the `/profile/resume` PDF upload route, separate skill-match band presentation, dashboard/skill-gap endpoints, and profile-scoped application tracker endpoints.
- Added nine backend endpoint tests; Ruff passed, mypy passed (66 files), and pytest passed (229 tests).

### Step 2 - React application (complete)
- Added a responsive React + TypeScript + Vite + Tailwind UI for search, job detail, profile/resume editing, dashboard skill gaps, and application tracking.
- Match bands are coarse labels; the calibrated percentage is only exposed in the badge tooltip, eligibility remains separate, and null scores display "Not enough data."
- Added loading skeletons, empty/error states, PDF upload, evidence/unverified skill editing, original posting links, target-domain toggle, and four MatchBadge component tests.
- Validation: Ruff passed, mypy passed (66 files), pytest passed (229 tests), frontend TypeScript lint passed, four component tests passed, and Vite production build passed.

### Steps 3-4 - Automation exclusions (complete)
- No auto-submit, browser prefill, or tailoring was added.

### Step 5 - Docker and demo seed (complete)
- Added backend and frontend Dockerfiles, nginx API proxying, and a complete Compose stack with database health ordering.
- Added a fictitious demo job/profile seed and checked-in 384-dimensional embeddings generated once from the configured model; normal seeding does not load the embedding model and skips databases that already contain profile/job data.
- SQLite smoke test created one current demo match and confirmed a repeated seed is a no-op; `docker compose config --quiet` passed.
- Docker images built successfully; production frontend dependency audit reported zero vulnerabilities.

### Step 6 - Tests and final verification (complete)
- Nine new backend endpoint tests and four frontend component cases pass.
- Final validation: Ruff passed, mypy passed (67 files including seed script), pytest passed (229 tests), frontend TypeScript lint passed, Vitest passed (4 tests), Vite production build passed, and Docker Compose config/build passed.

### Step 7 - README and stop (complete)
- Replaced the setup guide with local Compose instructions, Mermaid architecture, screenshot placeholders, evaluation tables copied from `docs/eval_results.md`, requested limitations, and the tailoring/verification and deployment roadmap.
- Stopped after README; no Phase 4 work and no label, frozen-set, relabel, or extraction-labeling changes.

## Profile-save match recomputation fix
### Step 1 - Background recomputation and API status (complete)
- Profile JSON saves and resume uploads now synchronize profile skills, mark recomputation as running, and schedule background match updates.
- Added persisted recomputation state/progress with a generation token, and skip checks based on profile hash, job-content hash, and weights version. New match rows publish atomically so prior results remain available during work.
- `/matches/status` reports state/progress; `/matches/recompute` retries failed work. `/jobs` now returns recent jobs with a `computing` band before the first match exists, and serves stale matches with an `is_stale` indicator during updates. Dashboard summaries retain stale matches as well.
- Added API tests for automatic profile-triggered recomputation, running-to-done status, stale results during recomputation, and browsing before the first match.

### Step 2 - UI progress and safe errors (complete)
- Added status polling, a progress banner with processed/total counts, stale-result dimming, a retry action, and a distinct “Computing...” badge.
- API failures now use friendly messages rather than displaying backend error details. Added frontend tests for computing presentation and backend/network error sanitization.

### Step 3 - Validation (complete)
- Ruff passed; mypy passed (69 source files); pytest passed (233 tests).
- Frontend TypeScript lint passed; Vitest passed (7 tests); Vite production build passed.

## Final pre-deploy fixes

### Step 1 - Match recomputation and status (complete)
- Database verification passed exactly before changes: 100 labels (29 label-0, 42 label-1, 29 label-2), 4,732 jobs.
- Alembic revision advanced from `0014_nullable_match_score` to `0015_match_recompute_status` after applying the existing recomputation-status migration.
- Existing profile PUT/resume POST recomputation, persistent running/done/failed status, stale-result retention, and changed-content/job/hash caching remain intact.
- `/matches/status` remains available with idle/running/done/failed state and processed/total progress.
- Validation: Ruff passed; mypy passed (69 source files); pytest passed (235 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 2 - Coverage bands (complete)
- Match bands now use configurable coverage thresholds: Strong >= 60, Moderate >= 30 and < 60, Low < 30.
- `match_pct == null` continues to display "Not enough data"; required-skill counts no longer imply a Moderate band.
- The percentage remains tooltip-only in the UI.
- Validation: Ruff passed; mypy passed (69 source files); pytest passed (235 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 3 - Eligibility wording (complete)
- Level fit is presented as Good / Stretch / Unlikely rather than raw numeric scores.
- Remote jobs with named country/city location text show "Remote (check eligibility)".
- `US only` location text shows "US only".
- Raw minimum-experience numbers and seniority-only chips are removed from the UI eligibility summary.
- Validation: Ruff passed; mypy passed (69 source files); pytest passed (235 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 4 - Default sorting and senior-role toggle (complete)
- Default match sorting is band-first, then level fit, then recency.
- Staff/principal roles are hidden by default and can be restored with "Show senior roles".
- Recent sorting remains available and still returns jobs when no matches exist.

### Step 5 - Production configuration and startup safety (complete)
- Added environment-based settings for production mode, public-demo mode, public profile editing, public LLM access, and rate limiting.
- Added `/health`, CORS configuration, production startup validation for missing `DATABASE_URL` and `CORS_ALLOWED_ORIGINS`, and an in-process per-client rate limit.
- Public LLM explanation/profile extraction paths are disabled by default through `PUBLIC_LLM_ENABLED=false`.
- Normal API startup and the demo seed do not load the Sentence Transformers model; production uses precomputed embeddings.
- Validation: Ruff passed; mypy passed (69 source files); pytest passed (235 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 6 - Demo data and privacy (complete)
- Default demo seeding remains fictitious and uses precomputed 384-dimensional vectors; normal seeding never loads the embedding model.
- Added `--real-postings`, `--source`, and `--limit` options to `scripts/seed_demo.py`; real mode is capped at 500 postings and stores source labels and original posting URLs.
- Real-posting mode uses public Greenhouse, Lever, and Ashby connectors from `data/companies.yaml` and requires no real profile, resume text, labels, API keys, or secrets.
- Demo profile data remains separate from real profile/resume data, and demo matches are precomputed before the public site is served.
- Validation: Ruff passed; mypy passed (69 source files including the seed script); pytest passed (235 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 7 - Public-demo safety (complete)
- Selected the simpler public-demo safety choice: profile editing and resume uploads are disabled when `PUBLIC_DEMO=true` and `PUBLIC_PROFILE_EDITING_ENABLED=false`.
- Added PDF-only and 5 MB upload enforcement, with bounded in-memory parsing and no resume file persistence.
- Added per-client rate limiting to all API endpoints and a friendly 429 response.
- Public LLM calls default off and public explanations fall back to templates.
- Added the footer note: "Demo uses sample data. First load may take about a minute."
- Validation: Ruff passed; mypy passed (69 source files); pytest passed (238 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 8 - Deployment files and instructions (complete)
- Added `render.yaml` for the Render Docker backend and `netlify.toml` for the Netlify frontend.
- Added exact Neon, Render, Netlify, migration, seed, smoke-test, rollback, and redeploy instructions in `docs/DEPLOY.md`.
- Production startup is configured for public demo defaults, no public profile editing, no public LLM calls, and precomputed embeddings.
- Validation: Ruff passed; mypy passed (69 source files); pytest passed (238 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 9 - Production smoke test (complete)
- Added `scripts/smoke_test.py <base-url>`.
- It checks `/health`, `GET /jobs`, the first `GET /jobs/{id}`, `GET /profile`, and `GET /matches/status`, prints PASS/FAIL per check, and exits non-zero on failure.
- Validation: Ruff passed; mypy passed (70 source files including the smoke script); pytest passed (238 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 10 - README and public documentation (complete)
- Added a live-demo URL placeholder and a link to `docs/DEPLOY.md`.
- Added screenshot capture instructions and kept the existing limitations section intact.
- Kept the roadmap entry for evidence-backed tailoring and explicit verification.
- Validation: Ruff passed; mypy passed (70 source files); pytest passed (238 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

### Step 11 - Final tests (complete)
- Added and retained tests for profile-triggered recomputation and stale/running/done status behavior.
- Added coverage-band threshold tests and word-level eligibility tests.
- Added public-demo rate-limit, profile-editing, PDF-only, and 5 MB upload-safety tests.
- Validation: Ruff passed; mypy passed (70 source files); pytest passed (238 tests); frontend lint passed; Vitest passed (7 tests); Vite build passed.

## Profile skill matching & multi-visitor demo pass

### Step 1 - Diagnose and fix stale-match NumPy bug (complete)
- Diagnosed against live PostgreSQL (`jobs=4732`, `profiles=1`, `labels=100`): profile `phase2a-profile-seed` (`updated_at=2026-12-18T08:29:27Z`) had 61 rule-extracted skills including `NumPy`, `Python`, and `Machine Learning` (all with `evidence_refs=[]` and `verification_status='unverified'`), while `MatchRecomputeStatus` ran 3,297 jobs until `08:30:17Z` (~50s).
- Verified on Job `1495` (Waymo) and Job `1641` (Stripe) that unverified/evidence-less `NumPy` matched cleanly once recompute committed (`cause (a)` and `cause (d)` ruled out; `cause (b)` stale matches during/after the 50s recompute window confirmed, plus missing write-time normalization `cause (c)` deferred to Step 3).
- Fixed `GET /jobs/{job_id}` (`backend/app/matching/routes.py`) to immediately recompute a stale TECH job detail on read, scoped `job_content_hashes` in `compute_profile_matches` to `selected_jobs`, and updated `frontend/src/App.tsx` so `selected` job detail refreshes when background recompute transitions `running -> done` and resume upload reports that saving/recompute started.
- Added regression tests in `backend/tests/test_matching_api.py` (`test_add_numpy_to_profile_recomputes_and_lists_numpy_in_matched_skills`, `test_stale_job_detail_refreshes_immediately_even_while_recompute_is_pending`).
- Validation: Ruff passed, mypy passed (69 source files), pytest passed (243 unit tests, 1 integration deselected), frontend TypeScript lint, Vitest (7 tests), and Vite build passed.

### Step 2 - Remove verified/unverified completely (complete)
- Removed `verification_status` and both evidence-validation rules (`mark_skills_without_evidence_unverified`, `validate_skill_evidence_references`) from `backend/app/profile/schema.py`; `evidence_refs` now accepts optional free-text "Where I used it" notes without matching experience/project IDs.
- Updated `backend/app/matching/explanations.py`, `scripts/seed_demo.py`, `data/demo_embeddings.json`, `frontend/src/api.ts`, `frontend/src/App.tsx`, and `frontend/src/style.css` to remove all verified/unverified badges and label `evidence_refs` as optional "Where I used it" notes.
- Added and applied Alembic migration `0016_remove_verification_status` to strip `verification_status` from stored `profiles.parsed_json` while keeping all 61 skills and updating `matches.profile_hash` in place (3,297/3,297 matches current; `labels` untouched).
- Updated tests in `backend/tests/test_profile.py` and `backend/tests/test_matching_api.py`; running full backend and frontend checks next.
- Validation: Ruff passed, mypy passed (70 source files), pytest passed (242 unit tests, 1 integration deselected), frontend lint, Vitest (7 tests), and Vite build passed.

### Step 3 - Normalize skills on every write (complete)
- Added cached `get_skill_normalizer()`, `canonical_names()`, and `alias_lookup()` in `backend/app/extraction/taxonomy.py`.
- Added `normalize_profile_skills()` and `MAX_PROFILE_SKILLS = 100` in `backend/app/profile/schema.py`, integrated into `ProfileSchema` (`PUT /profile`), `ProfileParser` (resume parse), and `GET /profile/taxonomy`. Variant spellings (`numpy`, `NumPy`, `Numpy`) merge into one canonical skill, unknown skills stay as custom skills (`is_custom=True`), and profiles exceeding 100 skills return HTTP 422 (or truncate to 100 on PDF parse).
- Updated `frontend/src/api.ts`, `frontend/src/App.tsx`, and `frontend/src/style.css` with taxonomy `<datalist>` autocomplete, blur normalization, `"Not in our skill list, so it won't match jobs."` inline notes for custom skills, and a 100-skill cap indicator.
- Regenerated `data/demo_embeddings.json` (`is_custom` field) and added 3 tests in `backend/tests/test_profile.py`.
- Validation: Ruff passed, mypy passed (70 source files), pytest passed (245 unit tests, 1 integration deselected), frontend lint, Vitest (7 tests), and Vite build passed.

### Step 4 - Individual anonymous visitor profiles and abuse limits (complete)
- Added `backend/app/profile/visitor.py` (`resolve_profile_user_id`, `get_or_create_profile`, `sync_profile_skills`, `reset_visitor_profile`, `cleanup_inactive_visitor_profiles`, `DEMO_SAMPLE_PROFILE_DATA`).
- Added migration `0017_visitor_profiles` (`profiles.is_owner`, `created_ip`, `last_active_at`, and per-profile `match_recompute_status` keyed by `profile_id`), preserving existing owner profile (`phase2a-profile-seed`), its 3,297 matches, and evaluation tables.
- Keyed `/profile`, `/profile/resume`, `/profile/sample`, `/profile/reset`, `/jobs`, `/jobs/{id}`, `/matches/*`, `/dashboard*`, and `/applications*` by caller's `X-Profile-Id` UUID (defaulting to owner in local dev when omitted; requiring valid UUID in `PUBLIC_DEMO=true` and rejecting malformed IDs with HTTP 400).
- Added cheap visitor matching (`skip_semantic=True`, `profile_skills_hash_for`, TECH jobs only, no embedding model or LLM) in `scoring.py` and `recompute.py`.
- Replaced Phase 6 read-only public-demo middleware in `backend/app/api/main.py` with per-IP + per-profile sliding-window rate limits, profile-scoped write allowlist in `PUBLIC_DEMO=true`, max profiles per IP per day (`MAX_PROFILES_PER_IP_PER_DAY=20`), and 14-day inactive visitor cleanup (`lifespan` + `scripts/cleanup_visitors.py`).
- Updated `frontend/src/api.ts`, `frontend/src/App.tsx`, and `frontend/src/style.css` to persist a UUID in `localStorage`, send `X-Profile-Id` on every request, show empty-profile onboarding (`"Upload your resume (PDF) or add your skills"` + `"Load sample profile"`), add `"Reset my profile"`, and display the 14-day anonymity footer note.
- Validation: Ruff passed, mypy passed (72 source files), pytest passed (244 unit tests, 1 integration deselected), frontend lint, Vitest (8 tests), and Vite build passed.

### Step 5 - Visitor isolation, normalization, and safety tests (complete)
- Added `backend/tests/test_visitor_profiles.py` with 8 tests covering: profile isolation and `X-Profile-Id` UUID validation, skill normalization + custom-skill flagging, equal treatment of evidenceless skills without `verification_status`, cheap coverage-only recompute after edit, 100-skill cap enforcement, per-IP daily profile-creation cap (`429`), 14-day inactive visitor cleanup (preserving owner and active visitors), and sample profile + reset onboarding.
- Made `cleanup_inactive_visitor_profiles()` explicitly delete child rows before deleting `Profile` so cascade cleanup works identically on both PostgreSQL and SQLite.
- Validation: Ruff passed, mypy passed (72 source files), pytest passed (252 unit tests, 1 integration deselected), frontend lint, Vitest (8 tests), and Vite build passed.

### Step 6 - Docs and deploy files (complete)
- Updated `README.md` with anonymous `X-Profile-Id` visitor profile behavior, the 14-day inactivity deletion privacy note, and a clarification that evaluation metrics were measured on the owner profile and labels rather than visitor profiles.
- Updated `docs/DEPLOY.md`, `render.yaml`, `netlify.toml`, and `scripts/smoke_test.py` for `RATE_LIMIT_PER_PROFILE_PER_MINUTE`, `MAX_PROFILES_PER_IP_PER_DAY`, `VISITOR_PROFILE_TTL_DAYS`, removal of `PUBLIC_PROFILE_EDITING_ENABLED` / `VITE_PUBLIC_DEMO`, and `X-Profile-Id` header usage.

## Phase 6 - Public demo hardening

### Step 1 - Read-only public demo (complete)
- Added a public-demo middleware that rejects every state-changing HTTP method before route handling.
- Profile editing and resume uploads remain disabled, and the frontend no longer exposes profile edit/add/remove controls or upload actions.
- Tracker save/update controls and match recomputation actions are hidden from the public demo UI.
- The public demo continues to read only the fixed fictitious profile ID.

### Step 2 - Public-safety confirmation (complete)
- Confirmed the in-process per-client rate limiter returns HTTP 429 after the configured request limit.
- Confirmed the profile upload route remains PDF-only and enforces the 5 MB limit in private/local mode.
- Confirmed public explanations use deterministic templates and never call the configured LLM.
- Confirmed normal demo seeding reads checked-in precomputed vectors and never loads Sentence Transformers.
- Confirmed `.env` is ignored and Docker build context excludes environment files and secret-like files.
- Added explicit `RATE_LIMIT_REQUESTS_PER_MINUTE=60` to the Render blueprint.
- Validation: targeted public/profile tests passed (23); non-integration suite passed (241); frontend lint, build, and Vitest passed; Docker image built and inspected with no `.env`, secret environment keys, real secret values, or Sentence Transformers package.
