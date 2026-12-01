"""Stage 1: Pencarian kata kunci berkala per DORK_CATEGORY menggunakan DORK_ENGINE."""

from __future__ import annotations

import asyncio
import base64
import logging
import random
from collections.abc import Iterable
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup
from duckduckgo_search import DDGS

from src.config import Settings, settings as default_settings
from src.db import Database
from src.normalizer import extract_domain, normalize_url

logger = logging.getLogger(__name__)

CYCLE_COOLDOWN_SECONDS = 60.0
HTTP_TIMEOUT_SECONDS = 15.0

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
}

DORK_QUERIES: dict[str, list[str]] = {
    "judol": [
        '"slot gacor" "deposit pulsa" "link alternatif"',
        '"situs slot resmi" "maxwin" "rtp live"',
        '"togel online terpercaya" "daftar" "link alternatif"',
        '"slot88" "pragmatic play" "deposit dana"',
        'site:heylink.me "slot gacor" OR "link alternatif"',
        'site:linktr.ee "slot gacor" OR "togel" OR "maxwin"',
        'site:s.id "slot" OR "togel" "daftar"',
        '"mahjong ways" "scatter hitam" "daftar slot"',
        '"bandar togel" "hadiah 4d terbesar" "login"',
        '"sbobet" "link alternatif resmi" "daftar"',
    ],
    "pinjol": [
        '"pinjaman online langsung cair" "tanpa ktp" "tanpa bi checking"',
        '"pinjol cepat cair" "bunga rendah" "tanpa agunan" wa',
        '"pinjaman dana tunai" "5 menit cair" "tanpa verifikasi"',
        '"jasa cairkan limit" "gestun" "pinjol legal ilegal"',
        'site:heylink.me "pinjaman online" OR "dana cepat"',
        'site:linktr.ee "pinjam uang" OR "pinjol cair"',
        '"pinjaman pribadi" "langsung cair ke rekening" "wa.me"',
        '"kredit cepat tanpa jaminan" "daftar sekarang"',
        '"pinjaman kilat" "syarat mudah" "cair hari ini"',
        '"solusi dana mendesak" "tanpa survey" "cair cepat"',
    ],
    "phishing": [
        '"dana kaget" "klaim saldo gratis" "login"',
        '"cek penerima bansos" "klaim sekarang" -site:go.id',
        '"undian berhadiah" "bri" OR "bca" OR "mandiri" "klik link" -site:co.id',
        '"gebyar hadiah" "bank bri" "daftar kupon" -site:bri.co.id',
        '"subsidi listrik gratis" "klaim" -site:pln.co.id -site:go.id',
        '"verifikasi akun" "blokir rekening" "klik disini"',
        'site:xyz "dana kaget" OR "klaim hadiah"',
        'site:top "bansos" OR "hadiah" "daftar"',
        '"bantuan sosial" "isi formulir" "nomor telegram" -site:go.id',
        '"loker bumn" "biaya administrasi" "transfer" -site:bumn.go.id',
    ],
    "defacement": [
        'site:.go.id "slot gacor" OR "maxwin" OR "rtp slot"',
        'site:.ac.id "slot gacor" OR "togel online" OR "sbobet"',
        'site:.sch.id "slot88" OR "judi slot" OR "gacor hari ini"',
        'site:.desa.id "slot gacor" OR "togel" OR "maxwin"',
        'site:.or.id "slot gacor" OR "link alternatif slot"',
        'site:.go.id "situs judi" OR "deposit pulsa tanpa potongan"',
        'site:.ac.id "mahjong ways" OR "olympus slot"',
        'site:.sch.id "bandar togel" OR "daftar slot"',
        'site:.go.id "pinjaman online" "langsung cair"',
        'site:.ac.id "depo 10k" OR "bonus new member"',
    ],
}

