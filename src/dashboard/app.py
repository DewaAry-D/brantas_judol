"""Stage 4: Mini Web Dashboard FastAPI (statistik real-time, Copy 20 Link + row locking, metrik write-up)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from src.config import Settings, settings as default_settings
from src.db import Database

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def format_submit_url(raw_url: str, normalized_url: str) -> str:
    """Bangun URL bersih berskema http/https dari normalized_url untuk form bulk submit IMPHNEN."""
    scheme = "https"
    if isinstance(raw_url, str) and raw_url.strip():
        parsed_scheme = urlsplit(raw_url.strip()).scheme.lower()
        if parsed_scheme in {"http", "https"}:
            scheme = parsed_scheme
    clean_norm = normalized_url.strip().lstrip("/")
    return f"{scheme}://{clean_norm}"


def build_writeup_markdown(stats: dict[str, Any]) -> str:
    """Susun ringkasan metrik database dalam format Markdown siap-pakai untuk write-up Top 3."""
    total = int(stats.get("total", 0))
    by_status: dict[str, int] = stats.get("by_status", {})
    by_source: dict[str, int] = stats.get("by_source", {})
    by_category: dict[str, int] = stats.get("by_category", {})
    by_worker: list[dict[str, Any]] = stats.get("by_worker", [])
    submitted_last_hour = int(stats.get("submitted_last_hour", 0))

    ready = int(by_status.get("READY_TO_SUBMIT", 0))
    claimed = int(by_status.get("CLAIMED", 0))
    submitted = int(by_status.get("SUBMITTED", 0))
    needs_review = int(by_status.get("NEEDS_REVIEW", 0))
    dead = int(by_status.get("DEAD", 0))
    rej_pre = int(by_status.get("REJECTED_PREFILTER", 0))
    rej_ai = int(by_status.get("REJECTED_AI", 0))

    verified_illegal = ready + claimed + submitted + needs_review
    rejected_total = dead + rej_pre + rej_ai
    pass_rate = (verified_illegal / total * 100.0) if total > 0 else 0.0
    prefilter_drop_rate = ((dead + rej_pre) / total * 100.0) if total > 0 else 0.0

    lines = [
        "# Ringkasan Metrik Pipeline — Hackathon Berantas Web Ilegal IMPHNEN",
        "",
        f"- **Waktu Ekspor (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Total URL Unik (Pasca Normalizer & Dedup Gate):** {total}",
        f"- **Lolos Verifikasi Ilegal (Ready + Claimed + Submitted + Needs Review):** {verified_illegal} ({pass_rate:.1f}%)",
        f"- **Gugur Pre-Filter (Dead + Parked + Internet Positif):** {dead + rej_pre} ({prefilter_drop_rate:.1f}%)",
        f"- **Ditolak AI Judge (`REJECTED_AI`):** {rej_ai}",
        f"- **Total Disubmit (`SUBMITTED`):** {submitted} (1 jam terakhir: {submitted_last_hour})",
        "",
        "## 1. Distribusi Status Antrean",
        "| Status | Jumlah |",
        "| :--- | ---: |",
    ]
    for status_name, count in sorted(by_status.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"| `{status_name}` | {count} |")

    lines.extend(["", "## 2. Penemuan per Sumber (`source`)", "| Sumber | Jumlah |", "| :--- | ---: |"])
    if by_source:
        for source_name, count in by_source.items():
            lines.append(f"| `{source_name}` | {count} |")
    else:
        lines.append("| *(belum ada data)* | 0 |")

    lines.extend(["", "## 3. Distribusi Kategori AI (`ai_category`)", "| Kategori | Jumlah |", "| :--- | ---: |"])
    if by_category:
        for cat_name, count in by_category.items():
            lines.append(f"| `{cat_name}` | {count} |")
    else:
        lines.append("| *(belum ada data)* | 0 |")

    lines.extend(
        [
            "",
            "## 4. Kontribusi per Worker / Petugas (`locked_by`)",
            "| Worker / Petugas | Total | Ready | Claimed | Submitted | Rejected |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    if by_worker:
        for row in by_worker:
            lines.append(
                f"| `{row['worker']}` | {row['total']} | {row['ready_to_submit']} | "
                f"{row['claimed']} | {row['submitted']} | {row['rejected']} |"
            )
    else:
        lines.append("| *(belum ada data)* | 0 | 0 | 0 | 0 | 0 |")

    lines.append("")
    return "\n".join(lines)


class ClaimRequest(BaseModel):
    """Payload permintaan klaim batch maksimal 20 URL READY_TO_SUBMIT."""

    claimer: str = Field(..., min_length=1, max_length=64)
    limit: int = Field(default=20, ge=1, le=20)
    order: Literal["oldest", "newest"] = "oldest"

    @field_validator("claimer")
    @classmethod
    def _strip_claimer(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Nama petugas / claimer wajib diisi")
        return cleaned


class BatchActionRequest(BaseModel):
    """Payload aksi tandai SUBMITTED atau kembalikan ke antrean READY_TO_SUBMIT."""

    url_ids: list[int] = Field(..., min_length=1, max_length=100)
    claimer: str | None = Field(default=None, max_length=64)

    @field_validator("claimer")
    @classmethod
    def _clean_optional_claimer(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None


def _enrich_claimed_items(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    items: list[dict[str, Any]] = []
    submit_urls: list[str] = []
    for row in rows:
        submit_url = format_submit_url(str(row.get("raw_url", "")), str(row.get("normalized_url", "")))
        enriched = dict(row)
        enriched["submit_url"] = submit_url
        if enriched.get("locked_at") is not None and hasattr(enriched["locked_at"], "isoformat"):
            enriched["locked_at"] = enriched["locked_at"].isoformat()
        items.append(enriched)
        submit_urls.append(submit_url)
    return items, "\n".join(submit_urls)


def create_app(
    db: Database | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Buat instance FastAPI Mini Dashboard dengan dependency DB opsional untuk pengujian."""
    app_settings = settings or default_settings
    owns_db = db is None
    database = db or Database(app_settings)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if owns_db:
            await database.connect()
        try:
            yield
        finally:
            if owns_db:
                await database.close()

    app = FastAPI(
        title="IMPHNEN Anti-Judol Queue Dashboard",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={"worker_id": app_settings.worker_id},
        )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        ok = await database.health_check()
        if not ok:
            raise HTTPException(status_code=503, detail="Database health check gagal")
        return {"status": "ok", "worker_id": app_settings.worker_id}

    @app.get("/api/stats")
    async def get_stats() -> dict[str, Any]:
        stats = await database.get_dashboard_stats()
        return {
            **stats,
            "worker_id": app_settings.worker_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    @app.get("/api/claimed")
    async def get_claimed(claimer: str = Query(..., min_length=1, max_length=64)) -> dict[str, Any]:
        cleaned_claimer = claimer.strip()
        if not cleaned_claimer:
            raise HTTPException(status_code=422, detail="Parameter claimer tidak boleh kosong")
        rows = await database.get_claimed_by_user(cleaned_claimer)
        items, copy_text = _enrich_claimed_items(rows)
        return {
            "claimer": cleaned_claimer,
            "count": len(items),
            "items": items,
            "copy_text": copy_text,
        }

    @app.post("/api/claim")
    async def claim_batch(payload: ClaimRequest) -> dict[str, Any]:
        rows = await database.claim_batch_for_submit(
            claimer=payload.claimer,
            limit=payload.limit,
            sort_order=payload.order,
        )
        items, copy_text = _enrich_claimed_items(rows)
        return {
            "claimer": payload.claimer,
            "order": payload.order,
            "count": len(items),
            "items": items,
            "copy_text": copy_text,
        }

    @app.post("/api/submit")
    async def submit_batch(payload: BatchActionRequest) -> dict[str, Any]:
        count = await database.mark_submitted(
            url_ids=payload.url_ids,
            claimer=payload.claimer,
        )
        return {"submitted_count": count}

    @app.post("/api/release")
    async def release_batch(payload: BatchActionRequest) -> dict[str, Any]:
        count = await database.release_claimed(
            url_ids=payload.url_ids,
            claimer=payload.claimer,
        )
        return {"released_count": count}

    @app.get("/api/export/writeup", response_model=None)
    async def export_writeup(
        format: str = Query(default="json", pattern="^(json|markdown)$"),
    ) -> Any:
        stats = await database.get_dashboard_stats()
        if format == "markdown":
            md_report = build_writeup_markdown(stats)
            return PlainTextResponse(
                content=md_report,
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="writeup-metrics.md"'},
            )
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "worker_id": app_settings.worker_id,
            "metrics": stats,
        }

    return app


app = create_app()


def main() -> None:
    """Entrypoint CLI: python -m src.dashboard.app."""
    uvicorn.run(
        "src.dashboard.app:app",
        host=default_settings.dashboard_host,
        port=default_settings.dashboard_port,
        reload=False,
    )


if __name__ == "__main__":
    main()
