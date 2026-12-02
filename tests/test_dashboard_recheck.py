"""Unit test untuk Mini Dashboard FastAPI dan skrip Re-Check Live."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.config import Settings
from src.dashboard.app import build_writeup_markdown, create_app, format_submit_url
from src.db import (
    STATUS_CLAIMED,
    STATUS_DEAD,
    STATUS_READY_TO_SUBMIT,
    STATUS_REJECTED_PREFILTER,
    STATUS_SUBMITTED,
)
from src.workers import recheck as recheck_module
from src.workers.judge import PrefilterResult
from src.workers.recheck import RecheckRunner


class FakeDatabase:
    """Mock async Database in-memory untuk menguji endpoint dashboard dan RecheckRunner."""

    def __init__(self) -> None:
        self._pool = object()
        self.rows: list[dict[str, Any]] = [
            {
                "id": 1,
                "normalized_url": "slot88.xyz",
                "raw_url": "https://www.Slot88.xyz/?ref=1",
                "source": "certstream",
                "status": STATUS_READY_TO_SUBMIT,
                "http_status": 200,
                "ai_category": "judol",
                "ai_confidence": 0.96,
                "ai_reason": "Slot online aktif",
                "locked_by": "laptop-1",
                "locked_at": None,
                "submitted_at": None,
            },
            {
                "id": 2,
                "normalized_url": "pinjolcepat.top/daftar",
                "raw_url": "http://pinjolcepat.top/daftar",
                "source": "dork",
                "status": STATUS_READY_TO_SUBMIT,
                "http_status": 200,
                "ai_category": "pinjol",
                "ai_confidence": 0.91,
                "ai_reason": "Pinjol ilegal",
                "locked_by": "laptop-2",
                "locked_at": None,
                "submitted_at": None,
            },
            {
                "id": 3,
                "normalized_url": "blokir.sbs",
                "raw_url": "https://blokir.sbs/",
                "source": "snowball",
                "status": STATUS_READY_TO_SUBMIT,
                "http_status": 200,
                "ai_category": "judol",
                "ai_confidence": 0.89,
                "ai_reason": "Slot",
                "locked_by": "laptop-3",
                "locked_at": None,
                "submitted_at": None,
            },
        ]

    async def health_check(self) -> bool:
        return True

    async def claim_batch_for_submit(
        self,
        claimer: str,
        limit: int = 20,
        sort_order: str = "oldest",
    ) -> list[dict[str, Any]]:
        if sort_order not in {"oldest", "newest"}:
            raise ValueError(f"sort_order tidak valid: {sort_order}")
        candidates = sorted(
            (row for row in self.rows if row["status"] == STATUS_READY_TO_SUBMIT),
            key=lambda r: int(r["id"]),
            reverse=(sort_order == "newest"),
        )
        claimed: list[dict[str, Any]] = []
        now = datetime.now(timezone.utc)
        for row in candidates[:limit]:
            row["status"] = STATUS_CLAIMED
            row["locked_by"] = claimer
            row["locked_at"] = now
            claimed.append(dict(row))
        return claimed

    async def get_claimed_by_user(self, claimer: str) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.rows
            if row["status"] == STATUS_CLAIMED and row["locked_by"] == claimer
        ]

    async def mark_submitted(self, url_ids: Sequence[int], claimer: str | None = None) -> int:
        id_set = set(url_ids)
        count = 0
        for row in self.rows:
            if row["id"] in id_set and row["status"] == STATUS_CLAIMED:
                row["status"] = STATUS_SUBMITTED
                row["submitted_at"] = datetime.now(timezone.utc)
                row["locked_at"] = None
                if claimer is not None:
                    row["locked_by"] = claimer
                count += 1
        return count

    async def release_claimed(self, url_ids: Sequence[int], claimer: str | None = None) -> int:
        id_set = set(url_ids)
        count = 0
        for row in self.rows:
            if row["id"] in id_set and row["status"] == STATUS_CLAIMED:
                if claimer is not None and row["locked_by"] != claimer:
                    continue
                row["status"] = STATUS_READY_TO_SUBMIT
                row["locked_by"] = None
                row["locked_at"] = None
                count += 1
        return count

    async def fetch_ready_for_recheck(self, limit: int = 100, after_id: int = 0) -> list[dict[str, Any]]:
        candidates = [
            dict(row)
            for row in self.rows
            if row["status"] == STATUS_READY_TO_SUBMIT and row["id"] > after_id
        ]
        candidates.sort(key=lambda r: r["id"])
        return candidates[:limit]

    async def update_verdict(
        self,
        url_id: int,
        status: str,
        http_status: int | None = None,
        ai_category: str | None = None,
        ai_confidence: float | None = None,
        ai_reason: str | None = None,
        worker_id: str | None = None,
    ) -> None:
        for row in self.rows:
            if row["id"] == url_id:
                row["status"] = status
                row["http_status"] = http_status
                if ai_category is not None:
                    row["ai_category"] = ai_category
                if ai_confidence is not None:
                    row["ai_confidence"] = ai_confidence
                if ai_reason is not None:
                    row["ai_reason"] = ai_reason
                if worker_id is not None:
                    row["locked_by"] = worker_id

    async def get_dashboard_stats(self) -> dict[str, Any]:
        by_status: dict[str, int] = {}
        by_source: dict[str, int] = {}
        by_category: dict[str, int] = {}
        for row in self.rows:
            by_status[row["status"]] = by_status.get(row["status"], 0) + 1
            by_source[row["source"]] = by_source.get(row["source"], 0) + 1
            if row["ai_category"]:
                by_category[row["ai_category"]] = by_category.get(row["ai_category"], 0) + 1
        return {
            "total": len(self.rows),
            "by_status": by_status,
            "by_source": by_source,
            "by_category": by_category,
            "by_worker": [
                {
                    "worker": "laptop-1",
                    "total": len(self.rows),
                    "ready_to_submit": by_status.get(STATUS_READY_TO_SUBMIT, 0),
                    "claimed": by_status.get(STATUS_CLAIMED, 0),
                    "submitted": by_status.get(STATUS_SUBMITTED, 0),
                    "rejected": 0,
                }
            ],
            "submitted_last_hour": by_status.get(STATUS_SUBMITTED, 0),
        }


def _test_settings() -> Settings:
    return Settings(
        database_url="postgresql://user:pass@localhost/db",
        db_pool_min=1,
        db_pool_max=4,
        deepseek_api_key="sk-test",
        deepseek_base_url="https://api.deepseek.com/v1",
        deepseek_model="deepseek-chat",
        worker_id="laptop-4",
        max_concurrency=3,
        stale_lock_minutes=5,
        dork_category="defacement",
        dork_engine="duckduckgo",
        dork_delay_seconds=5.0,
    )


class TestDashboardFormatting:
    """Uji format URL submit dan builder laporan write-up Markdown."""

    def test_format_submit_url_preserves_scheme_and_clean_path(self) -> None:
        assert (
            format_submit_url("https://www.Slot88.xyz/?ref=1", "slot88.xyz")
            == "https://slot88.xyz"
        )
        assert (
            format_submit_url("http://pinjolcepat.top/Daftar?a=1", "pinjolcepat.top/Daftar")
            == "http://pinjolcepat.top/Daftar"
        )

    def test_build_writeup_markdown_contains_metrics(self) -> None:
        md = build_writeup_markdown(
            {
                "total": 100,
                "by_status": {"READY_TO_SUBMIT": 50, "SUBMITTED": 20, "DEAD": 15, "REJECTED_AI": 15},
                "by_source": {"certstream": 40, "dork": 60},
                "by_category": {"judol": 65, "pinjol": 5},
                "by_worker": [
                    {
                        "worker": "laptop-1",
                        "total": 100,
                        "ready_to_submit": 50,
                        "claimed": 0,
                        "submitted": 20,
                        "rejected": 30,
                    }
                ],
                "submitted_last_hour": 20,
            }
        )
        assert "Total URL Unik" in md
        assert "`certstream`" in md
        assert "`judol`" in md
        assert "`laptop-1`" in md


class TestDashboardEndpoints:
    """Uji alur klaim 20 link, submit, release, stats, dan export write-up."""

    def test_dashboard_html_and_health(self) -> None:
        db = FakeDatabase()
        app = create_app(db=db, settings=_test_settings())  # type: ignore[arg-type]
        with TestClient(app) as client:
            home = client.get("/")
            assert home.status_code == 200
            assert "Ambil &amp; Copy 20 Link" in home.text
            assert "claim-order" in home.text
            assert "Tandai Selesai (SUBMITTED)" in home.text
            assert "Kembalikan ke Antrean" in home.text

            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

    def test_claim_submit_and_release_flow(self) -> None:
        db = FakeDatabase()
        app = create_app(db=db, settings=_test_settings())  # type: ignore[arg-type]
        with TestClient(app) as client:
            # Batas klaim maksimal 20
            invalid_limit = client.post("/api/claim", json={"claimer": "petugas-1", "limit": 21})
            assert invalid_limit.status_code == 422

            # Klaim 2 link
            claim_resp = client.post("/api/claim", json={"claimer": "petugas-1", "limit": 2})
            assert claim_resp.status_code == 200
            payload = claim_resp.json()
            assert payload["count"] == 2
            assert payload["copy_text"] == "https://slot88.xyz\nhttp://pinjolcepat.top/daftar"

            # Cek daftar CLAIMED aktif
            claimed_resp = client.get("/api/claimed", params={"claimer": "petugas-1"})
            assert claimed_resp.status_code == 200
            assert claimed_resp.json()["count"] == 2

            # Tandai 1 SUBMITTED, kembalikan 1 ke antrean
            submit_resp = client.post("/api/submit", json={"url_ids": [1], "claimer": "petugas-1"})
            assert submit_resp.status_code == 200
            assert submit_resp.json()["submitted_count"] == 1

            release_resp = client.post("/api/release", json={"url_ids": [2], "claimer": "petugas-1"})
            assert release_resp.status_code == 200
            assert release_resp.json()["released_count"] == 1

            stats_resp = client.get("/api/stats")
            assert stats_resp.status_code == 200
            by_status = stats_resp.json()["by_status"]
            assert by_status[STATUS_SUBMITTED] == 1
            assert by_status[STATUS_READY_TO_SUBMIT] == 2

    def test_claim_order_newest_vs_oldest_and_validation(self) -> None:
        db = FakeDatabase()
        app = create_app(db=db, settings=_test_settings())  # type: ignore[arg-type]
        with TestClient(app) as client:
            invalid_order = client.post(
                "/api/claim",
                json={"claimer": "petugas-1", "limit": 2, "order": "random"},
            )
            assert invalid_order.status_code == 422

            newest_resp = client.post(
                "/api/claim",
                json={"claimer": "petugas-1", "limit": 2, "order": "newest"},
            )
            assert newest_resp.status_code == 200
            newest_payload = newest_resp.json()
            assert newest_payload["order"] == "newest"
            assert [item["id"] for item in newest_payload["items"]] == [3, 2]
            assert newest_payload["copy_text"] == "https://blokir.sbs\nhttp://pinjolcepat.top/daftar"

            oldest_resp = client.post(
                "/api/claim",
                json={"claimer": "petugas-2", "limit": 1, "order": "oldest"},
            )
            assert oldest_resp.status_code == 200
            oldest_payload = oldest_resp.json()
            assert oldest_payload["order"] == "oldest"
            assert [item["id"] for item in oldest_payload["items"]] == [1]
            assert oldest_payload["copy_text"] == "https://slot88.xyz"

    def test_writeup_export_json_and_markdown(self) -> None:
        db = FakeDatabase()
        app = create_app(db=db, settings=_test_settings())  # type: ignore[arg-type]
        with TestClient(app) as client:
            json_resp = client.get("/api/export/writeup", params={"format": "json"})
            assert json_resp.status_code == 200
            assert json_resp.json()["metrics"]["total"] == 3

            md_resp = client.get("/api/export/writeup", params={"format": "markdown"})
            assert md_resp.status_code == 200
            assert "text/markdown" in md_resp.headers["content-type"]
            assert "Ringkasan Metrik Pipeline" in md_resp.text


class TestRecheckRunner:
    """Uji skrip re-check live tanpa menyentuh DeepSeek API."""

    @pytest.mark.asyncio
    async def test_recheck_updates_dead_and_blocked_rows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = FakeDatabase()

        async def fake_fetch_and_prefilter(_client: Any, url: str) -> PrefilterResult:
            lowered = url.lower()
            if "slot88.xyz" in lowered:
                return PrefilterResult(passed=True, status=None, http_status=200, reason="OK")
            if "pinjolcepat.top" in lowered:
                return PrefilterResult(passed=False, status=STATUS_DEAD, http_status=404, reason="HTTP 404")
            return PrefilterResult(
                passed=False,
                status=STATUS_REJECTED_PREFILTER,
                http_status=200,
                reason="ISP block page: trustpositif",
            )

        monkeypatch.setattr(recheck_module, "fetch_and_prefilter", fake_fetch_and_prefilter)

        runner = RecheckRunner(settings=_test_settings(), db=db, concurrency=2, batch_size=2, dry_run=False)  # type: ignore[arg-type]
        summary = await runner.run()

        assert summary.checked == 3
        assert summary.alive == 1
        assert summary.dead == 1
        assert summary.rejected_prefilter == 1
        assert db.rows[0]["status"] == STATUS_READY_TO_SUBMIT
        assert db.rows[1]["status"] == STATUS_DEAD
        assert db.rows[2]["status"] == STATUS_REJECTED_PREFILTER

    @pytest.mark.asyncio
    async def test_recheck_dry_run_does_not_mutate_db(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = FakeDatabase()

        async def fake_fetch_and_prefilter(_client: Any, _url: str) -> PrefilterResult:
            return PrefilterResult(passed=False, status=STATUS_DEAD, http_status=500, reason="HTTP 500")

        monkeypatch.setattr(recheck_module, "fetch_and_prefilter", fake_fetch_and_prefilter)

        runner = RecheckRunner(settings=_test_settings(), db=db, concurrency=2, batch_size=10, dry_run=True)  # type: ignore[arg-type]
        summary = await runner.run()

        assert summary.checked == 3
        assert summary.dead == 3
        assert all(row["status"] == STATUS_READY_TO_SUBMIT for row in db.rows)
