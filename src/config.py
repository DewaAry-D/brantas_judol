"""Pembacaan konfigurasi environment (.env) untuk seluruh worker dan dashboard."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

VALID_DORK_CATEGORIES = frozenset({"judol", "pinjol", "phishing", "defacement", "all"})
VALID_DORK_ENGINES = frozenset({"duckduckgo", "bing", "searxng", "serper"})


def _get_str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None:
        return default
    stripped = value.strip()
    return stripped if stripped else default


def _get_int(
    name: str,
    default: int,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        value = default
    else:
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Env var {name} harus berupa integer, dapat: {raw!r}") from exc

    if min_val is not None and value < min_val:
        raise ValueError(f"Env var {name} minimal {min_val}, dapat: {value}")
    if max_val is not None and value > max_val:
        raise ValueError(f"Env var {name} maksimal {max_val}, dapat: {value}")
    return value


def _get_float(name: str, default: float, min_val: float | None = None) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        value = default
    else:
        try:
            value = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Env var {name} harus berupa angka, dapat: {raw!r}") from exc

    if min_val is not None and value < min_val:
        raise ValueError(f"Env var {name} minimal {min_val}, dapat: {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """Konfigurasi tervalidasi dari .env untuk worker, normalizer, DB, dan dashboard."""

    database_url: str = field(repr=False)
    db_pool_min: int
    db_pool_max: int

    deepseek_api_key: str = field(repr=False)
    deepseek_base_url: str
    deepseek_model: str

    worker_id: str
    max_concurrency: int
    stale_lock_minutes: int

    dork_category: str
    dork_engine: str
    dork_delay_seconds: float
    dork_api_key: str = field(default="", repr=False)
    searxng_url: str = ""

    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8000

    def require_database_url(self) -> str:
        """Pastikan DATABASE_URL terisi sebelum membuka koneksi pool."""
        if not self.database_url.strip():
            raise ValueError("DATABASE_URL belum diisi di .env")
        return self.database_url

    def require_deepseek_api_key(self) -> str:
        """Pastikan DEEPSEEK_API_KEY terisi sebelum memanggil API DeepSeek."""
        if not self.deepseek_api_key.strip():
            raise ValueError("DEEPSEEK_API_KEY belum diisi di .env")
        return self.deepseek_api_key


def load_settings(env_file: str | None = None, override: bool = False) -> Settings:
    """Muat konfigurasi dari file .env dan environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=override)
    else:
        load_dotenv(override=override)

    db_pool_min = _get_int("DB_POOL_MIN", 1, min_val=1)
    db_pool_max = _get_int("DB_POOL_MAX", 4, min_val=1)
    if db_pool_max < db_pool_min:
        raise ValueError(
            f"DB_POOL_MAX ({db_pool_max}) tidak boleh lebih kecil dari DB_POOL_MIN ({db_pool_min})"
        )

    dork_category = _get_str("DORK_CATEGORY", "judol").lower()
    if dork_category not in VALID_DORK_CATEGORIES:
        raise ValueError(
            f"DORK_CATEGORY tidak valid: {dork_category!r}. "
            f"Pilihan: {sorted(VALID_DORK_CATEGORIES)}"
        )

    dork_engine = _get_str("DORK_ENGINE", "duckduckgo").lower()
    if dork_engine not in VALID_DORK_ENGINES:
        raise ValueError(
            f"DORK_ENGINE tidak valid: {dork_engine!r}. "
            f"Pilihan: {sorted(VALID_DORK_ENGINES)}"
        )

    return Settings(
        database_url=_get_str("DATABASE_URL", ""),
        db_pool_min=db_pool_min,
        db_pool_max=db_pool_max,
        deepseek_api_key=_get_str("DEEPSEEK_API_KEY", ""),
        deepseek_base_url=_get_str("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
        deepseek_model=_get_str("DEEPSEEK_MODEL", "deepseek-chat"),
        worker_id=_get_str("WORKER_ID", "laptop-1"),
        max_concurrency=_get_int("MAX_CONCURRENCY", 3, min_val=1),
        stale_lock_minutes=_get_int("STALE_LOCK_MINUTES", 5, min_val=1),
        dork_category=dork_category,
        dork_engine=dork_engine,
        dork_delay_seconds=_get_float("DORK_DELAY_SECONDS", 5.0, min_val=0.5),
        dork_api_key=_get_str("DORK_API_KEY", ""),
        searxng_url=_get_str("SEARXNG_URL", ""),
        dashboard_host=_get_str("DASHBOARD_HOST", "0.0.0.0"),
        dashboard_port=_get_int("DASHBOARD_PORT", 8000, min_val=1, max_val=65535),
    )


settings: Settings = load_settings()