SKIP_DORK_DOMAINS = frozenset(
    {
        "google.com",
        "google.co.id",
        "bing.com",
        "duckduckgo.com",
        "youtube.com",
        "youtu.be",
        "facebook.com",
        "instagram.com",
        "tiktok.com",
        "twitter.com",
        "x.com",
        "wikipedia.org",
        "id.wikipedia.org",
        "detik.com",
        "kompas.com",
        "cnnindonesia.com",
        "tribunnews.com",
        "liputan6.com",
        "tempo.co",
        "antaranews.com",
        "cnbcindonesia.com",
        "kumparan.com",
        "suara.com",
        "okezone.com",
        "merdeka.com",
        "sindonews.com",
        "viva.co.id",
        "idntimes.com",
        "kominfo.go.id",
        "komdigi.go.id",
        "ojk.go.id",
        "bi.go.id",
        "github.com",
        "linkedin.com",
        "reddit.com",
        "play.google.com",
        "apps.apple.com",
    }
)


def _is_skipped_domain(host: str) -> bool:
    return any(host == base or host.endswith(f".{base}") for base in SKIP_DORK_DOMAINS)


def filter_dork_urls(urls: Iterable[str], category: str) -> list[str]:
    """Validasi, saring portal berita/regulator/medsos, dan deduplikasi hasil pencarian."""
    _ = category  # Disiapkan bila di masa depan filter berbeda per kategori.
    seen: set[str] = set()
    kept: list[str] = []
    for raw in urls:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        normalized = normalize_url(cleaned)
        if normalized is None:
            continue
        host = extract_domain(normalized)
        if _is_skipped_domain(host):
            continue
        if normalized not in seen:
            seen.add(normalized)
            kept.append(cleaned)
    return kept


def decode_bing_redirect_url(href: str) -> str:
    """Ekstrak URL asli dari tautan pelacak Bing /ck/a?...&u=a1... bila tersedia."""
    if not isinstance(href, str) or not href.strip():
        return ""
    parsed = urlsplit(href.strip())
    if "bing.com" not in parsed.netloc.lower() or not parsed.path.startswith("/ck/a"):
        return href.strip()

    params = parse_qs(parsed.query)
    encoded_list = params.get("u")
    if not encoded_list:
        return href.strip()

    token = encoded_list[0]
    if token.startswith("a1"):
        token = token[2:]
    padding = "=" * (-len(token) % 4)
    try:
        decoded = base64.urlsafe_b64decode(token + padding).decode("utf-8", errors="strict")
        if decoded.startswith(("http://", "https://")):
            return decoded
    except Exception:
        pass
    return href.strip()


def parse_bing_html(html: str) -> list[str]:
    """Ambil daftar URL hasil pencarian organik dari halaman HTML Bing."""
    soup = BeautifulSoup(html, "lxml")
    results: list[str] = []
    for anchor in soup.select("li.b_algo h2 a[href]"):
        href = str(anchor.get("href", "")).strip()
        if not href:
            continue
        resolved = decode_bing_redirect_url(href)
        if resolved.startswith(("http://", "https://")):
            results.append(resolved)
    return results


async def search_duckduckgo(query: str, max_results: int = 20) -> list[str]:
    """Cari URL via DuckDuckGo gratis (duckduckgo-search) tanpa API key."""

    def _run_ddg() -> list[str]:
        with DDGS() as ddgs:
            items = ddgs.text(query, region="id-id", max_results=max_results)
            urls: list[str] = []
            for item in items or []:
                href = item.get("href") or item.get("url")
                if isinstance(href, str) and href.strip():
                    urls.append(href.strip())
            return urls

    return await asyncio.to_thread(_run_ddg)


async def search_bing(
    client: httpx.AsyncClient,
    query: str,
    max_results: int = 20,
) -> list[str]:
    """Cari URL via Bing Search HTML gratis."""
    resp = await client.get(
        "https://www.bing.com/search",
        params={"q": query, "count": str(max_results)},
    )
    resp.raise_for_status()
    return parse_bing_html(resp.text)[:max_results]


async def search_searxng(
    client: httpx.AsyncClient,
    searxng_url: str,
    query: str,
    max_results: int = 20,
) -> list[str]:
    """Cari URL via instance SearXNG self-hosted (SEARXNG_URL)."""
    base = searxng_url.strip().rstrip("/")
    if not base:
        raise ValueError("SEARXNG_URL belum diisi untuk DORK_ENGINE=searxng")

    resp = await client.get(
        f"{base}/search",
        params={"q": query, "format": "json", "language": "id"},
    )
    resp.raise_for_status()
    data = resp.json()
    urls: list[str] = []
    for item in data.get("results", [])[:max_results]:
        href = item.get("url")
        if isinstance(href, str) and href.strip():
            urls.append(href.strip())
    return urls


