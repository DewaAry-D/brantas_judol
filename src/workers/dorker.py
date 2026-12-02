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

CYCLE_COOLDOWN_SECONDS = 600.0
HTTP_TIMEOUT_SECONDS = 15.0
BING_PAGE_OFFSETS = (1, 11, 21)
BING_NEGATIVE_OPERATORS = "-site:zhihu.com -site:microsoft.com"
ALL_DORK_CATEGORIES = ("judol", "pinjol", "phishing", "defacement")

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
        '"depo 10k" "slot gacor" "bonus new member"',
        '"rtp slot tertinggi" "hari ini" "daftar"',
        '"slot gacor hari ini" "pg soft" "gates of olympus"',
        '"situs toto" "togel 4d" "minimal deposit"',
        '"live casino" "sabung ayam" "link alternatif"',
        '"slot pulsa tanpa potongan" "telkomsel" "xl"',
        '"judi bola" "mix parlay" "daftar sekarang"',
        '"server thailand" "slot gacor" "maxwin"',
        '"bo togel terpercaya" "result macau" "login"',
        '"scatter hitam" "mahjong ways 2" "akun demo"',
        'site:.xyz "slot gacor" "daftar" "login"',
        'site:.vip "slot" OR "togel" "link alternatif"',
        'site:.top "rtp slot" OR "slot gacor"',
        'site:.sbs "slot" OR "togel" "daftar"',
        '"slot777" "jackpot" "deposit qris"',
        '"bandar judi bola" "agen sbobet88" "daftar"',
    ],
    "pinjol": [
        '"pinjaman online" "langsung cair" -ojk -kompas -detik',
        '"pinjol ilegal" apk download -ojk -kompas -detik',
        'site:.xyz "pinjaman online" cair',
        'site:.top "pinjol" daftar',
        'site:.vip "pinjaman" "cair cepat"',
        'site:.sbs "pinjaman online" OR "dana cair"',
        'site:s.id "pinjaman" cair',
        'site:heylink.me "pinjaman online" OR "dana cepat"',
        'site:linktr.ee "pinjam uang" OR "pinjol cair"',
        '"pinjaman dana tunai" "5 menit cair" "wa"',
        '"pinjaman online" "tanpa bi checking" "daftar"',
        '"pinjol cepat cair" "tanpa agunan" whatsapp',
        '"pinjaman pribadi" "langsung cair" "wa.me"',
        '"kredit cepat tanpa jaminan" "cair hari ini"',
        '"pinjaman kilat" "syarat ktp" "cair"',
        '"solusi dana mendesak" "tanpa survey" cair',
        '"apk pinjol" "limit tinggi" download',
        '"jasa cairkan limit" "gestun" whatsapp',
        '"jasa joki pinjol" "galbay" wa',
        '"pinjaman koperasi online" "langsung cair"',
        '"pinjam uang cepat" "tanpa jaminan" wa',
        '"dana cepat cair" "bunga ringan" whatsapp',
        '"kredit tanpa agunan" "cair cepat" daftar',
        '"dana tunai cepat" "tanpa ribet" cair',
        '"pinjol langsung cair" "tanpa verifikasi"',
        '"pinjaman uang online" "tanpa slip gaji" cair',
    ],
    "phishing": [
        '"dana kaget" "klaim saldo gratis" "login"',
        '"cek penerima bansos" "klaim sekarang" -site:go.id',
        '"undian berhadiah" "bri" OR "bca" OR "mandiri" "klik link" -site:co.id',
        '"gebyar hadiah" "bank bri" "daftar kupon" -site:bri.co.id',
        '"subsidi listrik gratis" "klaim" -site:pln.co.id -site:go.id',
        '"verifikasi akun" "blokir rekening" "klik disini"',
        'site:.xyz "dana kaget" OR "klaim hadiah"',
        'site:.top "bansos" OR "hadiah" "daftar"',
        '"bantuan sosial" "isi formulir" "nomor telegram" -site:go.id',
        '"loker bumn" "biaya administrasi" "transfer" -site:bumn.go.id',
        '"festival gebyar" "brimo" "cetak kupon" -site:bri.co.id',
        '"undian poin" "livin mandiri" "klaim hadiah" -site:bankmandiri.co.id',
        '"tarif transfer baru" "bank bca" "konfirmasi" -site:bca.co.id',
        '"perubahan tarif" "bank bri" "formulir" -site:bri.co.id',
        '"klaim saldo dana gratis" "telegram" "masukkan nomor"',
        '"gebyar bni" "pendaftaran kupon undian" -site:bni.co.id',
        '"daftar bansos online" "nik ktp" "telegram" -site:go.id',
        '"bantuan umkm" "daftar online" "klik link" -site:go.id',
        '"aktivasi brimo" "pembaruan data" -site:bri.co.id',
        '"hadiah ulang tahun" "shoppe" OR "lazada" "klaim"',
        'site:.sbs "klaim" OR "hadiah" OR "kupon"',
        'site:.cfd "dana" OR "bri" OR "bca"',
        'site:.online "bansos" OR "kupon" "daftar"',
        '"pemenang undian" "kode otp" OR "pin atm"',
        '"pembatalan transaksi" "klik tautan" "verifikasi"',
        '"subsidi bbm" "daftar penerima" "telegram" -site:go.id',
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
        'site:.go.id "scatter hitam" OR "pg soft"',
        'site:.ac.id "link alternatif" "slot" "daftar"',
        'site:.sch.id "rtp live" OR "slot777"',
        'site:.desa.id "pragmatic play" OR "slot88"',
        'site:.or.id "togel 4d" OR "bandar togel"',
        'site:.go.id "slot thailand" OR "server thailand"',
        'site:.ac.id "slot gacor hari ini" "login"',
        'site:.sch.id "deposit dana" "slot"',
        'site:.go.id "toto 4d" OR "judi online"',
        'site:.ac.id "bo togel" OR "situs toto"',
        'site:.desa.id "slot88" OR "bonus new member"',
        'site:.or.id "mahjong ways" OR "maxwin"',
        'site:.go.id "dana kaget" "klaim"',
        'site:.ac.id "sabung ayam" OR "live casino"',
        'site:.sch.id "link alternatif resmi" "slot"',
        'site:.go.id "akun pro" "slot gacor"',
    ],
}

