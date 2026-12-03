"""Unit test untuk query parameter dan kontrak helper Database (mock asyncpg pool)."""

from __future__ import annotations

from typing import Any

import pytest

from src.config import Settings
from src.db import MAX_SNOWBALL_DEPTH, MAX_URLS_PER_ROOT_DOMAIN, STATUS_READY_TO_SUBMIT, Database


class _FakeAcquire:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, *_args: object) -> None:
        return None


class _FakeConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, tuple[Any, ...]]] = []
        self.fetchval_result: Any = 0
        self.fetch_result: list[dict[str, Any]] = []

    async def fetchval(self, query: str, *args: Any) -> Any:
        self.calls.append(("fetchval", query, args))
        return self.fetchval_result

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.calls.append(("fetch", query, args))
        return self.fetch_result

    async def execute(self, query: str, *args: Any) -> None:
        self.calls.append(("execute", query, args))


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def acquire(self) -> _FakeAcquire:
        return _FakeAcquire(self._conn)


def _make_db() -> tuple[Database, _FakeConn]:
    settings = Settings(
        database_url="postgresql://u:p@localhost/db",
        db_pool_min=1,
        db_pool_max=4,
        deepseek_api_key="sk-test",
        deepseek_base_url="https://api.deepseek.com/v1",
        deepseek_model="deepseek-flash",
        worker_id="laptop-1",
        max_concurrency=2,
        stale_lock_minutes=5,
        dork_category="judol",
        dork_engine="bing",
        dork_delay_seconds=5.0,
    )
    db = Database(settings)
    conn = _FakeConn()
    db._pool = _FakePool(conn)  # type: ignore[assignment]
    return db, conn


@pytest.mark.asyncio
async def test_insert_urls_passes_root_domain_depth_and_quota() -> None:
    db, conn = _make_db()
    conn.fetchval_result = 2

    inserted = await db.insert_urls(
        [
            "https://a.1222.buzz/p1",
            "https://b.1222.buzz/p2",
            "https://sub.example.co.id/daftar",
            "http://localhost/invalid",
        ],
        source="snowball",
        snowball_depth=1,
        max_per_root=3,
    )

    assert inserted == 2
    assert len(conn.calls) == 1
    method, query, args = conn.calls[0]
    assert method == "fetchval"
    assert "already + rn <= $6" in query
    assert "root_domain, snowball_depth" in query
    norm_list, raw_list, root_list, depth, source, max_per_root = args
    assert norm_list == ["a.1222.buzz/p1", "b.1222.buzz/p2", "sub.example.co.id/daftar"]
    assert raw_list == [
        "https://a.1222.buzz/p1",
        "https://b.1222.buzz/p2",
        "https://sub.example.co.id/daftar",
    ]
    assert root_list == ["1222.buzz", "1222.buzz", "example.co.id"]
    assert depth == 1
    assert source == "snowball"
    assert max_per_root == 3


@pytest.mark.asyncio
async def test_insert_urls_defaults_to_max_urls_per_root_domain() -> None:
    db, conn = _make_db()
    conn.fetchval_result = 1
    await db.insert_urls(["https://slot88.xyz/"], source="dork")
    _, _, args = conn.calls[0]
    assert args[3] == 0
    assert args[5] == MAX_URLS_PER_ROOT_DOMAIN


@pytest.mark.asyncio
async def test_fetch_snowball_batch_filters_operator_indonesia_and_max_depth() -> None:
    db, conn = _make_db()
    conn.fetch_result = [
        {
            "id": 11,
            "normalized_url": "slot88.xyz",
            "raw_url": "https://slot88.xyz/",
            "source": "dork",
            "snowball_depth": 0,
        }
    ]

    rows = await db.fetch_snowball_batch("laptop-2", batch_size=5)

    assert len(rows) == 1
    assert rows[0]["snowball_depth"] == 0
    method, query, args = conn.calls[0]
    assert method == "fetch"
    assert "page_type = 'operator'" in query
    assert "targets_indonesia IS TRUE" in query
    assert "COALESCE(snowball_depth, 0) < $3" in query
    assert args == ("laptop-2", 5, MAX_SNOWBALL_DEPTH)


@pytest.mark.asyncio
async def test_update_verdict_passes_page_type_and_targets_indonesia() -> None:
    db, conn = _make_db()
    await db.update_verdict(
        url_id=42,
        status=STATUS_READY_TO_SUBMIT,
        http_status=200,
        ai_category="judol",
        ai_confidence=0.95,
        ai_reason="Operator aktif",
        worker_id="laptop-1",
        page_type="operator",
        targets_indonesia=True,
    )

    method, query, args = conn.calls[0]
    assert method == "execute"
    assert "page_type = COALESCE($8, page_type)" in query
    assert "targets_indonesia = COALESCE($9, targets_indonesia)" in query
    assert args == (42, STATUS_READY_TO_SUBMIT, 200, "judol", 0.95, "Operator aktif", "laptop-1", "operator", True)
