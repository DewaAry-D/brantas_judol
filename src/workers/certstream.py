"""Stage 1: Listener Certificate Transparency (CT) Logs via Certstream (khusus Laptop 1)."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any

import certstream

from src.config import Settings, settings as default_settings
from src.db import Database
from src.domain_policy import host_matches
from src.normalizer import normalize_url

logger = logging.getLogger(__name__)

DEFAULT_CERTSTREAM_URL = "wss://certstream.calidog.io/"
BATCH_SIZE = 100
FLUSH_INTERVAL_SECONDS = 3.0
RECONNECT_DELAY_SECONDS = 5.0
MAX_SEEN_CACHE = 20_000
HEARTBEAT_INTERVAL_CERTS = 2_000

STRONG_KEYWORDS = (
    "slotgacor",
    "judol",
    "judionline",
    "maxwin",
    "rtpslot",
    "rtplive",
    "pragmatic",
    "pgsoft",
    "sbobet",
    "linkalternatif",
    "pinjol",
    "danakaget",
    "dana-kaget",
    "tarikdana",
    "pinjamcepat",
    "danacepat",
    "caircepat",
    "pay4d",
    "bandartogel",
    "bandarslot",
    "situsslot",
    "mahjongways",
    "sabungayam",
    "dewapoker",
    "hokislot",
    "cuanslot",
    "bosslot",
    "vipslot",
    "toto4d",
    "toto88",
    "toto99",
    "toto77",
    "slot88",
    "slot77",
    "slot99",
    "slot777",
    "slot138",
    "slot303",
    "slot365",
    "slot5000",
    "zeus88",
    "olympus88",
    "bola88",
    "raja88",
    "mpo88",
    "qq88",
    "indo4d",
    "situs4d",
    "brimo-kupon",
    "gebyar-bri",
    "kupon-bri",
    "undian-bri",
    "undian-bca",
    "undian-mandiri",
)

MEDIUM_KEYWORDS = (
    "slot",
    "gacor",
    "toto",
    "togel",
    "maxwin",
    "rtp",
    "zeus",
    "olympus",
    "mahjong",
    "casino",
    "poker",
    "parlay",
    "jackpot",
    "scatter",
    "pinjam",
    "pinjaman",
    "dana",
    "undian",
    "hadiah",
    "klaim",
    "bansos",
    "subsidi",
    "cuan",
    "hoki",
    "bandar",
    "mpo",
    "wede",
    "bet",
    "bri-",
    "-bri",
    "bca-",
    "-bca",
    "mandiri-",
    "-mandiri",
    "brimo",
    "livin",
    "kupon",
)

NUMBER_SIGNALS = ("88", "77", "138", "303", "777", "888", "4d")

CHEAP_TLDS = (
    ".xyz",
    ".vip",
    ".sbs",
    ".cfd",
    ".top",
    ".site",
    ".online",
    ".icu",
    ".click",
    ".buzz",
    ".lat",
    ".lol",
    ".win",
    ".bet",
    ".casino",
    ".cc",
    ".my.id",
    ".biz.id",
    ".pw",
)

EXCLUDED_HOST_PREFIXES = ("cpanel.", "webmail.", "mail.", "autodiscover.")

EXCLUDED_BASE_DOMAINS = frozenset(
    {
        "cloudfront.net",
        "amazonaws.com",
        "googleusercontent.com",
        "azurewebsites.net",
        "fastly.net",
        "akamaized.net",
        "github.io",
        "cloudflare.net",
        "wordpress.com",
        "googleapis.com",
        "apple.com",
        "microsoft.com",
        "google.com",
        "facebook.com",
        "instagram.com",
        "tiktok.com",
        "youtube.com",
        "bri.co.id",
        "bca.co.id",
        "bankmandiri.co.id",
        "bni.co.id",
    }
)

_STRONG_RE = re.compile("|".join(re.escape(k) for k in STRONG_KEYWORDS))
_MEDIUM_RE = re.compile("|".join(re.escape(k) for k in MEDIUM_KEYWORDS))
_NUMBER_RE = re.compile("|".join(re.escape(k) for k in NUMBER_SIGNALS))

_all_keywords_sorted = sorted(set((*STRONG_KEYWORDS, *MEDIUM_KEYWORDS)), key=len)
_minimal_any_keywords: list[str] = []
for _kw in _all_keywords_sorted:
    if not any(prev in _kw for prev in _minimal_any_keywords):
        _minimal_any_keywords.append(_kw)
_ANY_KEYWORD_RE = re.compile("|".join(re.escape(k) for k in _minimal_any_keywords))

FOREIGN_CCTLD_SUFFIXES = (
    ".cn", ".ru", ".ua", ".fr", ".it", ".de", ".uk", ".pl", ".br",
    ".es", ".pt", ".nl", ".se", ".tr", ".vn", ".th", ".bd", ".in",
    ".gr", ".mx", ".ar", ".cl", ".pe", ".za", ".jp", ".kr",
)


def _is_excluded_infra_host(domain: str) -> bool:
    if domain.startswith(EXCLUDED_HOST_PREFIXES):
        return True
    return host_matches(domain, EXCLUDED_BASE_DOMAINS)


def clean_cert_domain(raw_domain: str) -> str | None:
    """Bersihkan wildcard '*.' dan tolak domain infrastruktur yang bukan target."""
    if not isinstance(raw_domain, str):
        return None

    domain = raw_domain.strip().lower().rstrip(".")
    if not domain or " " in domain:
        return None

    if domain.startswith("*."):
        domain = domain[2:]

    if "*" in domain or "." not in domain:
        return None

    if _is_excluded_infra_host(domain):
        return None

    if normalize_url(f"https://{domain}") is None:
        return None

    return domain


def _fast_clean_domain(raw_domain: str) -> str | None:
    """Pembersihan string super ringan TANPA normalize_url untuk pre-screening."""
    if not isinstance(raw_domain, str):
        return None
    domain = raw_domain.strip().lower().rstrip(".")
    if domain.startswith("*."):
        domain = domain[2:]
    if not domain or "*" in domain or "." not in domain or " " in domain:
        return None
    if domain.endswith(FOREIGN_CCTLD_SUFFIXES) or _is_excluded_infra_host(domain):
        return None
    return domain


def _is_suspicious_cleaned_domain(cleaned: str) -> bool:
    if _STRONG_RE.search(cleaned):
        return True

    medium_hits = set(_MEDIUM_RE.findall(cleaned))
    if not medium_hits:
        return False

    if any(cleaned.endswith(tld) for tld in CHEAP_TLDS):
        return True

    number_hits = set(_NUMBER_RE.findall(cleaned))
    return len(medium_hits | number_hits) >= 2


def is_suspicious_domain(domain: str) -> bool:
    """Cek kata kunci murah dulu; tidak perlu panggil normalize_url berulang."""
    if not isinstance(domain, str):
        return False
    lowered = domain.strip().lower()
    if not lowered or not _ANY_KEYWORD_RE.search(lowered):
        return False

    cleaned = _fast_clean_domain(lowered)
    if cleaned is None:
        return False

    return _is_suspicious_cleaned_domain(cleaned)


def extract_domains_from_message(message: dict[str, Any]) -> list[str]:
    """Dukung endpoint /domains-only (dns_entries) maupun / (certificate_update)."""
    if not isinstance(message, dict):
        return []

    msg_type = message.get("message_type")
    if msg_type == "dns_entries":
        all_domains = message.get("data", [])
    elif msg_type == "certificate_update":
        all_domains = message.get("data", {}).get("leaf_cert", {}).get("all_domains", [])
    else:
        return []

    if not isinstance(all_domains, list):
        return []

    seen: set[str] = set()
    urls: list[str] = []
    for raw_domain in all_domains:
        if not isinstance(raw_domain, str):
            continue
        lowered = raw_domain.strip().lower()
        # 99%+ domain langsung gugur di sini dalam satu C-regex scan
        if not lowered or not _ANY_KEYWORD_RE.search(lowered):
            continue
        cleaned = _fast_clean_domain(lowered)
        if cleaned is None or not _is_suspicious_cleaned_domain(cleaned):
            continue
        # normalize_url HANYA dipanggil untuk <1% domain yang lolos filter
        candidate_url = f"https://{cleaned}"
        normalized = normalize_url(candidate_url)
        if normalized and normalized not in seen:
            seen.add(normalized)
            urls.append(candidate_url)
    return urls


class CertstreamHeartbeatTracker:
    """Penghitung sertifikat CT Logs untuk log heartbeat periodik setiap N sertifikat."""

    def __init__(self, interval: int = HEARTBEAT_INTERVAL_CERTS) -> None:
        self.interval = max(1, interval)
        self.scanned_certs = 0
        self.matched_domains = 0

    def record(self, matched_count: int) -> str | None:
        """Catat 1 sertifikat yang dipindai dan kembalikan pesan log jika mencapai kelipatan interval."""
        self.scanned_certs += 1
        self.matched_domains += max(0, matched_count)
        if self.scanned_certs % self.interval == 0:
            return (
                f"[CERTSTREAM] Dipindai: {self.scanned_certs} sertifikat | "
                f"Lolos filter: {self.matched_domains} domain"
            )
        return None


class CertstreamWorker:
    """Worker Stage 1: dengarkan CT Logs di thread terpisah lalu batch-insert via asyncpg."""

    def __init__(
        self,
        settings: Settings | None = None,
        db: Database | None = None,
        certstream_url: str | None = None,
    ) -> None:
        self._settings = settings or default_settings
        self._db = db or Database(self._settings)
        self._certstream_url = certstream_url or os.getenv("CERTSTREAM_URL", DEFAULT_CERTSTREAM_URL)
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=5000)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._stop_event = asyncio.Event()
        self._heartbeat = CertstreamHeartbeatTracker(HEARTBEAT_INTERVAL_CERTS)

    def _enqueue_url(self, loop: asyncio.AbstractEventLoop, url: str) -> None:
        normalized = normalize_url(url)
        if normalized is None or normalized in self._seen:
            return

        self._seen[normalized] = None
        if len(self._seen) > MAX_SEEN_CACHE:
            self._seen.popitem(last=False)

        if not self._queue.full():
            self._queue.put_nowait(url)

    def _listener_thread(self, loop: asyncio.AbstractEventLoop) -> None:
        def on_message(message: dict[str, Any], context: Any) -> None:
            if self._stop_event.is_set():
                raise SystemExit(0)
            if not isinstance(message, dict) or message.get("message_type") not in (
                "certificate_update",
                "dns_entries",
            ):
                return

            urls = extract_domains_from_message(message)
            heartbeat_msg = self._heartbeat.record(len(urls))
            if heartbeat_msg:
                logger.info(heartbeat_msg)

            for url in urls:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._enqueue_url, loop, url)

        while not self._stop_event.is_set():
            try:
                logger.info("Menghubungkan ke Certstream: %s", self._certstream_url)
                certstream.listen_for_events(on_message, url=self._certstream_url)
            except SystemExit:
                break
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "Koneksi Certstream terputus (%s). Reconnect dalam %.0fs...",
                    exc,
                    RECONNECT_DELAY_SECONDS,
                )
                time.sleep(RECONNECT_DELAY_SECONDS)

    async def _flush_batch(self, batch: list[str]) -> None:
        if not batch:
            return
        try:
            inserted = await self._db.insert_urls(batch, source="certstream")
            logger.info("[CERTSTREAM] Kandidat=%d | Baru masuk DB=%d", len(batch), inserted)
        except Exception as exc:
            logger.exception("[CERTSTREAM DB ERROR] Gagal insert batch (%d URL): %s", len(batch), exc)

    async def run(self) -> None:
        """Jalankan listener thread dan async batch writer hingga dihentikan."""
        await self._db.connect()
        loop = asyncio.get_running_loop()
        thread = threading.Thread(
            target=self._listener_thread,
            args=(loop,),
            name="certstream-listener",
            daemon=True,
        )
        thread.start()
        if self._certstream_url.startswith(("ws://", "wss://")) and not self._certstream_url.rstrip("/").endswith(
            "/domains-only"
        ):
            logger.warning(
                "CERTSTREAM_URL (%s) belum memakai /domains-only; pertimbangkan /domains-only untuk CPU & bandwidth jauh lebih ringan.",
                self._certstream_url,
            )
        logger.info("CertstreamWorker aktif (worker_id=%s)", self._settings.worker_id)

        batch: list[str] = []
        last_flush = time.monotonic()

        try:
            while not self._stop_event.is_set():
                timeout = max(0.2, FLUSH_INTERVAL_SECONDS - (time.monotonic() - last_flush))
                try:
                    url = await asyncio.wait_for(self._queue.get(), timeout=timeout)
                    batch.append(url)
                except TimeoutError:
                    pass

                now = time.monotonic()
                if batch and (len(batch) >= BATCH_SIZE or (now - last_flush) >= FLUSH_INTERVAL_SECONDS):
                    await self._flush_batch(batch)
                    batch.clear()
                    last_flush = now
        finally:
            self._stop_event.set()
            while not self._queue.empty():
                batch.append(self._queue.get_nowait())
            await self._flush_batch(batch)
            await self._db.close()
            logger.info("CertstreamWorker berhenti dengan rapi.")


def main() -> None:
    """Entrypoint CLI: python -m src.workers.certstream."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    worker = CertstreamWorker()
    try:
        asyncio.run(worker.run())
    except KeyboardInterrupt:
        logger.info("Dihentikan oleh pengguna (KeyboardInterrupt).")


if __name__ == "__main__":
    main()
