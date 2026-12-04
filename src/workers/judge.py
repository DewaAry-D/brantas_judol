"""Stage 3: Async HTTP Fetcher, Pre-Filter (404/parked/Internet Positif), dan DeepSeek Uncensored Judge."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
import openai
from bs4 import BeautifulSoup
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.config import Settings, settings as default_settings
from src.db import (
    STATUS_DEAD,
    STATUS_NEEDS_REVIEW,
    STATUS_NEW,
    STATUS_READY_TO_SUBMIT,
    STATUS_REJECTED_AI,
    STATUS_REJECTED_PREFILTER,
    Database,
)
from src.domain_policy import is_judge_blocked_domain
from src.normalizer import extract_domain

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 10.0
MAX_HTML_BYTES = 512 * 1024
MAX_BODY_CHARS = 3500
POLL_INTERVAL_SECONDS = 3.0
STALE_RECOVERY_INTERVAL_SECONDS = 120.0
DEEPSEEK_MAX_TOKENS = 550
AI_PARSE_MAX_ATTEMPTS = 3
RATE_LIMIT_COOLDOWN_SECONDS = 25.0

VALID_PAGE_TYPES = frozenset({"operator", "doorway_seo", "review_affiliate", "demo", "other"})
READY_OPERATOR_CATEGORIES = frozenset({"judol", "phishing", "pinjol"})
READY_DIRECT_ILLEGAL_CATEGORIES = frozenset({"defacement", "scam", "pornografi", "other_illegal"})
# Pornografi eksplisit tetap ilegal diakses di Indonesia (UU ITE/Komdigi) meski berbahasa asing.
GLOBAL_ILLEGAL_CATEGORIES = frozenset({"pornografi"})
REJECT_PAGE_TYPES = frozenset({"review_affiliate", "demo"})

_CATEGORY_ALIASES = {
    "porn": "pornografi",
    "pornography": "pornografi",
    "adult": "pornografi",
    "nsfw": "pornografi",
    "bokep": "pornografi",
    "illegal": "other_illegal",
    "ilegal": "other_illegal",
    "lainnya": "other_illegal",
    "malware": "other_illegal",
    "narkoba": "other_illegal",
}

try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:  # pragma: no cover
    CurlAsyncSession = None  # type: ignore[assignment]

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
}

ISP_BLOCK_URL_SIGNATURES = (
    "internetpositif",
    "trustpositif",
    "aduankonten.id",
    "lamanlabuh.aduankonten",
    "mercusuar.uzone.id",
    "internetbaik.telkomsel",
    "blokir.kominfo",
    "blokir.komdigi",
)

ISP_BLOCK_TEXT_SIGNATURES = (
    "internet positif",
    "trustpositif",
    "aduankonten.id",
    "situs ini diblokir",
    "situs diblokir",
    "akses ke situs ini diblokir",
    "halaman ini diblokir",
    "blocked by kominfo",
    "blocked by komdigi",
    "konten negatif",
    "undang-undang nomor 19 tahun 2016",
)

PARKED_URL_SIGNATURES = (
    "sedoparking.com",
    "dan.com",
    "afternic.com",
    "hugedomains.com",
    "bodis.com",
    "parkingcrew.net",
    "above.com",
)

PARKED_TEXT_SIGNATURES = (
    "this domain is for sale",
    "domain is for sale",
    "buy this domain",
    "sedo domain parking",
    "parked free, courtesy of godaddy",
    "this web page is parked",
    "domain ini dijual",
    "this domain has expired",
    "domain has expired",
    "hugedomains.com",
    "afternic.com",
)

ALLOWED_CONTENT_TYPE_TOKENS = ("html", "xhtml", "xml", "text/plain")
NOISE_TAGS = ("script", "style", "noscript", "svg", "iframe", "canvas", "template")

DEEPSEEK_SYSTEM_PROMPT = """Kamu adalah analis keamanan siber untuk kompetisi pemberantasan situs ilegal Indonesia (IMPHNEN).
Tugas: klasifikasikan halaman web. Jangan menganggap semua konten bertema judi sebagai operator judol.

Kategori (category): judol | pinjol | phishing | defacement | scam | pornografi | other_illegal | safe
Jenis halaman (page_type): operator | doorway_seo | review_affiliate | demo | other