DOMAIN_BLACKLIST = frozenset(
    {
        # Portal Berita & Media
        "detik.com",
        "kompas.com",
        "liputan6.com",
        "tribunnews.com",
        "cnnindonesia.com",
        "cnbcnews.com",
        "cnbcindonesia.com",
        "tempo.co",
        "antara.news",
        "antaranews.com",
        "kumparan.com",
        "idntimes.com",
        "suara.com",
        "merdeka.com",
        "viva.co.id",
        "okezone.com",
        "sindonews.com",
        "jpnn.com",
        "republika.co.id",
        "tirto.id",
        # Forum, Q&A, & Media Sosial Umum
        "zhihu.com",
        "reddit.com",
        "quora.com",
        "stackexchange.com",
        "stackoverflow.com",
        "kaskus.co.id",
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "tiktok.com",
        "youtube.com",
        "youtu.be",
        "linkedin.com",
        "pinterest.com",
        "medium.com",
        # Situs Utilitas, Teknologi, Regulator & Marketplace Besar
        "microsoft.com",
        "support.microsoft.com",
        "google.com",
        "google.co.id",
        "apple.com",
        "apps.apple.com",
        "play.google.com",
        "github.com",
        "wikipedia.org",
        "wikimedia.org",
        "yahoo.com",
        "yahoo.co.jp",
        "bing.com",
        "duckduckgo.com",
        "scribd.com",
        "shopee.co.id",
        "tokopedia.com",
        "lazada.co.id",
        "blibli.com",
        "bukalapak.com",
        "calculator.com",
        "png2pdf.com",
        "games.co.id",
        "playvalorant.com",
        "medscape.com",
        "digitalspy.com",
        "orange.fr",
        "kominfo.go.id",
        "komdigi.go.id",
        "ojk.go.id",
        "bi.go.id",
        # Tambahan audit log laptop 1 & 2
        "baidu.com",
        "zybang.com",
        "proxysite.com",
        "fandom.com",
        "wiki.gg",
        "tenforums.com",
        "gtaforum.pl",
        "juraforum.de",
        "researchgate.net",
        "apkpure.net",
        "uptodown.com",
        "softonic.com",
        "bilibili.tv",
        "hukumonline.com",
        "ddtc.co.id",
        "whatsapp.com",
        "meta.com",
    }
)

# Alias kompatibilitas dengan modul/test sebelumnya
SKIP_DORK_DOMAINS = DOMAIN_BLACKLIST
SKIPPED_FILE_EXTENSIONS = (".pdf", ".doc", ".docx", ".zip")


def is_blacklisted_domain(host: str) -> bool:
    """Kembalikan True jika host atau induk domainnya termasuk DOMAIN_BLACKLIST."""
    lowered = host.lower().strip()
    return any(lowered == base or lowered.endswith(f".{base}") for base in DOMAIN_BLACKLIST)


