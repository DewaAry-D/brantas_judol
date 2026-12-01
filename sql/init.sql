-- Skema Database PostgreSQL (Neon DB / Supabase Pooler Compatible)
-- Tahap 1: Tabel urls beserta index untuk SKIP LOCKED, Stale Lock Recovery, Snowball Locking, dan Dashboard.

CREATE TABLE IF NOT EXISTS urls (
    id SERIAL PRIMARY KEY,
    normalized_url TEXT UNIQUE NOT NULL,
    raw_url TEXT NOT NULL,
    source TEXT NOT NULL,           -- 'certstream', 'snowball', 'dork', 'linkbio'
    status TEXT NOT NULL DEFAULT 'NEW', -- 'NEW', 'PROCESSING', 'READY_TO_SUBMIT', 'NEEDS_REVIEW', 'CLAIMED', 'SUBMITTED', 'DEAD', 'REJECTED_PREFILTER', 'REJECTED_AI'
    http_status INTEGER,
    ai_category TEXT,
    ai_confidence REAL,
    ai_reason TEXT,
    snowball_status TEXT NOT NULL DEFAULT 'PENDING', -- 'PENDING', 'PROCESSING', 'DONE'
    snowball_locked_by TEXT,        -- WORKER_ID snowball (Laptop 2 / Laptop 3)
    snowball_locked_at TIMESTAMPTZ,
    locked_by TEXT,                 -- WORKER_ID atau nama petugas piket
    locked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    submitted_at TIMESTAMPTZ
);

-- Migrasi idempoten jika tabel urls sudah pernah dibuat sebelum penambahan kolom snowball locking
ALTER TABLE urls ADD COLUMN IF NOT EXISTS snowball_status TEXT NOT NULL DEFAULT 'PENDING';
ALTER TABLE urls ADD COLUMN IF NOT EXISTS snowball_locked_by TEXT;
ALTER TABLE urls ADD COLUMN IF NOT EXISTS snowball_locked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_urls_status
    ON urls (status);

CREATE INDEX IF NOT EXISTS idx_urls_locked_at
    ON urls (locked_at)
    WHERE status = 'PROCESSING';

DROP INDEX IF EXISTS idx_urls_snowball_pending;

CREATE INDEX IF NOT EXISTS idx_urls_snowball_pending
    ON urls (id)
    WHERE status = 'READY_TO_SUBMIT' AND snowball_status = 'PENDING';

CREATE INDEX IF NOT EXISTS idx_urls_snowball_locked_at
    ON urls (snowball_locked_at)
    WHERE snowball_status = 'PROCESSING';

CREATE INDEX IF NOT EXISTS idx_urls_claimed_by
    ON urls (locked_by, locked_at)
    WHERE status = 'CLAIMED';