Panduan kategori ilegal:
- judol: situs perjudian daring/slot/togel/kasino uang asli.
- pinjol: pinjaman online ilegal/tidak berizin.
- phishing: halaman tiruan login bank/e-wallet/bansos/kupon untuk mencuri data/OTP/PIN.
- defacement: situs instansi/kampus/organisasi (.go.id/.ac.id/.sch.id/.desa.id/.or.id) yang diretas atau disusupi konten ilegal/judol.
- scam: penipuan digital (investasi bodong, giveaway/undian palsu, penipuan jual-beli/WhatsApp/Telegram).
- pornografi: situs konten dewasa eksplisit, video/foto/streaming pornografi, atau layanan prostitusi daring.
- other_illegal: aktivitas ilegal lainnya (penjualan narkoba/obat terlarang, senjata ilegal, pemalsuan dokumen/KTP/ijazah, jual-beli data pribadi/akun curian, distribusi malware/stealer, pemerasan/ilegal lainnya).
- safe: situs sah/aman.

page_type:
- operator: situs yang menerima daftar/login dan deposit uang asli atau form phishing/pinjol/scam langsung (form, rekening, e-wallet, QRIS, CS).
- doorway_seo: artikel promosi, mirror, zerkalo, halaman bonus/link-alternatif, atau jaringan subdomain SEO yang mempromosikan judi/kasino, tapi bukan loket daftar/deposit langsung. Jika menyasar Indonesia, tetap set is_illegal=true, category="judol", page_type="doorway_seo", targets_indonesia=true; jika artikel SEO bahasa asing tanpa form daftar/deposit, set is_illegal=false dan category="safe".
- review_affiliate: situs review, forum bonus, direktori, perbandingan, atau situs afiliasi (contoh: lcb.org, askgamblers, wizardofodds).
- demo: slot/roulette/kasino gratis, token virtual, sosial, atau sweepstakes tanpa uang asli.
- other: selain itu (termasuk halaman defacement, situs pornografi, penipuan tanpa form login, atau situs aktivitas ilegal lainnya).

targets_indonesia = true hanya jika ada bukti jelas menyasar Indonesia: bahasa Indonesia, IDR/Rp, bank atau e-wallet lokal (QRIS, DANA, OVO, GoPay, BRI, BCA, Mandiri, pulsa), istilah/brand lokal (slot gacor, togel, depo pulsa, link alternatif, brimo, bansos, bokep indo), atau domain .id.

Set is_illegal=false dan category="safe" untuk: berita, edukasi kesehatan/seksual non-pornografi, forum umum, marketplace sah, review/afiliasi, demo/gratis/sweepstakes, regulator, bantuan judi bermasalah, dan artikel SEO judi bahasa asing tanpa form daftar/deposit.

