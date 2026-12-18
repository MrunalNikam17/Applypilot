# ApplyPilot

## Live demo

Live demo: **[PLACEHOLDER - add deployed Netlify URL](https://example.com)**

Deployment instructions: [docs/DEPLOY.md](docs/DEPLOY.md)

ApplyPilot is a skill-grounded job search and application tracker. It compares a candidate profile with required job skills, explains the match with evidence, and keeps eligibility separate from skill match. It does not submit applications or claim skills on the candidate's behalf.

## Architecture

```mermaid
flowchart LR
  Browser[React + TypeScript + Tailwind]
  Proxy[Nginx static site and API proxy]
  API[FastAPI]
  DB[(PostgreSQL + pgvector)]
  Cache[(Redis)]
  Vectors[Precomputed embeddings]

  Browser --> Proxy
  Proxy --> API
  API --> DB
  API --> Vectors
  API -. ingestion/cache services .-> Cache
```

The demo seed uses precomputed vectors committed with the sample data. Normal startup does not download or load the embedding model.

## Run locally with Docker

Prerequisites: Docker Desktop with Compose enabled.

1. Copy the example environment file:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Build and start the application:
   ```powershell
   docker compose up --build
   ```
3. Open the UI at [http://localhost:8080](http://localhost:8080). The API is also available at [http://localhost:8000/docs](http://localhost:8000/docs).

On an empty Compose database, startup applies migrations and seeds a fictitious profile, one sample role, and its current match. The seed intentionally skips databases that already contain profile or job data. PostgreSQL and Redis data are stored in Compose volumes.

For frontend development outside Docker, run `docker compose up -d postgres redis backend`, then:

```powershell
Set-Location frontend
npm ci
npm run dev
```

The Vite development server proxies API requests to `http://localhost:8000`.

## What you can do

- Search TECH roles by keyword, location, work style, seniority, and target-domain filter; sort by skill match or recency.
- Open job details to review matched and missing required skills, optional "Where I used it" notes, bonus skills, eligibility, an explanation, and the original posting.
- See a coarse **Skill match** band: Strong, Moderate, or Low. The tooltip exposes the rough calibrated percentage; a missing score displays **Not enough data**.
- Edit profile skills with taxonomy autocomplete (up to 100 skills), parse a PDF resume (max 5 MB), load a sample profile, or reset your profile.
- Review band distribution and demand-ranked skill gaps.
- Save roles to the application tracker, set status, and add notes.

## How profiles and privacy work

- **Anonymous visitor profiles**: On your first visit, the browser generates a random UUID, stores it in `localStorage`, and sends it in the `X-Profile-Id` header on every API request. No login is required, and no endpoint can read or modify another visitor's profile.
- **Local development default**: When running locally (`PUBLIC_DEMO=false`) without an `X-Profile-Id` header, the backend defaults to the seeded owner profile (`phase2a-profile-seed`).
- **Privacy & retention**: Uploaded PDF resumes (PDF-only, max 5 MB) are parsed in memory and never stored as files on disk. Visitor profiles are stored anonymously and automatically deleted after **14 days** of inactivity (`VISITOR_PROFILE_TTL_DAYS=14`). Public deployments keep `PUBLIC_LLM_ENABLED=false` (explanations use safe templates).

## Evaluation results

These are the current required-skill `match_pct` results copied from [docs/eval_results.md](docs/eval_results.md). **Important**: these evaluation numbers were measured on the **owner's profile and 100 human labels** and do **not** apply to anonymous visitors' profiles. The mapping is a rough display scale, not a probability.

| Metric | Value | n |
|---|---:|---:|
| AUC (label >= 1) | 0.685 | 89 |
| AUC (label == 2) | 0.526 | 89 |
| Spearman | 0.198 | 89 |
| nDCG@10 | 0.394 | 89 |
| Null `match_pct` | 11 | 100 |

| Calibrated match_pct band | Jobs | Mean match_pct | Mean label | % label 2 |
|---|---:|---:|---:|---:|
| 0-20 | 0 | 0.00 | 0.000 | 0.0% |
| 20-40 | 45 | 37.96 | 0.778 | 22.2% |
| 40-60 | 2 | 50.96 | 1.000 | 50.0% |
| 60-80 | 42 | 63.07 | 1.238 | 33.3% |
| 80-100 | 0 | 0.00 | 0.000 | 0.0% |

## Screenshots

To add screenshots:

1. Run the app locally or open the deployed demo.
2. Sign in is not required.
3. Capture the search page at `docs/screenshots/search.png`, a job detail at `docs/screenshots/job-detail.png`, and the profile/tracker views at `docs/screenshots/profile.png` and `docs/screenshots/tracker.png`.
4. Use a 1440x900 browser viewport and avoid real personal information.

> Search page screenshot placeholder — add a capture at `docs/screenshots/search.png`.
> Job detail screenshot placeholder — add a capture at `docs/screenshots/job-detail.png`.
> Profile and tracker screenshot placeholders — add captures at `docs/screenshots/profile.png` and `docs/screenshots/tracker.png`.

## Limitations

- Single labeler; N=100; stratified sample; no held-out set.
- Semantic fit and nice-to-have showed no signal.
- The skill-match badge separates relevant from irrelevant roles but does not rank the best jobs first.
- The percentage is a rough display scale conditional on this sample, not a population probability.

## Roadmap

- **Tailoring:** evidence-backed resume and cover-letter tailoring with explicit user review.
- **Verification:** verify profile claims against evidence records before presenting them for applications.
- Deployment and monitoring for the public demo.

## Development checks

Backend, from the repository root:

```powershell
ruff check backend scripts
mypy backend/app scripts/seed_demo.py
pytest
```

Frontend:

```powershell
Set-Location frontend
npm ci
npm run lint
npm test
npm run build
```
