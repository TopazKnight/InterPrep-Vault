# InterPrep Vault — System Flowchart

End-to-end architecture, request routing, Row Level Security (RLS), Gemini RAG pipeline, and observability stack for InterPrep Vault.

```mermaid
flowchart TD
    subgraph CLIENTS["Clients"]
        SPA["Browser SPA<br/>app/static/index.html"]
        SCRIPTS["Verification & Load Scripts<br/>scripts/test_rls.py & scripts/load_test.py"]
    end

    subgraph API["FastAPI Backend — app/main.py (:8000)"]
        SPA_ROUTE["GET /<br/>Serve Same-Origin SPA"]
        AUTH_ROUTES["Auth Endpoints<br/>POST /auth/register, /auth/login, /auth/logout<br/>GET /auth/me"]
        JWT_GUARD{"get_current_user()<br/>Verify HS256 JWT<br/>HTTP-only cookie or Bearer"}
        UNAUTHORIZED["HTTP 401<br/>Authentication required"]
        NOTES_ROUTES["Notes CRUD<br/>GET/POST /notes<br/>GET/PUT/DELETE /notes/{id}"]
        PREP_ROUTE["POST /prep-answer<br/>STAR RAG Pipeline"]
        HEALTH_ROUTE["GET /health<br/>SELECT 1 Readiness Probe"]
        METRICS_ROUTE["GET /metrics<br/>prometheus-fastapi-instrumentator"]
    end

    subgraph AUTH_MOD["Auth & Session — app/auth.py"]
        BCRYPT["bcrypt (12 rounds)<br/>via asyncio.to_thread()"]
        JWT_MINT["Mint HS256 JWT<br/>Set SameSite=Lax HTTP-only cookie"]
    end

    subgraph AI_MOD["Google Gemini — app/ai.py (30s timeout, outside DB tx)"]
        EMBED_DOC["embed_text(RETRIEVAL_DOCUMENT)<br/>gemini-embedding-001 (768 dims)"]
        EMBED_QUERY["embed_text(RETRIEVAL_QUERY)<br/>gemini-embedding-001 (768 dims)"]
        MATCH_CHECK{"Matched notes<br/>found?"}
        GEMINI_CHAT["generate_star_answer()<br/>gemini-3.5-flash-lite (temp 0.4)"]
        EMPTY_TMPL["Built-in Empty-Vault<br/>STAR Guidance Template"]
    end

    subgraph DB_MOD["Neon PostgreSQL — app/db.py & sql/init.sql"]
        POOL["AsyncConnectionPool (app_user)<br/>NOBYPASSRLS & prepare_threshold=None"]
        DB_CUR["db_cursor()<br/>Standard Transaction"]
        RLS_CUR["rls_cursor(user_id)<br/>set_config('app.current_user_id', uid, true)"]
        USERS_TBL[("users table<br/>id, email, password_hash")]
        HNSW_SET["SET LOCAL hnsw.iterative_scan<br/>= 'relaxed_order'"]
        NOTES_TBL[("prep_notes table<br/>FORCE ROW LEVEL SECURITY<br/>VECTOR(768) HNSW cosine distance")]
    end

    subgraph OBS["Observability — docker-compose.yml"]
        PROM["Prometheus (:9090)<br/>Scrapes app:8000/metrics every 15s"]
        GRAF["Grafana (:3000)<br/>Pre-provisioned Prometheus Datasource"]
    end

    SPA -->|"HTTP Requests"| SPA_ROUTE
    SPA --> AUTH_ROUTES
    SPA --> NOTES_ROUTES
    SPA --> PREP_ROUTE
    SCRIPTS -->|"RLS & Burst Tests"| AUTH_ROUTES
    SCRIPTS --> NOTES_ROUTES
    SCRIPTS --> PREP_ROUTE

    AUTH_ROUTES -->|"/register & /login"| BCRYPT
    BCRYPT --> DB_CUR
    DB_CUR --> POOL
    POOL --> USERS_TBL
    BCRYPT --> JWT_MINT
    AUTH_ROUTES -->|"/auth/me"| JWT_GUARD

    NOTES_ROUTES --> JWT_GUARD
    PREP_ROUTE --> JWT_GUARD
    JWT_GUARD -->|"Invalid / Missing Token"| UNAUTHORIZED
    JWT_GUARD -->|"Authenticated user_id"| NOTES_ROUTES
    JWT_GUARD -->|"Authenticated user_id"| PREP_ROUTE

    NOTES_ROUTES -->|"POST / PUT"| EMBED_DOC
    EMBED_DOC -->|"768-dim Vector"| RLS_CUR
    NOTES_ROUTES -->|"GET / DELETE"| RLS_CUR

    PREP_ROUTE --> EMBED_QUERY
    EMBED_QUERY -->|"768-dim Vector"| RLS_CUR
    RLS_CUR --> POOL
    RLS_CUR --> HNSW_SET
    HNSW_SET --> NOTES_TBL
    NOTES_TBL -->|"Top-K Matched Notes"| MATCH_CHECK
    MATCH_CHECK -->|"Yes"| GEMINI_CHAT
    MATCH_CHECK -->|"No"| EMPTY_TMPL

    HEALTH_ROUTE --> DB_CUR
    PROM -->|"Scrape /metrics"| METRICS_ROUTE
    GRAF -->|"PromQL Queries"| PROM

    classDef client fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e;
    classDef api fill:#ede9fe,stroke:#7c3aed,color:#2e1065;
    classDef guard fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef err fill:#fee2e2,stroke:#dc2626,color:#7f1d1d;
    classDef ai fill:#dcfce7,stroke:#16a34a,color:#14532d;
    classDef db fill:#f1f5f9,stroke:#475569,color:#0f172a;
    classDef obs fill:#ffedd5,stroke:#ea580c,color:#7c2d12;

    class SPA,SCRIPTS client;
    class SPA_ROUTE,AUTH_ROUTES,NOTES_ROUTES,PREP_ROUTE,HEALTH_ROUTE,METRICS_ROUTE,BCRYPT,JWT_MINT api;
    class JWT_GUARD,MATCH_CHECK guard;
    class UNAUTHORIZED err;
    class EMBED_DOC,EMBED_QUERY,GEMINI_CHAT,EMPTY_TMPL ai;
    class POOL,DB_CUR,RLS_CUR,USERS_TBL,HNSW_SET,NOTES_TBL db;
    class PROM,GRAF obs;
```

## Using in `README.md`

Link to this flowchart from [`README.md`](../README.md) with:

```markdown
See the [System Flowchart](project%20folder/flowchart.md) for the full request, RLS, Gemini RAG, and monitoring flow.
```