Aturan ketat:
1. Balas HANYA dengan satu objek JSON valid tanpa markdown atau teks tambahan.
2. Format wajib:
{"is_illegal": true/false, "category": "judol|pinjol|phishing|defacement|scam|pornografi|other_illegal|safe", "page_type": "operator|doorway_seo|review_affiliate|demo|other", "targets_indonesia": true/false, "confidence": 0.0-1.0, "reason": "maksimal 12 kata tanpa tanda kutip ganda"}
3. Field reason wajib singkat (maksimal 12 kata) dan DILARANG mengandung tanda kutip ganda (")."""

_WHITESPACE_RE = re.compile(r"\s+")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_LOGIN_RE = re.compile(r"\b(login|daftar|register|sign[\s-]?up|masuk|registrasi)\b", re.I)
_DEPOSIT_RE = re.compile(r"\b(deposit|depo|withdraw|withdrawal|tarik dana|wd)\b", re.I)
_PAY_CS_RE = re.compile(
    r"qris|\bdana\b|gopay|ovo|shopeepay|rekening|bank\s?(?:bri|bca|mandiri|bni)|whatsapp|wa\.me|\bt\.me/",
    re.I,
)


@dataclass(frozen=True)
class PageContent:
    """Konten ringkas hasil ekstraksi HTML yang aman dikirim ke AI."""

    final_url: str
    http_status: int
    title: str
    meta_description: str
    body_text: str
    operator_signals: dict[str, bool | int] | None = None


@dataclass(frozen=True)
class PrefilterResult:
    """Hasil Lapis 1 Pre-Filter deterministik."""

    passed: bool
    status: str | None
    http_status: int | None
    reason: str
    content: PageContent | None = None


@dataclass(frozen=True)
class AIVerdict:
    """Hasil terstruktur dari klasifikasi DeepSeek Uncensored."""

    is_illegal: bool
    category: str
    confidence: float
    reason: str
    page_type: str = "other"
    targets_indonesia: bool = False


def _clean_text(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def _find_matching_signature(text: str, signatures: tuple[str, ...]) -> str | None:
    lowered = text.lower()
    for signature in signatures:
        if signature in lowered:
            return signature
    return None


def extract_operator_signals(html: str, visible_text: str = "") -> dict[str, bool | int]:
    """Hitung sinyal form login/daftar, deposit/withdraw, dan pembayaran/CS lokal dari HTML & teks terlihat."""
    raw_html = html or ""
    lowered_html = raw_html.lower()
    has_form = "<form" in lowered_html
    has_password = 'type="password"' in lowered_html or "type='password'" in lowered_html

    text = visible_text
    if not text and raw_html:
        try:
            soup = BeautifulSoup(raw_html, "lxml")
        except Exception:
            soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup.find_all(NOISE_TAGS):
            tag.decompose()
        text = _clean_text(soup.get_text(" ", strip=True))

    signals: dict[str, bool | int] = {
        "has_login_or_register_form": bool((has_form and _LOGIN_RE.search(text)) or has_password),
        "mentions_deposit_or_withdraw": bool(_DEPOSIT_RE.search(text)),
        "mentions_local_payment_or_cs": bool(_PAY_CS_RE.search(text)),
    }
    signals["score"] = sum(1 for val in signals.values() if val is True)
    return signals


def extract_page_content(
    html: str,
    final_url: str,
    http_status: int,
    max_body_chars: int = MAX_BODY_CHARS,
) -> PageContent:
    """Ekstrak title, meta description, dan teks bersih halaman hingga batas karakter aman."""
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    title = ""
    if soup.title and soup.title.string:
        title = _clean_text(soup.title.string)[:200]

    meta_description = ""
    meta_attrs: tuple[dict[str, Any], ...] = (
        {"name": re.compile(r"^description$", re.I)},
        {"property": re.compile(r"^og:description$", re.I)},
    )
    for attrs in meta_attrs:
        meta_tag = soup.find("meta", attrs=attrs)
        if meta_tag and meta_tag.get("content"):
            meta_description = _clean_text(str(meta_tag["content"]))[:300]
            if meta_description:
                break

    for tag in soup.find_all(NOISE_TAGS):
        tag.decompose()

    body_source = soup.body if soup.body is not None else soup
    body_text = _clean_text(body_source.get_text(" ", strip=True))[:max_body_chars]
    visible_text = _clean_text(f"{title} {meta_description} {body_text}")
    signals = extract_operator_signals(html, visible_text=visible_text)

    return PageContent(
        final_url=final_url,
        http_status=http_status,
        title=title,
        meta_description=meta_description,
        body_text=body_text,
        operator_signals=signals,
    )


def evaluate_http_response(
    http_status: int,
    final_url: str,
    content_type: str,
    html: str,
) -> PrefilterResult:
    """Jalankan Pre-Filter deterministik terhadap respons HTTP dan konten HTML."""
    if http_status in (404, 410) or http_status >= 500:
        return PrefilterResult(
            passed=False,
            status=STATUS_DEAD,
            http_status=http_status,
            reason=f"HTTP {http_status}",
        )

    if http_status == 403:
        return PrefilterResult(
            passed=False,
            status=STATUS_NEEDS_REVIEW,
            http_status=http_status,
            reason="HTTP 403 (perlu cek manual QA)",
        )

    if http_status >= 400:
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason=f"HTTP {http_status}",
        )

    ct_lower = content_type.lower().strip()
    if ct_lower and not any(token in ct_lower for token in ALLOWED_CONTENT_TYPE_TOKENS):
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason=f"Unsupported content-type: {ct_lower[:80]}",
        )

    isp_url_hit = _find_matching_signature(final_url, ISP_BLOCK_URL_SIGNATURES)
    if isp_url_hit:
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason=f"ISP block redirect: {isp_url_hit}",
        )

    parked_url_hit = _find_matching_signature(final_url, PARKED_URL_SIGNATURES)
    if parked_url_hit:
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason=f"Parked domain URL: {parked_url_hit}",
        )

    content = extract_page_content(html, final_url=final_url, http_status=http_status)
    combined_text = f"{content.title} {content.meta_description} {content.body_text}"

    isp_text_hit = _find_matching_signature(combined_text, ISP_BLOCK_TEXT_SIGNATURES)
    if isp_text_hit:
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason=f"ISP block page: {isp_text_hit}",
        )

    parked_text_hit = _find_matching_signature(combined_text, PARKED_TEXT_SIGNATURES)
    if parked_text_hit:
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason=f"Parked domain page: {parked_text_hit}",
        )

    if len(_clean_text(combined_text)) < 20:
        return PrefilterResult(
            passed=False,
            status=STATUS_REJECTED_PREFILTER,
            http_status=http_status,
            reason="Konten halaman terlalu pendek/kosong",
        )

    return PrefilterResult(
        passed=True,
        status=None,
        http_status=http_status,
        reason="OK",
        content=content,
    )


