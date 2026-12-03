-- Migrasi idempoten untuk cap per root_domain, tipe halaman, target Indonesia, dan kedalaman snowball.
-- Catatan kebijakan: Sengaja TIDAK memasang trigger pembatas READY_TO_SUBMIT di DB karena ada alur review AI
-- eksternal yang mempromosikan NEEDS_REVIEW -> READY_TO_SUBMIT secara langsung.

ALTER TABLE urls ADD COLUMN IF NOT EXISTS root_domain TEXT;
ALTER TABLE urls ADD COLUMN IF NOT EXISTS page_type TEXT;
ALTER TABLE urls ADD COLUMN IF NOT EXISTS targets_indonesia BOOLEAN;
ALTER TABLE urls ADD COLUMN IF NOT EXISTS snowball_depth INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_urls_root_domain
    ON urls (root_domain);

CREATE INDEX IF NOT EXISTS idx_urls_snowball_seed
    ON urls (id)
    WHERE status = 'READY_TO_SUBMIT'
      AND snowball_status = 'PENDING'
      AND page_type = 'operator'
      AND targets_indonesia IS TRUE;
