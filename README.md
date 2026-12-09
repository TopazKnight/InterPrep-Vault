# InterPrep Vault

Private interview preparation vault built with **FastAPI**, **Neon PostgreSQL** (`pgvector` + Row Level Security), **Google Gemini** (`text-embedding-004` + `gemini-3.5-flash-lite`), **Docker**, and **Prometheus / Grafana**.

# Website Link
https://inter-prep-vault.vercel.app?_vercel_share=xYcg6AsZezbNms9MKESImruy6QXZ7Aa7

## Project Layout

```
interview-prep-vault/
├── app/
│   ├── main.py          # FastAPI routes (/auth, /notes, /prep-answer, /health, /metrics)
│   ├── db.py            # Async psycopg3 pool + transactional RLS helper
│   ├── auth.py          # bcrypt password hashing + HS256 JWT HTTP-only cookies / Bearer
│   ├── ai.py            # Gemini 768-dim embeddings & grounded STAR answer generation
│   └── static/
│       └── index.html   # Same-origin single-page UI
├── sql/
│   └── init.sql         # pgvector extension, schema, app_user (NOBYPASSRLS), RLS policies
├── monitoring/
│   ├── prometheus.yml
│   └── grafana/provisioning/datasources/prometheus.yml
├── scripts/
│   ├── test_rls.py      # Cross-tenant isolation verification
│   └── load_test.py     # Burst traffic generator for Prometheus/Grafana
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

## 1. Initialize Neon PostgreSQL

1. Open your Neon SQL Editor (connected as `neondb_owner`).
2. Review [`sql/init.sql`](sql/init.sql) and replace `'CHANGE_ME_STRONG_PASSWORD'` with a strong password.
3. Run [`sql/init.sql`](sql/init.sql) to:
   - Enable `pgvector`.
   - Create `users` and `prep_notes` (`embedding VECTOR(768)` + HNSW index).
   - Create the restricted `app_user` role with `NOBYPASSRLS` and minimal `SELECT, INSERT, UPDATE, DELETE` privileges.
   - Enable and force Row Level Security on `prep_notes` scoped to `app.current_user_id`.

## 2. Configure Environment Variables

Copy `.env.example` to `.env` and fill in your server-side secrets:

```bash
cp .env.example .env
```

- `DATABASE_URL`: Use the `app_user` credentials created in step 1 (never `neondb_owner`, or RLS will be bypassed).
- `JWT_SECRET`: Generate a random secret (`python -c "import secrets; print(secrets.token_hex(32))"`).
- `GEMINI_API_KEY`: Your Google Gemini API key.

## 3. Run Locally with Docker Compose

```bash
docker compose up --build
```

- **App & UI:** http://localhost:8000
- **Healthcheck:** http://localhost:8000/health
- **Prometheus:** http://localhost:9090
- **Grafana:** http://localhost:3000 (default `admin` / `admin`, Prometheus datasource pre-provisioned)

## 4. Verify RLS Isolation & Populate Dashboards

With the stack running (and `httpx` installed locally or inside the container):

```bash
python scripts/test_rls.py --base-url http://localhost:8000
python scripts/load_test.py --base-url http://localhost:8000
```

## 5. Deploy to Render or Railway

1. Deploy from the root [`Dockerfile`](Dockerfile). The container listens on `0.0.0.0:$PORT` (default `8000`).
2. Set `DATABASE_URL`, `JWT_SECRET`, `GEMINI_API_KEY`, and `COOKIE_SECURE=true` in your hosting provider's environment settings.
3. To scrape your deployed HTTPS `/metrics` endpoint from Prometheus, uncomment the `interprep-vault-prod` job in [`monitoring/prometheus.yml`](monitoring/prometheus.yml) and replace `your-app.onrender.com` with your live hostname.