async def _fetch_with_curl_cffi(
    url: str,
    curl_session: Any | None = None,
) -> tuple[int, str, str, str] | None:
    """Fallback HTTP via curl_cffi impersonate Chrome saat httpx terkena HTTP 403."""
    if curl_session is None and CurlAsyncSession is None:
        return None
    try:
        if curl_session is not None:
            resp = await curl_session.get(
                url,
                timeout=HTTP_TIMEOUT_SECONDS,
                allow_redirects=True,
                max_redirects=5,
            )
        else:
            async with CurlAsyncSession(impersonate="chrome") as session:
                resp = await session.get(
                    url,
                    timeout=HTTP_TIMEOUT_SECONDS,
                    allow_redirects=True,
                    max_redirects=5,
                )
        content_type = ""
        if resp.headers:
            content_type = str(resp.headers.get("content-type", "") or resp.headers.get("Content-Type", ""))
        raw_bytes = resp.content[:MAX_HTML_BYTES] if isinstance(resp.content, (bytes, bytearray)) else b""
        encoding = getattr(resp, "encoding", None) or "utf-8"
        html = raw_bytes.decode(encoding, errors="replace")
        return int(resp.status_code), str(resp.url), content_type, html
    except Exception as exc:
        logger.debug("[CURL_CFFI FALLBACK ERROR] %s: %s", url, exc)
        return None


async def fetch_and_prefilter(
    client: httpx.AsyncClient,
    url: str,
    curl_session: Any | None = None,
) -> PrefilterResult:
    """Ambil halaman via httpx streaming (anti-OOM), dengan fallback curl_cffi untuk HTTP 403."""
    retry_with_curl = False
    html = ""
    try:
        async with client.stream("GET", url, follow_redirects=True) as response:
            http_status = response.status_code
            final_url = str(response.url)
            content_type = response.headers.get("content-type", "")

            # Tolak cepat sebelum membaca body jika status/header sudah tidak lolos.
            if http_status in (404, 410) or http_status >= 500:
                return PrefilterResult(
                    passed=False,
                    status=STATUS_DEAD,
                    http_status=http_status,
                    reason=f"HTTP {http_status}",
                )

            if http_status == 403:
                isp_url_hit = _find_matching_signature(final_url, ISP_BLOCK_URL_SIGNATURES)
                if isp_url_hit:
                    return PrefilterResult(
                        passed=False,
                        status=STATUS_REJECTED_PREFILTER,
                        http_status=http_status,
                        reason=f"ISP block redirect: {isp_url_hit}",
                    )
                retry_with_curl = True
            elif http_status >= 400:
                return PrefilterResult(
                    passed=False,
                    status=STATUS_REJECTED_PREFILTER,
                    http_status=http_status,
                    reason=f"HTTP {http_status}",
                )
            else:
                ct_lower = content_type.lower().strip()
                if ct_lower and not any(token in ct_lower for token in ALLOWED_CONTENT_TYPE_TOKENS):
                    return PrefilterResult(
                        passed=False,
                        status=STATUS_REJECTED_PREFILTER,
                        http_status=http_status,
                        reason=f"Unsupported content-type: {ct_lower[:80]}",
                    )

                chunks: list[bytes] = []
                total_bytes = 0
                async for chunk in response.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_HTML_BYTES - total_bytes
                    if remaining <= 0:
                        break
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        break
                    chunks.append(chunk)
                    total_bytes += len(chunk)

                raw_bytes = b"".join(chunks)
                encoding = response.encoding or "utf-8"
                html = raw_bytes.decode(encoding, errors="replace")

        if retry_with_curl:
            if curl_session is not None:
                fallback = await _fetch_with_curl_cffi(url, curl_session=curl_session)
            else:
                fallback = await _fetch_with_curl_cffi(url)
            if fallback is not None:
                fb_status, fb_url, fb_ct, fb_html = fallback
                if fb_status < 400:
                    logger.info("[CURL_CFFI BYPASS 403] %s -> HTTP %d", url, fb_status)
                return evaluate_http_response(
                    http_status=fb_status,
                    final_url=fb_url,
                    content_type=fb_ct,
                    html=fb_html,
                )
            return PrefilterResult(
                passed=False,
                status=STATUS_NEEDS_REVIEW,
                http_status=403,
                reason="HTTP 403 (perlu cek manual QA)",
            )

        return evaluate_http_response(
            http_status=http_status,
            final_url=final_url,
            content_type=content_type,
            html=html,
        )
    except httpx.TimeoutException as exc:
        return PrefilterResult(
            passed=False,
            status=STATUS_DEAD,
            http_status=None,
            reason=f"Timeout: {type(exc).__name__}",
        )
    except (httpx.TooManyRedirects, httpx.HTTPError, UnicodeError, OSError) as exc:
        return PrefilterResult(
            passed=False,
            status=STATUS_DEAD,
            http_status=None,
            reason=f"HTTP error: {type(exc).__name__}",
        )


