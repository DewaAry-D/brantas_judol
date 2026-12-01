"""Stage 1: Crawler link alternatif/outbound dan link-in-bio/redirect expander dari URL READY_TO_SUBMIT."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from src.config import Settings, settings as default_settings
from src.db import Database
from src.normalizer import extract_domain, normalize_url
from src.workers.dorker import is_blacklisted_domain
from src.workers.judge import ISP_BLOCK_URL_SIGNATURES, PARKED_URL_SIGNATURES

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 10.0
MAX_HTML_BYTES = 512 * 1024
POLL_INTERVAL_SECONDS = 5.0
STALE_RECOVERY_INTERVAL_SECONDS = 120.0
MAX_OUTBOUND_PER_PAGE = 40
MAX_LINKS_PER_DOMAIN = 2
MAX_LINKBIO_DESTINATIONS = 30

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
}

LINKBIO_DOMAINS = frozenset(
    {
        "heylink.me",
        "linktr.ee",
        "s.id",
        "biolinky.co",
        "lynkid.id",
        "lynk.id",
        "campsite.bio",
        "taplink.cc",
        "bio.link",
        "beacons.ai",
        "instabio.cc",
        "msha.ke",
        "carrd.co",
        "solo.to",
        "direct.me",
        "allmylinks.com",
        "linkr.bio",
        "desty.page",
        "bit.ly",
        "tinyurl.com",
        "cutt.ly",
        "rebrand.ly",
        "shorturl.at",
        "rb.gy",
        "t.ly",
        "gg.gg",
        "is.gd",
        "ow.ly",
    }
)

SKIP_OUTBOUND_DOMAINS = frozenset(
    {
        "google.com",
        "google.co.id",
        "googleapis.com",
        "gstatic.com",
        "googletagmanager.com",
        "youtube.com",
        "youtu.be",
        "facebook.com",
        "fb.com",
        "instagram.com",
        "tiktok.com",
        "twitter.com",
        "x.com",
        "t.me",
        "telegram.me",
        "wa.me",
        "whatsapp.com",
        "api.whatsapp.com",
        "line.me",
        "discord.gg",
        "discord.com",
        "github.com",
        "cloudflare.com",
        "jsdelivr.net",
        "unpkg.com",
        "cdnjs.cloudflare.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "w3.org",
        "schema.org",
        "apple.com",
        "play.google.com",
        "apps.apple.com",
        "wordpress.org",
        "livechatinc.com",
        "tawk.to",
    }
)

STATIC_ASSET_EXTENSIONS = (
    ".css",
    ".js",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".pdf",
    ".zip",
    ".mp4",
    ".mp3",
)

PRIORITY_ANCHOR_KEYWORDS = (
    "link alternatif",
    "alternatif",
    "daftar",
    "login",
    "masuk",
    "mirror",
    "rtp",
    "vip",
    "resmi",
    "klaim",
    "cair",
)

COMMON_GAMBLING_PATHS = frozenset(
    {
        "/login",
        "/daftar",
        "/register",
        "/promo",
        "/masuk",
        "/home",
        "/index.php",
        "/index.html",
        "/rtp",
        "/bonus",
    }
)

DEFACEMENT_HOST_SUFFIXES = (".go.id", ".ac.id", ".sch.id", ".desa.id", ".or.id")

_META_REFRESH_URL_RE = re.compile(r"url\s*=\s*['\"]?([^'\";\s>]+)", re.IGNORECASE)
_JS_REDIRECT_RE = re.compile(
    r"""(?:window\.location(?:\.href)?|location\.href|location\.(?:replace|assign))\s*(?:=|\()\s*['"]([^'"]+)['"]""",
    re.IGNORECASE,
)


def _host_matches(host: str, domain_set: frozenset[str]) -> bool:
    return any(host == base or host.endswith(f".{base}") for base in domain_set)


def is_linkbio_or_shortener(url: str) -> bool:
    """Kembalikan True jika URL berada pada domain link-in-bio atau URL shortener target."""
    normalized = normalize_url(url)
    if normalized is None:
        return False
    host = extract_domain(normalized)
    return _host_matches(host, LINKBIO_DOMAINS)


def extract_meta_refresh_url(html: str, base_url: str) -> str | None:
    """Ekstrak URL tujuan dari tag <meta http-equiv='refresh'>."""
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    for meta in soup.find_all("meta", attrs={"http-equiv": re.compile(r"^refresh$", re.I)}):
        content = str(meta.get("content", ""))
        match = _META_REFRESH_URL_RE.search(content)
        if match:
            target = urljoin(base_url, match.group(1).strip())
            if normalize_url(target) is not None:
                return target
    return None


def extract_js_redirect_urls(html: str, base_url: str) -> list[str]:
    """Ekstrak URL redirect sederhana dari snippet JavaScript halaman."""
    results: list[str] = []
    seen: set[str] = set()
    for match in _JS_REDIRECT_RE.finditer(html):
        candidate = urljoin(base_url, match.group(1).strip())
        normalized = normalize_url(candidate)
        if normalized and normalized not in seen:
            seen.add(normalized)
            results.append(candidate)
    return results


def collapse_common_gambling_path(url: str) -> str:
    """Ciutkan path generik (/login, /daftar, /promo, dll.) ke root domain agar tidak spam path."""
    normalized = normalize_url(url)
    if normalized is None:
        return url

    host = extract_domain(normalized)
    if _host_matches(host, LINKBIO_DOMAINS) or host.endswith(DEFACEMENT_HOST_SUFFIXES):
        return url

    parsed = urlsplit(url.strip())
    clean_path = parsed.path.rstrip("/").lower()
    if clean_path in COMMON_GAMBLING_PATHS:
        scheme = parsed.scheme.lower() if parsed.scheme else "https"
        return f"{scheme}://{parsed.netloc.lower()}/"
    return url


def _is_candidate_external_url(url: str, base_host: str) -> tuple[bool, str | None]:
    normalized = normalize_url(url)
    if normalized is None:
        return False, None

    host = extract_domain(normalized)
    if host == base_host or _host_matches(host, SKIP_OUTBOUND_DOMAINS):
        return False, None

    path_only = urlsplit(url).path.lower()
    if path_only.endswith(STATIC_ASSET_EXTENSIONS):
        return False, None

    return True, normalized


def extract_outbound_links(
    html: str,
    base_url: str,
    max_links: int = MAX_OUTBOUND_PER_PAGE,
) -> tuple[list[str], list[str]]:
    """Ekstrak tautan keluar dari HTML menjadi (direct_snowball_urls, linkbio_urls)."""
    base_normalized = normalize_url(base_url)
    base_host = extract_domain(base_normalized) if base_normalized else ""

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    prioritized: list[str] = []
    regular: list[str] = []

    meta_url = extract_meta_refresh_url(html, base_url)
    if meta_url:
        prioritized.append(meta_url)
    prioritized.extend(extract_js_redirect_urls(html, base_url))

    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        resolved = urljoin(base_url, href)
        anchor_text = anchor.get_text(" ", strip=True).lower()
        in_footer = anchor.find_parent("footer") is not None
        if in_footer or any(kw in anchor_text for kw in PRIORITY_ANCHOR_KEYWORDS):
            prioritized.append(resolved)
        else:
            regular.append(resolved)

    direct_urls: list[str] = []
    linkbio_urls: list[str] = []
    seen_norm: set[str] = set()
    domain_counts: dict[str, int] = {}

    for raw_candidate in (*prioritized, *regular):
        if len(direct_urls) + len(linkbio_urls) >= max_links:
            break

        if is_linkbio_or_shortener(raw_candidate):
            norm_bio = normalize_url(raw_candidate)
            if norm_bio and norm_bio not in seen_norm:
                seen_norm.add(norm_bio)
                linkbio_urls.append(raw_candidate.strip())
            continue

        collapsed = collapse_common_gambling_path(raw_candidate)
        ok, norm_direct = _is_candidate_external_url(collapsed, base_host=base_host)
        if not ok or norm_direct is None:
            continue
        if norm_direct not in seen_norm:
            target_host = extract_domain(norm_direct)
            if domain_counts.get(target_host, 0) >= MAX_LINKS_PER_DOMAIN:
                continue
            domain_counts[target_host] = domain_counts.get(target_host, 0) + 1
            seen_norm.add(norm_direct)
            direct_urls.append(collapsed.strip())

    return direct_urls, linkbio_urls


def extract_redirect_urls(redirect_chain: Iterable[str], source_domain: str) -> list[str]:
    """Panen domain tujuan redirect (301/302) yang berbeda dari asal, tanpa blokir ISP/parkir/blacklist."""
    collected: list[str] = []
    seen_norm: set[str] = set()
    for raw_url in redirect_chain:
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue
        lowered_raw = raw_url.lower()
        if any(sig in lowered_raw for sig in ISP_BLOCK_URL_SIGNATURES):
            continue
        if any(sig in lowered_raw for sig in PARKED_URL_SIGNATURES):
            continue

        collapsed = collapse_common_gambling_path(raw_url)
        norm = normalize_url(collapsed)
        if norm is None:
            continue
        host = extract_domain(norm)
        if host == source_domain:
            continue
        if _host_matches(host, SKIP_OUTBOUND_DOMAINS) or is_blacklisted_domain(host):
            continue
        if norm not in seen_norm:
            seen_norm.add(norm)
            collected.append(collapsed.strip())
    return collected


async def _fetch_html_limited(
    client: httpx.AsyncClient,
    url: str,
) -> tuple[str | None, str | None, list[str]]:
    """Ambil HTML dengan batas MAX_HTML_BYTES (anti-OOM) dan kembalikan (final_url, html, redirect_chain)."""
    try:
        async with client.stream("GET", url, follow_redirects=True) as response:
            redirect_chain = [str(r.url) for r in response.history] + [str(response.url)]
            if response.status_code >= 400:
                return str(response.url), None, redirect_chain
            ct = response.headers.get("content-type", "").lower()
            if ct and not any(tok in ct for tok in ("html", "xhtml", "xml", "text/plain")):
                return str(response.url), None, redirect_chain

            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                if not chunk:
                    continue
                remaining = MAX_HTML_BYTES - total
                if remaining <= 0:
                    break
                if len(chunk) > remaining:
                    chunks.append(chunk[:remaining])
                    break
                chunks.append(chunk)
                total += len(chunk)

            raw_bytes = b"".join(chunks)
            html = raw_bytes.decode(response.encoding or "utf-8", errors="replace")
            return str(response.url), html, redirect_chain
    except (httpx.HTTPError, UnicodeError, OSError):
        return None, None, []


async def expand_linkbio_url(client: httpx.AsyncClient, url: str) -> list[str]:
    """Ekspansi shortener/redirect dan panen tautan keluar dari halaman link-in-bio."""
    final_url, html, redirect_chain = await _fetch_html_limited(client, url)
    if not final_url:
        return []

    collected: list[str] = []
    seen_norm: set[str] = set()

    def _add_target(candidate: str) -> None:
        if len(collected) >= MAX_LINKBIO_DESTINATIONS:
            return
        lowered = candidate.lower()
        if any(sig in lowered for sig in ISP_BLOCK_URL_SIGNATURES):
            return
        if any(sig in lowered for sig in PARKED_URL_SIGNATURES):
            return
        collapsed = collapse_common_gambling_path(candidate)
        if is_linkbio_or_shortener(collapsed):
            return
        norm = normalize_url(collapsed)
        if norm is None:
            return
        host = extract_domain(norm)
        if _host_matches(host, SKIP_OUTBOUND_DOMAINS) or is_blacklisted_domain(host):
            return
        if norm not in seen_norm:
            seen_norm.add(norm)
            collected.append(collapsed.strip())

    for hop_url in redirect_chain:
        if not is_linkbio_or_shortener(hop_url):
            _add_target(hop_url)

    if not is_linkbio_or_shortener(final_url):
        _add_target(final_url)

    if html:
        meta_target = extract_meta_refresh_url(html, final_url)
        if meta_target:
            _add_target(meta_target)
        for js_target in extract_js_redirect_urls(html, final_url):
            _add_target(js_target)

        if is_linkbio_or_shortener(final_url):
            direct_from_hub, _ = extract_outbound_links(
                html,
                base_url=final_url,
                max_links=MAX_LINKBIO_DESTINATIONS,
            )
            for item in direct_from_hub:
                _add_target(item)

    return collected


class SnowballWorker:
    """Worker Stage 1: crawl link keluar dari READY_TO_SUBMIT dengan locking khusus Laptop 2 & 3."""

    def __init__(
        self,
        settings: Settings | None = None,
        db: Database | None = None,
    ) -> None:
        self._settings = settings or default_settings
        self._db = db or Database(self._settings)
        self._semaphore = asyncio.Semaphore(self._settings.max_concurrency)
        self._stop_event = asyncio.Event()

    async def process_item(
        self,
        item: dict[str, Any],
        http_client: httpx.AsyncClient,
    ) -> tuple[int, int]:
        """Crawl satu URL induk, insert kandidat baru, lalu tandai DONE (atau reset jika batal)."""
        url_id = int(item["id"])
        raw_url = str(item["raw_url"])
        normalized_url = str(item["normalized_url"])

        try:
            async with self._semaphore:
                final_url, html, redirect_chain = await _fetch_html_limited(http_client, raw_url)
                source_domain = extract_domain(normalized_url)
                redirect_urls = extract_redirect_urls(redirect_chain, source_domain=source_domain)

                if html and final_url:
                    direct_urls, linkbio_urls = extract_outbound_links(html, base_url=final_url)
                else:
                    direct_urls, linkbio_urls = [], []

                all_direct = list(dict.fromkeys([*redirect_urls, *direct_urls]))
                expanded_targets: list[str] = []
                for bio_url in linkbio_urls[:10]:
                    expanded_targets.extend(await expand_linkbio_url(http_client, bio_url))

                inserted_snowball = await self._db.insert_urls(all_direct, source="snowball")
                inserted_linkbio = await self._db.insert_urls(expanded_targets, source="linkbio")
                await self._db.mark_snowball_done(url_id)

                logger.info(
                    "[SNOWBALL] %s -> redirect=%d outbound=%d (baru=%d) | linkbio=%d (baru=%d)",
                    normalized_url,
                    len(redirect_urls),
                    len(direct_urls),
                    inserted_snowball,
                    len(expanded_targets),
                    inserted_linkbio,
                )
                return inserted_snowball, inserted_linkbio
        except asyncio.CancelledError:
            await self._db.reset_snowball_status(url_id)
            raise
        except Exception as exc:
            logger.warning("[SNOWBALL ERROR] %s (%s) -> reset ke PENDING", normalized_url, exc)
            await self._db.reset_snowball_status(url_id)
            return 0, 0

    async def stale_snowball_recovery_loop(self) -> None:
        """Pulihkan snowball_status PROCESSING yang macet setiap STALE_RECOVERY_INTERVAL_SECONDS."""
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=STALE_RECOVERY_INTERVAL_SECONDS,
                )
                break
            except TimeoutError:
                pass

            try:
                recovered = await self._db.recover_stale_snowball_locks()
                if recovered > 0:
                    logger.warning(
                        "[SNOWBALL RECOVERY] %d stale lock dikembalikan ke PENDING",
                        recovered,
                    )
            except Exception as exc:
                logger.exception("[SNOWBALL RECOVERY ERROR] %s", exc)

    async def run(self) -> None:
        """Jalankan loop utama snowball crawler hingga dihentikan."""
        await self._db.connect()
        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS),
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            max_redirects=5,
        )
        recovery_task = asyncio.create_task(self.stale_snowball_recovery_loop())
        batch_size = max(self._settings.max_concurrency * 2, 4)

        logger.info(
            "SnowballWorker aktif (worker_id=%s, max_concurrency=%d)",
            self._settings.worker_id,
            self._settings.max_concurrency,
        )

        try:
            while not self._stop_event.is_set():
                try:
                    batch = await self._db.fetch_snowball_batch(
                        worker_id=self._settings.worker_id,
                        batch_size=batch_size,
                    )
                    if not batch:
                        await asyncio.sleep(POLL_INTERVAL_SECONDS)
                        continue

                    await asyncio.gather(
                        *(self.process_item(item, http_client) for item in batch),
                        return_exceptions=True,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("[SNOWBALL LOOP ERROR] %s", exc)
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
        finally:
            self._stop_event.set()
            recovery_task.cancel()
            await asyncio.gather(recovery_task, return_exceptions=True)
            await http_client.aclose()
            await self._db.close()
            logger.info("SnowballWorker berhenti dengan rapi.")


def main() -> None:
    """Entrypoint CLI: python -m src.workers.snowball."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    worker = SnowballWorker()
    try:
        asyncio.run(worker.run())
    except KeyboardInterrupt:
        logger.info("Dihentikan oleh pengguna (KeyboardInterrupt).")


if __name__ == "__main__":
    main()
