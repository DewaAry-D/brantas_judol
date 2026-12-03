"""Stage 2: Validasi dan normalisasi URL sesuai aturan panitia IMPHNEN."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

import tldextract

MAX_URL_LENGTH = 300
ALLOWED_SCHEMES = frozenset({"http", "https"})

_SCHEME_PREFIX_RE = re.compile(r"^https?://", re.IGNORECASE)
_WHITESPACE_OR_CTRL_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TLD_RE = re.compile(r"^(?:[a-z]{2,}|xn--[a-z0-9-]{2,})$")
# Offline extractor agar tidak mengakses jaringan atau menulis cache ke disk di Docker.
_TLD_EXTRACTOR = tldextract.TLDExtract(suffix_list_urls=())


def _is_ip_address(host: str) -> bool:
    """Periksa apakah host adalah alamat IPv4 atau IPv6."""
    candidate = host.strip("[]")
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        return False


def _is_valid_hostname(host: str) -> bool:
    """Validasi hostname agar bukan IP, localhost, atau format domain tidak sah."""
    if not host or len(host) > 253:
        return False

    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False

    if host.startswith(".") or host.endswith(".") or ".." in host:
        return False

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False

    if not ascii_host or len(ascii_host) > 253 or _is_ip_address(ascii_host):
        return False

    labels = ascii_host.split(".")
    if len(labels) < 2:
        return False

    if not all(_LABEL_RE.match(label) for label in labels):
        return False

    if not _TLD_RE.match(labels[-1]):
        return False

    return True


def normalize_url(raw_url: str) -> str | None:
    """Validasi dan normalisasi URL mentah sesuai aturan resmi panitia IMPHNEN.

    Aturan validasi:
    - Wajib protokol ``http://`` atau ``https://``.
    - Tanpa port, tanpa ``user:pass@``, bukan alamat IP, bukan ``localhost``.
    - Panjang maksimal 300 karakter.

    Aturan normalisasi:
    - Buang protokol dan awalan ``www.``.
    - Lowercase nama domain saja; ``path`` tetap case-sensitive.
    - Buang query (``?...``), fragment (``#...``), dan trailing slash (``/``).
    - Subdomain selain ``www.`` dipertahankan terpisah.
    """
    if not isinstance(raw_url, str):
        return None

    cleaned = raw_url.strip()
    if not cleaned or len(cleaned) > MAX_URL_LENGTH:
        return None

    if _WHITESPACE_OR_CTRL_RE.search(cleaned):
        return None

    if not _SCHEME_PREFIX_RE.match(cleaned):
        return None

    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None

    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return None

    netloc = parsed.netloc
    if not netloc:
        return None

    # Tolak kredensial (user:pass@) dan port (:8080) maupun IPv6 literal (:).
    if "@" in netloc or parsed.username is not None or parsed.password is not None:
        return None
    if ":" in netloc:
        return None

    host = netloc.lower()
    if not _is_valid_hostname(host):
        return None

    # Buang awalan 'www.' hanya jika setelahnya masih ada domain + TLD.
    if host.startswith("www.") and "." in host[4:]:
        host = host[4:]

    # Pertahankan case-sensitivity path; hapus semua trailing '/'.
    path = parsed.path.rstrip("/")

    normalized = f"{host}{path}"
    if len(normalized) > MAX_URL_LENGTH:
        return None

    return normalized


def is_valid_url(raw_url: str) -> bool:
    """Kembalikan True jika URL lolos seluruh aturan validasi panitia."""
    return normalize_url(raw_url) is not None


def extract_domain(normalized_url: str) -> str:
    """Ambil bagian host/domain dari URL yang sudah dinormalisasi."""
    return normalized_url.split("/", 1)[0]


def root_domain(host_or_url: str) -> str:
    """Ekstrak domain induk di bawah public suffix secara offline (misal a.b.1222.buzz -> 1222.buzz)."""
    if not isinstance(host_or_url, str):
        return ""
    raw = host_or_url.strip().lower()
    if not raw:
        return ""

    if "://" in raw:
        try:
            host = urlsplit(raw).netloc.lower()
        except ValueError:
            host = raw
    else:
        host = raw.split("/", 1)[0]

    host = host.split("@")[-1].split(":", 1)[0].strip(".")
    if not host:
        return ""

    extracted = _TLD_EXTRACTOR(host)
    top_domain = getattr(extracted, "top_domain_under_public_suffix", None)
    root = top_domain if top_domain is not None else extracted.registered_domain
    if root:
        return root.lower()

    if host.startswith("www.") and "." in host[4:]:
        host = host[4:]
    return host