def parse_ai_verdict(raw_text: str) -> AIVerdict:
    """Parse keluaran JSON dari DeepSeek menjadi AIVerdict tervalidasi."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("Respons AI kosong")

    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip())
    match = _JSON_OBJECT_RE.search(cleaned)
    if not match:
        raise ValueError(f"JSON objek tidak ditemukan di respons AI: {cleaned[:120]!r}")

    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON AI tidak valid: {exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError("Payload AI harus berupa objek JSON")

    if "is_illegal" not in payload or "confidence" not in payload:
        raise ValueError("Field wajib 'is_illegal' atau 'confidence' tidak ada")

    raw_illegal = payload["is_illegal"]
    if isinstance(raw_illegal, bool):
        is_illegal = raw_illegal
    elif isinstance(raw_illegal, str):
        is_illegal = raw_illegal.strip().lower() in {"true", "1", "yes", "ya"}
    elif isinstance(raw_illegal, (int, float)):
        is_illegal = bool(raw_illegal)
    else:
        raise ValueError(f"Nilai is_illegal tidak valid: {raw_illegal!r}")

    try:
        confidence = float(payload["confidence"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Nilai confidence tidak valid: {payload['confidence']!r}") from exc
    confidence = max(0.0, min(1.0, confidence))

    default_category = "other_illegal" if is_illegal else "safe"
    raw_category = payload.get("category")
    category = str(raw_category).strip().lower() if raw_category else default_category
    category = _CATEGORY_ALIASES.get(category, category)
    if not category:
        category = default_category

    raw_page_type = payload.get("page_type")
    page_type = str(raw_page_type).strip().lower() if raw_page_type else "other"
    if page_type not in VALID_PAGE_TYPES:
        page_type = "other"

    raw_targets_id = payload.get("targets_indonesia")
    if isinstance(raw_targets_id, bool):
        targets_indonesia = raw_targets_id
    elif isinstance(raw_targets_id, str):
        targets_indonesia = raw_targets_id.strip().lower() in {"true", "1", "yes", "ya"}
    elif isinstance(raw_targets_id, (int, float)):
        targets_indonesia = bool(raw_targets_id)
    else:
        targets_indonesia = False

    raw_reason = payload.get("reason") or ""
    reason = (
        _clean_text(str(raw_reason).replace('"', ""))[:200]
        or ("Terindikasi ilegal" if is_illegal else "Aman")
    )

    return AIVerdict(
        is_illegal=is_illegal,
        category=category[:50],
        confidence=confidence,
        reason=reason,
        page_type=page_type,
        targets_indonesia=targets_indonesia,
    )


def decide_status(verdict: AIVerdict) -> str:
    """Petakan hasil AIVerdict menjadi status antrean tabel urls."""
    if verdict.page_type in REJECT_PAGE_TYPES:
        return STATUS_REJECTED_AI

    if verdict.page_type == "doorway_seo":
        if verdict.is_illegal and verdict.targets_indonesia and verdict.confidence >= 0.60:
            return STATUS_NEEDS_REVIEW
        return STATUS_REJECTED_AI

    if verdict.is_illegal and verdict.confidence >= 0.85:
        if (
            verdict.category in READY_OPERATOR_CATEGORIES
            and verdict.page_type == "operator"
            and verdict.targets_indonesia
        ):
            return STATUS_READY_TO_SUBMIT

        if verdict.category in READY_DIRECT_ILLEGAL_CATEGORIES and (
            verdict.targets_indonesia or verdict.category in GLOBAL_ILLEGAL_CATEGORIES
        ):
            return STATUS_READY_TO_SUBMIT

    if verdict.is_illegal and verdict.confidence >= 0.60:
        return STATUS_NEEDS_REVIEW
    return STATUS_REJECTED_AI


def _build_user_prompt(raw_url: str, content: PageContent) -> str:
    sig = content.operator_signals or {}
    return (
        f"URL Awal: {raw_url}\n"
        f"URL Akhir: {content.final_url}\n"
        f"HTTP Status: {content.http_status}\n"
        f"Title: {content.title or '-'}\n"
        f"Meta Description: {content.meta_description or '-'}\n"
        f"Sinyal HTML: login/daftar={sig.get('has_login_or_register_form', False)}, "
        f"deposit/withdraw={sig.get('mentions_deposit_or_withdraw', False)}, "
        f"pembayaran/CS lokal={sig.get('mentions_local_payment_or_cs', False)}, "
        f"skor={sig.get('score', 0)}\n"
        f"Teks Halaman:\n{content.body_text}"
    )


async def _create_completion_text(
    client: openai.AsyncOpenAI,
    model: str,
    messages: list[dict[str, str]],
) -> str:
    try:
        response = await client.chat.completions.create(
            model=model,
            messages=messages,  # type: ignore[arg-type]
            temperature=0.0,
            max_tokens=DEEPSEEK_MAX_TOKENS,
            response_format={"type": "json_object"},
        )
    except openai.BadRequestError as exc:
        if "response_format" not in str(exc).lower():
            raise
        response = await client.chat.completions.create(
            model=model,
            messages=messages,  # type: ignore[arg-type]
            temperature=0.0,
            max_tokens=DEEPSEEK_MAX_TOKENS,
        )

    if not response.choices:
        return ""
    return response.choices[0].message.content or ""


async def classify_with_deepseek(
    client: openai.AsyncOpenAI,
    model: str,
    raw_url: str,
    content: PageContent,
    on_rate_limit: Callable[[], None] | None = None,
) -> AIVerdict:
    """Klasifikasikan konten halaman menggunakan DeepSeek Uncensored dengan backoff & retry parse."""
    messages: list[dict[str, str]] = [
        {"role": "system", "content": DEEPSEEK_SYSTEM_PROMPT},
        {"role": "user", "content": _build_user_prompt(raw_url, content)},
    ]

    def _before_sleep(retry_state: RetryCallState) -> None:
        if on_rate_limit is not None and retry_state.outcome is not None:
            exc = retry_state.outcome.exception()
            if isinstance(exc, openai.RateLimitError):
                on_rate_limit()

    async for attempt in AsyncRetrying(
        retry=retry_if_exception_type(
            (
                openai.RateLimitError,
                openai.APITimeoutError,
                openai.APIConnectionError,
                openai.InternalServerError,
            )
        ),
        wait=wait_exponential(multiplier=2, min=2, max=32),
        stop=stop_after_attempt(4),
        before_sleep=_before_sleep,
        reraise=True,
    ):
        with attempt:
            last_parse_err: ValueError | None = None
            for parse_attempt in range(1, AI_PARSE_MAX_ATTEMPTS + 1):
                raw_text = await _create_completion_text(client=client, model=model, messages=messages)
                try:
                    return parse_ai_verdict(raw_text)
                except ValueError as exc:
                    last_parse_err = exc
                    if parse_attempt < AI_PARSE_MAX_ATTEMPTS:
                        logger.warning(
                            "[AI RETRY PARSE %d/%d] %s: %s",
                            parse_attempt,
                            AI_PARSE_MAX_ATTEMPTS - 1,
                            raw_url,
                            exc,
                        )
                        await asyncio.sleep(0.5)

            assert last_parse_err is not None
            raise last_parse_err

    raise RuntimeError("Unreachable retry loop")


class JudgeWorker:
    """Worker Stage 3: ambil batch NEW via SKIP LOCKED, pre-filter, lalu nilai via DeepSeek."""

    def __init__(
        self,
        settings: Settings | None = None,
        db: Database | None = None,
    ) -> None:
        self._settings = settings or default_settings
        self._db = db or Database(self._settings)
        self._semaphore = asyncio.Semaphore(self._settings.max_concurrency)
        self._stop_event = asyncio.Event()
        self._rate_limit_until: float = 0.0

    def _trigger_rate_limit_cooldown(self) -> None:
        self._rate_limit_until = max(
            self._rate_limit_until,
            time.monotonic() + RATE_LIMIT_COOLDOWN_SECONDS,
        )

    async def process_item(
        self,
        item: dict[str, Any],
        http_client: httpx.AsyncClient,
        ai_client: openai.AsyncOpenAI,
        curl_session: Any | None = None,
    ) -> str:
        """Proses satu URL dari antrean PROCESSING menjadi verdict akhir."""
        url_id = int(item["id"])
        raw_url = str(item["raw_url"])
        normalized_url = str(item["normalized_url"])

        host = extract_domain(normalized_url)
        if is_judge_blocked_domain(host):
            reason = f"Domain blacklist: {host}"[:200]
            await self._db.update_verdict(
                url_id=url_id,
                status=STATUS_REJECTED_PREFILTER,
                http_status=None,
                ai_reason=reason,
                worker_id=self._settings.worker_id,
            )
            logger.info("[PREFILTER] %s -> %s (%s)", normalized_url, STATUS_REJECTED_PREFILTER, reason)
            return STATUS_REJECTED_PREFILTER

        async with self._semaphore:
            if curl_session is not None:
                prefilter = await fetch_and_prefilter(http_client, raw_url, curl_session=curl_session)
            else:
                prefilter = await fetch_and_prefilter(http_client, raw_url)
            if not prefilter.passed or prefilter.content is None:
                status = prefilter.status or STATUS_REJECTED_PREFILTER
                await self._db.update_verdict(
                    url_id=url_id,
                    status=status,
                    http_status=prefilter.http_status,
                    ai_reason=prefilter.reason[:200],
                    worker_id=self._settings.worker_id,
                )
                logger.info("[PREFILTER] %s -> %s (%s)", normalized_url, status, prefilter.reason)
                return status

            now = time.monotonic()
            if now < self._rate_limit_until:
                wait_secs = self._rate_limit_until - now
                logger.info("[AI COOLDOWN] Menunggu %.1fs sebelum panggil AI untuk %s", wait_secs, normalized_url)
                await asyncio.sleep(wait_secs)

            try:
                verdict = await classify_with_deepseek(
                    client=ai_client,
                    model=self._settings.deepseek_model,
                    raw_url=raw_url,
                    content=prefilter.content,
                    on_rate_limit=self._trigger_rate_limit_cooldown,
                )
            except openai.RateLimitError as exc:
                self._trigger_rate_limit_cooldown()
                logger.warning(
                    "[AI RATE LIMIT] %s (%s) -> cooldown %.0fs & kembalikan ke NEW",
                    normalized_url,
                    type(exc).__name__,
                    RATE_LIMIT_COOLDOWN_SECONDS,
                )
                await self._db.update_verdict(
                    url_id=url_id,
                    status=STATUS_NEW,
                    http_status=prefilter.http_status,
                    ai_reason=f"AI transient error: {type(exc).__name__}",
                    worker_id=None,
                )
                return STATUS_NEW
            except (
                openai.APITimeoutError,
                openai.APIConnectionError,
                openai.InternalServerError,
            ) as exc:
                logger.warning(
                    "[AI RETRY EXHAUSTED] %s (%s) -> kembalikan ke NEW",
                    normalized_url,
                    type(exc).__name__,
                )
                await self._db.update_verdict(
                    url_id=url_id,
                    status=STATUS_NEW,
                    http_status=prefilter.http_status,
                    ai_reason=f"AI transient error: {type(exc).__name__}",
                    worker_id=None,
                )
                return STATUS_NEW
            except ValueError as exc:
                logger.warning("[AI PARSE ERROR] %s: %s", normalized_url, exc)
                await self._db.update_verdict(
                    url_id=url_id,
                    status=STATUS_NEEDS_REVIEW,
                    http_status=prefilter.http_status,
                    ai_reason=f"AI output invalid: {str(exc)[:150]}",
                    worker_id=self._settings.worker_id,
                )
                return STATUS_NEEDS_REVIEW

            final_status = decide_status(verdict)
            await self._db.update_verdict(
                url_id=url_id,
                status=final_status,
                http_status=prefilter.http_status,
                ai_category=verdict.category,
                ai_confidence=verdict.confidence,
                ai_reason=verdict.reason,
                worker_id=self._settings.worker_id,
                page_type=verdict.page_type,
                targets_indonesia=verdict.targets_indonesia,
            )
            logger.info(
                "[JUDGE] %s -> %s (cat=%s type=%s id=%s conf=%.2f)",
                normalized_url,
                final_status,
                verdict.category,
                verdict.page_type,
                verdict.targets_indonesia,
                verdict.confidence,
            )
            return final_status

    async def stale_lock_recovery_loop(self) -> None:
        """Pulihkan lock PROCESSING yang macet setiap STALE_RECOVERY_INTERVAL_SECONDS."""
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
                recovered = await self._db.recover_stale_locks()
                if recovered > 0:
                    logger.warning("[RECOVERY] %d stale lock PROCESSING dikembalikan ke NEW", recovered)
            except Exception as exc:
                logger.exception("[RECOVERY ERROR] Gagal recover stale locks: %s", exc)

    async def run(self) -> None:
        """Jalankan loop utama worker judge hingga dihentikan."""
        api_key = self._settings.require_deepseek_api_key()
        await self._db.connect()

        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS),
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            max_redirects=5,
        )
        curl_session = CurlAsyncSession(impersonate="chrome") if CurlAsyncSession is not None else None
        ai_client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=self._settings.deepseek_base_url,
            timeout=30.0,
            max_retries=0,
        )
        recovery_task = asyncio.create_task(self.stale_lock_recovery_loop())
        batch_size = max(self._settings.max_concurrency * 2, 4)

        logger.info(
            "JudgeWorker aktif (worker_id=%s, max_concurrency=%d, model=%s)",
            self._settings.worker_id,
            self._settings.max_concurrency,
            self._settings.deepseek_model,
        )

        try:
            while not self._stop_event.is_set():
                try:
                    batch = await self._db.fetch_next_batch(
                        worker_id=self._settings.worker_id,
                        batch_size=batch_size,
                    )
                    if not batch:
                        await asyncio.sleep(POLL_INTERVAL_SECONDS)
                        continue

                    results = await asyncio.gather(
                        *(self.process_item(item, http_client, ai_client, curl_session=curl_session) for item in batch),
                        return_exceptions=True,
                    )
                    for item, result in zip(batch, results):
                        if isinstance(result, Exception):
                            logger.error(
                                "[ITEM ERROR] id=%s url=%s err=%s",
                                item.get("id"),
                                item.get("normalized_url"),
                                result,
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("[LOOP ERROR] Gangguan sementara di judge loop: %s", exc)
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
        finally:
            self._stop_event.set()
            recovery_task.cancel()
            await asyncio.gather(recovery_task, return_exceptions=True)
            await http_client.aclose()
            if curl_session is not None:
                await curl_session.close()
            await ai_client.close()
            await self._db.close()
            logger.info("JudgeWorker berhenti dengan rapi.")


def main() -> None:
    """Entrypoint CLI: python -m src.workers.judge."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    worker = JudgeWorker()
    try:
        asyncio.run(worker.run())
    except KeyboardInterrupt:
        logger.info("Dihentikan oleh pengguna (KeyboardInterrupt).")


if __name__ == "__main__":
    main()
