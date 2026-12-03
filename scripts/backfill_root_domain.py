"""Skrip backfill kolom root_domain untuk baris lama tabel urls secara keyset batch."""

from __future__ import annotations

import argparse
import asyncio
import logging

from src.config import settings
from src.db import Database
from src.normalizer import extract_domain, root_domain

logger = logging.getLogger(__name__)


async def backfill_root_domains(batch_size: int = 500, dry_run: bool = False) -> int:
    """Isi kolom root_domain yang masih NULL menggunakan extractor offline."""
    db = Database(settings)
    await db.connect()
    total_updated = 0
    last_id = 0

    try:
        while True:
            async with db.pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT id, normalized_url
                    FROM urls
                    WHERE root_domain IS NULL
                      AND id > $1
                    ORDER BY id ASC
                    LIMIT $2
                    """,
                    last_id,
                    batch_size,
                )
            if not rows:
                break

            last_id = int(rows[-1]["id"])
            ids: list[int] = []
            roots: list[str] = []
            for row in rows:
                norm_url = str(row["normalized_url"] or "")
                rd = root_domain(norm_url) or extract_domain(norm_url)
                if rd:
                    ids.append(int(row["id"]))
                    roots.append(rd)

            if ids and not dry_run:
                async with db.pool.acquire() as conn:
                    await conn.execute(
                        """
                        UPDATE urls AS u
                        SET root_domain = v.root_domain
                        FROM UNNEST($1::int[], $2::text[]) AS v(id, root_domain)
                        WHERE u.id = v.id
                        """,
                        ids,
                        roots,
                    )

            total_updated += len(ids)
            logger.info(
                "[BACKFILL%s] last_id=%d batch=%d total=%d",
                " DRY-RUN" if dry_run else "",
                last_id,
                len(ids),
                total_updated,
            )
    finally:
        await db.close()

    return total_updated


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backfill kolom root_domain pada tabel urls.")
    parser.add_argument("--batch-size", type=int, default=500, help="Jumlah baris per batch.")
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa mengubah database.")
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = _parse_args()
    total = asyncio.run(
        backfill_root_domains(batch_size=max(1, args.batch_size), dry_run=args.dry_run)
    )
    logger.info("Backfill selesai (dry_run=%s): total=%d", args.dry_run, total)


if __name__ == "__main__":
    main()
