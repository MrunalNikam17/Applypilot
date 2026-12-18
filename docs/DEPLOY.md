# Deploy ApplyPilot

This guide deploys the backend on Render, the frontend on Netlify, and PostgreSQL with pgvector on Neon. In public mode (`PUBLIC_DEMO=true`), each visitor gets an anonymous profile keyed by a browser-generated `X-Profile-Id` UUID, can edit their own profile, upload a PDF resume, track applications, and run coverage-only matching, and inactive visitor profiles are automatically deleted after 14 days.

## 1. Create accounts

1. Create or sign in to GitHub.
2. Create a Neon account and project.
3. Create a Render account.
4. Create a Netlify account.
5. Push this repository to GitHub.

## 2. Create the hosted PostgreSQL database

1. In Neon, create a project and database.
2. Open Neon SQL Editor and run:
   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ```
3. Copy the pooled Neon connection string.
4. Convert it to SQLAlchemy psycopg format by prefixing the URL with `postgresql+psycopg://`.
5. Never commit this URL or any password to Git.

## 3. Deploy the backend on Render

1. In Render, choose **New > Blueprint** and select this GitHub repository.
2. Render will read `render.yaml` and create `applypilot-api`.
3. Set `DATABASE_URL` to the Neon pooled URL in **Environment**.
4. Set `CORS_ALLOWED_ORIGINS` to the exact Netlify frontend origin, for example `https://your-site.netlify.app`.
5. If LLM access is desired for a private deployment, set `PUBLIC_LLM_ENABLED=true`; leave it `false` for the public demo.
6. Deploy. Render runs migrations and seeds the demo during backend startup.

Required production variables:

- `DATABASE_URL`: Neon pooled SQLAlchemy URL.
- `CORS_ALLOWED_ORIGINS`: exact comma-separated frontend origins.
- `ENVIRONMENT=production`
- `PUBLIC_DEMO=true`
- `PUBLIC_LLM_ENABLED=false`
- `RATE_LIMIT_REQUESTS_PER_MINUTE=60`
- `RATE_LIMIT_PER_PROFILE_PER_MINUTE=60`
- `MAX_PROFILES_PER_IP_PER_DAY=20`
- `VISITOR_PROFILE_TTL_DAYS=14`
- `EMBEDDING_MODEL=BAAI/bge-small-en-v1.5`
- `EMBEDDING_DIM=384`

Optional secrets such as `LLM_API_KEY` or ingestion API keys must be set in Render only and must remain unset for the public demo.

The public demo image does not install the embedding model or any optional LLM/ingestion secret. It uses the checked-in precomputed vectors and the fictitious profile seed.

## 4. Run migrations and seed manually

From a machine with the Neon URL:

```powershell
$env:DATABASE_URL="postgresql+psycopg://..."
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe scripts\seed_demo.py
```

To load public real postings, explicit opt-in only:

```powershell
.\.venv\Scripts\python.exe scripts\seed_demo.py --real-postings --source all --limit 500
```

This real-posting option is capped at 500 and preserves original posting URLs and ATS source labels. It does not add a real profile or resume.

## 5. Deploy the frontend on Netlify

1. In Netlify, choose **Add new site > Import an existing project** and select GitHub.
2. Use `netlify.toml`; base is `frontend`, build is `npm ci && npm run build`, publish is `dist`.
3. Set the build-time environment variable:
   - `VITE_API_BASE_URL=https://your-render-service.onrender.com`
4. Deploy.
5. Copy the final Netlify origin and set it exactly in Render's `CORS_ALLOWED_ORIGINS`.
6. Redeploy the Render backend after changing CORS.

## 6. Verify

```powershell
python scripts\smoke_test.py https://your-render-service.onrender.com
```

Then open the Netlify URL and confirm `/health`, jobs, profile, job detail, and match status.

## 7. Rollback and redeploy

- Render: open **Deploys**, select a previous successful deploy, and use **Rollback** or redeploy the same commit.
- Netlify: open **Deploys**, select a previous successful deployment, and publish it.
- Neon migrations: do not drop the database for rollback. Redeploy the prior application commit and use the reviewed Alembic downgrade command only if the migration change is known to be reversible.
- For configuration-only fixes, update the environment variable and redeploy; no seed rerun is required unless demo data changed.
