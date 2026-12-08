-- InterPrep Vault — Neon PostgreSQL Schema, pgvector, and Row Level Security
--
-- IMPORTANT BEFORE RUNNING IN NEON:
-- 1. Replace 'CHANGE_ME_STRONG_PASSWORD' below with a strong password before executing.
-- 2. Configure your application's DATABASE_URL to connect as `app_user` (NOBYPASSRLS),
--    NOT `neondb_owner`, so PostgreSQL Row Level Security is strictly enforced.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS prep_notes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding VECTOR(768),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_prep_notes_user_id
    ON prep_notes (user_id);

-- HNSW supports empty tables and fast cosine distance (<=>) lookups.
CREATE INDEX IF NOT EXISTS idx_prep_notes_embedding_hnsw
    ON prep_notes USING hnsw (embedding vector_cosine_ops);

-- Restricted application role that cannot bypass Row Level Security.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
        CREATE ROLE app_user
            LOGIN
            PASSWORD 'CHANGE_ME_STRONG_PASSWORD'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    ELSE
        ALTER ROLE app_user
            WITH LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO app_user;
REVOKE ALL ON TABLE users, prep_notes FROM app_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE users, prep_notes TO app_user;

-- Enforce tenant isolation on prep_notes at the database layer.
ALTER TABLE prep_notes ENABLE ROW LEVEL SECURITY;
ALTER TABLE prep_notes FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS prep_notes_user_isolation ON prep_notes;
CREATE POLICY prep_notes_user_isolation
    ON prep_notes
    FOR ALL
    USING (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid)
    WITH CHECK (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid);
