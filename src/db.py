"""Connection pool PostgreSQL, deduplikasi ON CONFLICT, FOR UPDATE SKIP LOCKED, dan Stale Lock Recovery."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

import asyncpg

from src.config import Settings, settings as default_settings
from src.normalizer import extract_domain, normalize_url, root_domain

STATUS_NEW = "NEW"
STATUS_PROCESSING = "PROCESSING"
STATUS_READY_TO_SUBMIT = "READY_TO_SUBMIT"
STATUS_NEEDS_REVIEW = "NEEDS_REVIEW"
STATUS_CLAIMED = "CLAIMED"
STATUS_SUBMITTED = "SUBMITTED"
STATUS_DEAD = "DEAD"
STATUS_REJECTED_PREFILTER = "REJECTED_PREFILTER"
STATUS_REJECTED_AI = "REJECTED_AI"

VALID_STATUSES = frozenset(
    {
        STATUS_NEW,
        STATUS_PROCESSING,
        STATUS_READY_TO_SUBMIT,
        STATUS_NEEDS_REVIEW,
        STATUS_CLAIMED,
        STATUS_SUBMITTED,
        STATUS_DEAD,
        STATUS_REJECTED_PREFILTER,
        STATUS_REJECTED_AI,
    }
)

SNOWBALL_PENDING = "PENDING"
SNOWBALL_PROCESSING = "PROCESSING"
SNOWBALL_DONE = "DONE"

MAX_URLS_PER_ROOT_DOMAIN = 5
MAX_SNOWBALL_DEPTH = 2

VALID_SNOWBALL_STATUSES = frozenset(
    {
        SNOWBALL_PENDING,
        SNOWBALL_PROCESSING,
        SNOWBALL_DONE,
    }
)


class Database:
    """Wrapper asyncpg pool yang aman untuk 4 laptop dan Neon/Supabase Connection Pooler."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or default_settings
        self._pool: asyncpg.Pool | None = None

    @property
    def pool(self) -> asyncpg.Pool:
        """Kembalikan pool aktif atau raise RuntimeError jika belum terhubung."""
        if self._pool is None:
            raise RuntimeError(
                "Database pool belum diinisialisasi. Panggil await db.connect() terlebih dahulu."
            )
        return self._pool

    async def connect(self) -> None:
        """Buka connection pool dengan statement_cache_size=0 agar kompatibel dengan PgBouncer (-pooler)."""
        if self._pool is not None:
            return

        dsn = self._settings.require_database_url()
        self._pool = await asyncpg.create_pool(
            dsn=dsn,
            min_size=self._settings.db_pool_min,
            max_size=self._settings.db_pool_max,
            statement_cache_size=0,
            command_timeout=30.0,
            max_inactive_connection_lifetime=300.0,
        )

    async def close(self) -> None:
        """Tutup connection pool secara rapi."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def __aenter__(self) -> Database:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def health_check(self) -> bool:
        """Verifikasi koneksi ke database Cloud PostgreSQL."""
        async with self.pool.acquire() as conn:
            result = await conn.fetchval("SELECT 1")
            return result == 1

    async def insert_urls(
        self,
        raw_urls: Iterable[str],
        source: str,
        snowball_depth: int = 0,
        max_per_root: int = MAX_URLS_PER_ROOT_DOMAIN,
    ) -> int:
        """Validasi, normalisasi, deduplikasi dalam batch, lalu insert maksimal max_per_root per root_domain."""
        if max_per_root <= 0:
            return 0

        deduped: dict[str, str] = {}
        for raw in raw_urls:
            if not isinstance(raw, str):
                continue
            normalized = normalize_url(raw)
            if normalized is None:
                continue
            if normalized not in deduped:
                deduped[normalized] = raw.strip()

        if not deduped:
            return 0

        normalized_list = list(deduped.keys())
        raw_list = list(deduped.values())
        root_list = [root_domain(norm) or extract_domain(norm) for norm in normalized_list]

        query = """
            WITH incoming AS (
                SELECT
                    u.normalized_url,
                    u.raw_url,
                    u.root_domain,
                    $4::int AS snowball_depth
                FROM UNNEST($1::text[], $2::text[], $3::text[])
                     AS u(normalized_url, raw_url, root_domain)
            ),
            existing_counts AS (
                SELECT root_domain, COUNT(*)::int AS cnt
                FROM urls
                WHERE root_domain = ANY($3::text[])
                GROUP BY root_domain
            ),
            ranked AS (
                SELECT
                    i.*,
                    COALESCE(e.cnt, 0) AS already,
                    ROW_NUMBER() OVER (
                        PARTITION BY i.root_domain
                        ORDER BY i.normalized_url
                    ) AS rn
                FROM incoming i
                LEFT JOIN existing_counts e ON e.root_domain = i.root_domain
            ),
            inserted AS (
                INSERT INTO urls (
                    normalized_url, raw_url, source, status,
                    root_domain, snowball_depth
                )
                SELECT
                    normalized_url, raw_url, $5, 'NEW',
                    root_domain, snowball_depth
                FROM ranked
                WHERE already + rn <= $6
                ON CONFLICT (normalized_url) DO NOTHING
                RETURNING 1
            )
            SELECT COUNT(*) FROM inserted
        """
        async with self.pool.acquire() as conn:
            inserted_count = await conn.fetchval(
                query,
                normalized_list,
                raw_list,
                root_list,
                snowball_depth,
                source,
                max_per_root,
            )
            return int(inserted_count or 0)

    async def fetch_next_batch(self, worker_id: str, batch_size: int = 10) -> list[dict[str, Any]]:
        """Ambil batch URL berstatus NEW secara atomik menggunakan FOR UPDATE SKIP LOCKED."""
        if batch_size <= 0:
            return []

        query = """
            WITH picked AS (
                SELECT id
                FROM urls
                WHERE status = 'NEW'
                ORDER BY id ASC
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            UPDATE urls AS u
            SET status = 'PROCESSING',
                locked_by = $1,
                locked_at = NOW()
            FROM picked
            WHERE u.id = picked.id
            RETURNING u.id, u.normalized_url, u.raw_url, u.source, u.created_at
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, worker_id, batch_size)
            return [dict(row) for row in rows]

    async def update_verdict(
        self,
        url_id: int,
        status: str,
        http_status: int | None = None,
        ai_category: str | None = None,
        ai_confidence: float | None = None,
        ai_reason: str | None = None,
        worker_id: str | None = None,
        page_type: str | None = None,
        targets_indonesia: bool | None = None,
    ) -> None:
        """Simpan hasil Pre-Filter / DeepSeek Judge dan bebaskan locked_at."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Status tidak valid: {status!r}")

        query = """
            UPDATE urls
            SET status = $2,
                http_status = $3,
                ai_category = $4,
                ai_confidence = $5,
                ai_reason = $6,
                locked_by = COALESCE($7, locked_by),
                locked_at = NULL,
                page_type = COALESCE($8, page_type),
                targets_indonesia = COALESCE($9, targets_indonesia)
            WHERE id = $1
        """
        async with self.pool.acquire() as conn:
            await conn.execute(
                query,
                url_id,
                status,
                http_status,
                ai_category,
                ai_confidence,
                ai_reason,
                worker_id,
                page_type,
                targets_indonesia,
            )

    async def recover_stale_locks(self, stale_minutes: int | None = None) -> int:
        """Reset baris PROCESSING yang terkunci melebihi batas menit kembali ke NEW."""
        minutes = stale_minutes if stale_minutes is not None else self._settings.stale_lock_minutes
        query = """
            WITH recovered AS (
                UPDATE urls
                SET status = 'NEW',
                    locked_by = NULL,
                    locked_at = NULL
                WHERE status = 'PROCESSING'
                  AND locked_at < NOW() - ($1 * INTERVAL '1 minute')
                RETURNING 1
            )
            SELECT COUNT(*) FROM recovered
        """
        async with self.pool.acquire() as conn:
            count = await conn.fetchval(query, minutes)
            return int(count or 0)

    async def fetch_snowball_batch(
        self,
        worker_id: str,
        batch_size: int = 10,
        max_depth: int = MAX_SNOWBALL_DEPTH,
    ) -> list[dict[str, Any]]:
        """Ambil URL operator Indonesia berstatus snowball PENDING dengan depth < max_depth."""
        if batch_size <= 0 or max_depth <= 0:
            return []

        query = """
            WITH picked AS (
                SELECT id
                FROM urls
                WHERE status = 'READY_TO_SUBMIT'
                  AND snowball_status = 'PENDING'
                  AND page_type = 'operator'
                  AND targets_indonesia IS TRUE
                  AND COALESCE(snowball_depth, 0) < $3
                ORDER BY id ASC
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            UPDATE urls AS u
            SET snowball_status = 'PROCESSING',
                snowball_locked_by = $1,
                snowball_locked_at = NOW()
            FROM picked
            WHERE u.id = picked.id
            RETURNING u.id, u.normalized_url, u.raw_url, u.source, u.snowball_depth
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, worker_id, batch_size, max_depth)
            return [dict(row) for row in rows]

    async def mark_snowball_done(self, url_id: int) -> None:
        """Tandai URL selesai di-crawl oleh worker snowball."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE urls
                SET snowball_status = 'DONE',
                    snowball_locked_at = NULL
                WHERE id = $1
                """,
                url_id,
            )

    async def reset_snowball_status(self, url_id: int) -> None:
        """Kembalikan snowball_status ke PENDING jika crawl gagal sementara."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE urls
                SET snowball_status = 'PENDING',
                    snowball_locked_by = NULL,
                    snowball_locked_at = NULL
                WHERE id = $1
                """,
                url_id,
            )

    async def recover_stale_snowball_locks(self, stale_minutes: int | None = None) -> int:
        """Reset baris snowball PROCESSING yang terkunci melebihi batas menit kembali ke PENDING."""
        minutes = stale_minutes if stale_minutes is not None else self._settings.stale_lock_minutes
        query = """
            WITH recovered AS (
                UPDATE urls
                SET snowball_status = 'PENDING',
                    snowball_locked_by = NULL,
                    snowball_locked_at = NULL
                WHERE snowball_status = 'PROCESSING'
                  AND snowball_locked_at < NOW() - ($1 * INTERVAL '1 minute')
                RETURNING 1
            )
            SELECT COUNT(*) FROM recovered
        """
        async with self.pool.acquire() as conn:
            count = await conn.fetchval(query, minutes)
            return int(count or 0)

    async def fetch_ready_for_recheck(
        self,
        limit: int = 100,
        after_id: int = 0,
    ) -> list[dict[str, Any]]:
        """Ambil batch URL READY_TO_SUBMIT secara berurutan untuk skrip recheck pra-submit."""
        if limit <= 0:
            return []

        query = """
            SELECT id, normalized_url, raw_url, source, http_status
            FROM urls
            WHERE status = 'READY_TO_SUBMIT'
              AND id > $1
            ORDER BY id ASC
            LIMIT $2
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, after_id, limit)
            return [dict(row) for row in rows]

    async def claim_batch_for_submit(
        self,
        claimer: str,
        limit: int = 20,
        sort_order: str = "oldest",
    ) -> list[dict[str, Any]]:
        """Kunci maksimal 20 URL READY_TO_SUBMIT menjadi CLAIMED atas nama petugas piket."""
        if limit <= 0:
            return []
        if sort_order not in {"oldest", "newest"}:
            raise ValueError(f"sort_order tidak valid: {sort_order}")

        query_oldest = """
            WITH picked AS (
                SELECT id
                FROM urls
                WHERE status = 'READY_TO_SUBMIT'
                ORDER BY id ASC
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            UPDATE urls AS u
            SET status = 'CLAIMED',
                locked_by = $1,
                locked_at = NOW()
            FROM picked
            WHERE u.id = picked.id
            RETURNING u.id, u.normalized_url, u.raw_url, u.source, u.ai_category, u.ai_confidence, u.ai_reason
        """
        query_newest = """
            WITH picked AS (
                SELECT id
                FROM urls
                WHERE status = 'READY_TO_SUBMIT'
                ORDER BY id DESC
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            UPDATE urls AS u
            SET status = 'CLAIMED',
                locked_by = $1,
                locked_at = NOW()
            FROM picked
            WHERE u.id = picked.id
            RETURNING u.id, u.normalized_url, u.raw_url, u.source, u.ai_category, u.ai_confidence, u.ai_reason
        """
        query = query_newest if sort_order == "newest" else query_oldest
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, claimer, limit)
            result = [dict(row) for row in rows]
            result.sort(key=lambda r: int(r["id"]), reverse=(sort_order == "newest"))
            return result

    async def get_claimed_by_user(self, claimer: str) -> list[dict[str, Any]]:
        """Ambil daftar URL yang sedang berstatus CLAIMED oleh petugas tertentu."""
        query = """
            SELECT id, normalized_url, raw_url, source, ai_category, ai_confidence, locked_at
            FROM urls
            WHERE status = 'CLAIMED'
              AND locked_by = $1
            ORDER BY locked_at ASC, id ASC
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, claimer)
            return [dict(row) for row in rows]

    async def mark_submitted(
        self,
        url_ids: Sequence[int],
        claimer: str | None = None,
    ) -> int:
        """Tandai batch CLAIMED sebagai SUBMITTED dan catat waktu submit."""
        ids = [int(url_id) for url_id in url_ids]
        if not ids:
            return 0

        query = """
            WITH updated AS (
                UPDATE urls
                SET status = 'SUBMITTED',
                    submitted_at = NOW(),
                    locked_at = NULL,
                    locked_by = COALESCE($2, locked_by)
                WHERE id = ANY($1::int[])
                  AND status = 'CLAIMED'
                RETURNING 1
            )
            SELECT COUNT(*) FROM updated
        """
        async with self.pool.acquire() as conn:
            count = await conn.fetchval(query, ids, claimer)
            return int(count or 0)

    async def release_claimed(
        self,
        url_ids: Sequence[int],
        claimer: str | None = None,
    ) -> int:
        """Kembalikan URL CLAIMED ke READY_TO_SUBMIT jika petugas batal mengirim."""
        ids = [int(url_id) for url_id in url_ids]
        if not ids:
            return 0

        if claimer is not None:
            query = """
                WITH released AS (
                    UPDATE urls
                    SET status = 'READY_TO_SUBMIT',
                        locked_by = NULL,
                        locked_at = NULL
                    WHERE id = ANY($1::int[])
                      AND status = 'CLAIMED'
                      AND locked_by = $2
                    RETURNING 1
                )
                SELECT COUNT(*) FROM released
            """
            params: tuple[Any, ...] = (ids, claimer)
        else:
            query = """
                WITH released AS (
                    UPDATE urls
                    SET status = 'READY_TO_SUBMIT',
                        locked_by = NULL,
                        locked_at = NULL
                    WHERE id = ANY($1::int[])
                      AND status = 'CLAIMED'
                    RETURNING 1
                )
                SELECT COUNT(*) FROM released
            """
            params = (ids,)

        async with self.pool.acquire() as conn:
            count = await conn.fetchval(query, *params)
            return int(count or 0)

    async def get_dashboard_stats(self) -> dict[str, Any]:
        """Agregasi statistik real-time dan metrik untuk dashboard & write-up Top 3."""
        async with self.pool.acquire() as conn:
            status_rows = await conn.fetch(
                "SELECT status, COUNT(*) AS cnt FROM urls GROUP BY status"
            )
            source_rows = await conn.fetch(
                "SELECT source, COUNT(*) AS cnt FROM urls GROUP BY source ORDER BY cnt DESC"
            )
            category_rows = await conn.fetch(
                """
                SELECT ai_category, COUNT(*) AS cnt
                FROM urls
                WHERE ai_category IS NOT NULL
                GROUP BY ai_category
                ORDER BY cnt DESC
                """
            )
            worker_rows = await conn.fetch(
                """
                SELECT
                    locked_by,
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE status = 'READY_TO_SUBMIT') AS ready_to_submit,
                    COUNT(*) FILTER (WHERE status = 'CLAIMED') AS claimed,
                    COUNT(*) FILTER (WHERE status = 'SUBMITTED') AS submitted,
                    COUNT(*) FILTER (WHERE status IN ('DEAD', 'REJECTED_PREFILTER', 'REJECTED_AI')) AS rejected
                FROM urls
                WHERE locked_by IS NOT NULL
                GROUP BY locked_by
                ORDER BY total DESC
                """
            )
            submitted_last_hour = await conn.fetchval(
                """
                SELECT COUNT(*)
                FROM urls
                WHERE status = 'SUBMITTED'
                  AND submitted_at >= NOW() - INTERVAL '1 hour'
                """
            )

        by_status = {row["status"]: int(row["cnt"]) for row in status_rows}
        total = sum(by_status.values())
        return {
            "total": total,
            "by_status": by_status,
            "by_source": {row["source"]: int(row["cnt"]) for row in source_rows},
            "by_category": {row["ai_category"]: int(row["cnt"]) for row in category_rows},
            "by_worker": [
                {
                    "worker": row["locked_by"],
                    "total": int(row["total"]),
                    "ready_to_submit": int(row["ready_to_submit"]),
                    "claimed": int(row["claimed"]),
                    "submitted": int(row["submitted"]),
                    "rejected": int(row["rejected"]),
                }
                for row in worker_rows
            ],
            "submitted_last_hour": int(submitted_last_hour or 0),
        }