def _is_skipped_domain(host: str) -> bool:
    return is_blacklisted_domain(host)


def filter_dork_urls(urls: Iterable[str], category: str) -> list[str]:
    """Validasi, saring domain blacklist, ekstensi dokumen/arsip, serta .go.id/.ac.id non-defacement."""
    cat_lower = category.lower().strip()
    seen: set[str] = set()
    kept: list[str] = []
    for raw in urls:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        normalized = normalize_url(cleaned)
        if normalized is None:
            continue
        path_only = urlsplit(cleaned).path.lower()
        if path_only.endswith(SKIPPED_FILE_EXTENSIONS):
            continue
        host = extract_domain(normalized)
        if is_blacklisted_domain(host):
            continue
        if cat_lower != "defacement" and (host.endswith(".go.id") or host.endswith(".ac.id")):
            continue
        if normalized not in seen:
            seen.add(normalized)
            kept.append(cleaned)
    return kept


def build_bing_query(query: str) -> str:
    """Tambahkan operator negatif -site:zhihu.com -site:microsoft.com pada query Bing."""
    q = query.strip()
    extras: list[str] = []
    lowered = q.lower()
    for term in BING_NEGATIVE_OPERATORS.split():
        if term not in lowered:
            extras.append(term)
    return f"{q} {' '.join(extras)}".strip() if extras else q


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
    first: int = 1,
) -> list[str]:
    """Cari URL via Bing Search HTML gratis dengan locale Indonesia & pagination parameter first=."""
    resp = await client.get(
        "https://www.bing.com/search",
        params={
            "q": build_bing_query(query),
            "count": str(max_results),
            "first": str(max(1, first)),
            "mkt": "id-ID",
            "cc": "ID",
            "setlang": "id",
        },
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
    first: int = 1,
) -> list[str]:
    """Dispatch pencarian ke adapter engine aktif sesuai konfigurasi DORK_ENGINE."""
    selected = engine.lower().strip()
    if selected == "duckduckgo":
        return await search_duckduckgo(query, max_results=max_results)
    if selected == "bing":
        return await search_bing(client, query, max_results=max_results, first=first)
    if selected == "searxng":
        return await search_searxng(client, settings.searxng_url, query, max_results=max_results)
    if selected == "serper":
        return await search_serper(client, settings.dork_api_key, query, max_results=max_results)
    raise ValueError(f"DORK_ENGINE tidak dikenal: {engine!r}")


def resolve_dork_categories(dork_category: str) -> tuple[str, ...]:
    """Tentukan daftar kategori dork aktif; 'all' memutar keempat kategori bergantian."""
    normalized = dork_category.lower().strip()
    if normalized == "all":
        return ALL_DORK_CATEGORIES
    if normalized in DORK_QUERIES:
        return (normalized,)
    return ("judol",)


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
        """Jalankan siklus pencarian dorker 24 jam dengan pagination Bing & jeda 10 menit."""
        await self._db.connect()
        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS),
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
        )

        categories = resolve_dork_categories(self._settings.dork_category)
        engine = self._settings.dork_engine
        total_queries = sum(len(DORK_QUERIES[cat]) for cat in categories)

        logger.info(
            "DorkerWorker aktif (worker_id=%s, categories=%s, engine=%s, queries=%d, delay=%.1fs)",
            self._settings.worker_id,
            ",".join(categories),
            engine,
            total_queries,
            self._settings.dork_delay_seconds,
        )

        cycle_idx = 0
        try:
            while not self._stop_event.is_set():
                first_offset = BING_PAGE_OFFSETS[cycle_idx % len(BING_PAGE_OFFSETS)]
                for active_category in categories:
                    if self._stop_event.is_set():
                        break
                    queries = list(DORK_QUERIES[active_category])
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
                                first=first_offset,
                            )
                            filtered = filter_dork_urls(raw_urls, category=active_category)
                            inserted = await self._db.insert_urls(filtered, source="dork")
                            page_info = f" first={first_offset}" if engine == "bing" else ""
                            logger.info(
                                "[DORK:%s/%s%s] query=%r -> hasil=%d | lolos=%d | baru=%d",
                                active_category,
                                engine,
                                page_info,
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

                cycle_idx += 1
                if not self._stop_event.is_set():
                    logger.info(
                        "[DORK] Siklus kategori (%s) selesai. Istirahat %.0fs...",
                        ",".join(categories),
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