async def search_serper(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    max_results: int = 20,
) -> list[str]:
    """Cari URL via Google Serper API (DORK_API_KEY)."""
    key = api_key.strip()
    if not key:
        raise ValueError("DORK_API_KEY belum diisi untuk DORK_ENGINE=serper")

    resp = await client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": key, "Content-Type": "application/json"},
        json={"q": query, "gl": "id", "hl": "id", "num": max_results},
    )
    resp.raise_for_status()
    data = resp.json()
    urls: list[str] = []
    for item in data.get("organic", [])[:max_results]:
        href = item.get("link")
        if isinstance(href, str) and href.strip():
            urls.append(href.strip())
    return urls


async def search_query(
    engine: str,
    query: str,
    client: httpx.AsyncClient,
    settings: Settings,
    max_results: int = 20,
) -> list[str]:
    """Dispatch pencarian ke adapter engine aktif sesuai konfigurasi DORK_ENGINE."""
    selected = engine.lower().strip()
    if selected == "duckduckgo":
        return await search_duckduckgo(query, max_results=max_results)
    if selected == "bing":
        return await search_bing(client, query, max_results=max_results)
    if selected == "searxng":
        return await search_searxng(client, settings.searxng_url, query, max_results=max_results)
    if selected == "serper":
        return await search_serper(client, settings.dork_api_key, query, max_results=max_results)
    raise ValueError(f"DORK_ENGINE tidak dikenal: {engine!r}")


class DorkerWorker:
    """Worker Stage 1: pencarian berkala sesuai DORK_CATEGORY dan DORK_ENGINE."""

    def __init__(
        self,
        settings: Settings | None = None,
        db: Database | None = None,
    ) -> None:
        self._settings = settings or default_settings
        self._db = db or Database(self._settings)
        self._stop_event = asyncio.Event()

    async def run(self) -> None:
        """Jalankan siklus pencarian dorker 24 jam hingga dihentikan."""
        await self._db.connect()
        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS),
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
        )

        category = self._settings.dork_category
        engine = self._settings.dork_engine
        queries = list(DORK_QUERIES.get(category, DORK_QUERIES["judol"]))

        logger.info(
            "DorkerWorker aktif (worker_id=%s, category=%s, engine=%s, delay=%.1fs)",
            self._settings.worker_id,
            category,
            engine,
            self._settings.dork_delay_seconds,
        )

        try:
            while not self._stop_event.is_set():
                random.shuffle(queries)
                for query in queries:
                    if self._stop_event.is_set():
                        break
                    try:
                        raw_urls = await search_query(
                            engine=engine,
                            query=query,
                            client=http_client,
                            settings=self._settings,
                        )
                        filtered = filter_dork_urls(raw_urls, category=category)
                        inserted = await self._db.insert_urls(filtered, source="dork")
                        logger.info(
                            "[DORK:%s/%s] query=%r -> hasil=%d | lolos=%d | baru=%d",
                            category,
                            engine,
                            query[:48],
                            len(raw_urls),
                            len(filtered),
                            inserted,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "[DORK ERROR] query=%r (%s): %s",
                            query[:48],
                            type(exc).__name__,
                            exc,
                        )

                    delay = self._settings.dork_delay_seconds + random.uniform(0.5, 1.5)
                    await asyncio.sleep(delay)

                if not self._stop_event.is_set():
                    logger.info(
                        "[DORK] Siklus kategori %s selesai. Istirahat %.0fs...",
                        category,
                        CYCLE_COOLDOWN_SECONDS,
                    )
                    await asyncio.sleep(CYCLE_COOLDOWN_SECONDS)
        finally:
            self._stop_event.set()
            await http_client.aclose()
            await self._db.close()
            logger.info("DorkerWorker berhenti dengan rapi.")


def main() -> None:
    """Entrypoint CLI: python -m src.workers.dorker."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    worker = DorkerWorker()
    try:
        asyncio.run(worker.run())
    except KeyboardInterrupt:
        logger.info("Dihentikan oleh pengguna (KeyboardInterrupt).")


if __name__ == "__main__":
    main()
