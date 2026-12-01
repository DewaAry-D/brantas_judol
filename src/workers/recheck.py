"""Skrip pra-submit (Re-Check Live): verifikasi ulang HTTP status & Internet Positif pada stok READY_TO_SUBMIT tanpa panggil AI."""

from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from src.config import Settings, settings as default_settings
from src.db import STATUS_DEAD, STATUS_READY_TO_SUBMIT, STATUS_REJECTED_PREFILTER, Database
from src.workers.judge import DEFAULT_HEADERS, HTTP_TIMEOUT_SECONDS, fetch_and_prefilter

logger = logging.getLogger(__name__)


@dataclass
class RecheckSummary:
    """Ringkasan hasil pengecekan ulang stok READY_TO_SUBMIT sebelum submit."""

    checked: int = 0
    alive: int = 0
    dead: int = 0
    rejected_prefilter: int = 0
    dry_run: bool = False


class RecheckRunner:
    """Pengecek ulang live HTTP + Pre-Filter tanpa memanggil API DeepSeek."""

    def __init__(
        self,
        settings: Settings | None = None,
        db: Database | None = None,
        concurrency: int = 10,
        batch_size: int = 100,
        dry_run: bool = False,
    ) -> None:
        self._settings = settings or default_settings
        self._db = db or Database(self._settings)
        self._concurrency = max(1, concurrency)
        self._batch_size = max(1, batch_size)
        self._dry_run = dry_run

    async def check_one(
        self,
        item: dict[str, Any],
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
    ) -> str:
        """Periksa satu URL READY_TO_SUBMIT; update status bila mati atau diblokir ISP."""
        url_id = int(item["id"])
        raw_url = str(item["raw_url"])
        normalized_url = str(item["normalized_url"])

        async with semaphore:
            result = await fetch_and_prefilter(client, raw_url)

        if result.passed:
            return STATUS_READY_TO_SUBMIT

        target_status = result.status or STATUS_REJECTED_PREFILTER
        if not self._dry_run:
            await self._db.update_verdict(
                url_id=url_id,
                status=target_status,
                http_status=result.http_status,
                ai_reason=f"Recheck: {result.reason}"[:200],
                worker_id=None,
            )

        logger.info(
            "[RECHECK:%s] %s -> %s (%s)",
            "DRY" if self._dry_run else "DROP",
            normalized_url,
            target_status,
            result.reason,
        )
        return target_status

    async def run(self) -> RecheckSummary:
        """Iterasi seluruh antrean READY_TO_SUBMIT dan bersihkan link yang baru mati/diblokir."""
        summary = RecheckSummary(dry_run=self._dry_run)
        owns_connection = getattr(self._db, "_pool", None) is None
        if owns_connection:
            await self._db.connect()

        semaphore = asyncio.Semaphore(self._concurrency)
        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS),
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            max_redirects=5,
        )

        after_id = 0
        try:
            while True:
                batch = await self._db.fetch_ready_for_recheck(
                    limit=self._batch_size,
                    after_id=after_id,
                )
                if not batch:
                    break

                after_id = max(int(item["id"]) for item in batch)
                statuses = await asyncio.gather(
                    *(self.check_one(item, http_client, semaphore) for item in batch),
                    return_exceptions=True,
                )

                for status in statuses:
                    summary.checked += 1
                    if isinstance(status, Exception):
                        logger.warning("[RECHECK ERROR] %s", status)
                        summary.alive += 1
                    elif status == STATUS_READY_TO_SUBMIT:
                        summary.alive += 1
                    elif status == STATUS_DEAD:
                        summary.dead += 1
                    else:
                        summary.rejected_prefilter += 1

                logger.info(
                    "[RECHECK PROGRESS] checked=%d alive=%d dead=%d prefilter=%d",
                    summary.checked,
                    summary.alive,
                    summary.dead,
                    summary.rejected_prefilter,
                )
        finally:
            await http_client.aclose()
            if owns_connection:
                await self._db.close()

        return summary


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Re-check live HTTP & Internet Positif pada stok READY_TO_SUBMIT (tanpa DeepSeek)."
    )
    parser.add_argument("--concurrency", type=int, default=10, help="Jumlah request HTTP paralel.")
    parser.add_argument("--batch-size", type=int, default=100, help="Ukuran batch keyset query.")
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa mengubah status DB.")
    return parser.parse_args()


def main() -> None:
    """Entrypoint CLI: python -m src.workers.recheck."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = _parse_args()
    runner = RecheckRunner(
        concurrency=args.concurrency,
        batch_size=args.batch_size,
        dry_run=args.dry_run,
    )
    summary = asyncio.run(runner.run())
    logger.info(
        "Re-check selesai (dry_run=%s): checked=%d alive=%d dead=%d rejected_prefilter=%d",
        summary.dry_run,
        summary.checked,
        summary.alive,
        summary.dead,
        summary.rejected_prefilter,
    )


if __name__ == "__main__":
    main()
