"""Unit test untuk Stage 1 Discovery Workers: certstream, dorker, dan snowball."""

from __future__ import annotations

import httpx
import pytest

from src.workers.certstream import (
    CertstreamHeartbeatTracker,
    clean_cert_domain,
    extract_domains_from_message,
    is_suspicious_domain,
)
from src.workers.dorker import (
    CYCLE_COOLDOWN_SECONDS,
    DOMAIN_BLACKLIST,
    DORK_QUERIES,
    build_bing_query,
    decode_bing_redirect_url,
    filter_dork_urls,
    parse_bing_html,
    search_bing,
    search_searxng,
    search_serper,
)
from src.workers.snowball import (
    MAX_LINKS_PER_DOMAIN,
    collapse_common_gambling_path,
    extract_js_redirect_urls,
    extract_meta_refresh_url,
    extract_outbound_links,
    extract_redirect_urls,
    is_linkbio_or_shortener,
)


class TestCertstreamFilter:
    """Uji pembersihan sertifikat CT Logs dan filter domain mencurigakan."""

    def test_clean_cert_domain_strips_wildcard_and_rejects_infra(self) -> None:
        assert clean_cert_domain("*.SlotGacor88.xyz") == "slotgacor88.xyz"
        assert clean_cert_domain("cpanel.slot88.xyz") is None
        assert clean_cert_domain("d123.cloudfront.net") is None
        assert clean_cert_domain("invalid-host") is None

    @pytest.mark.parametrize(
        "domain",
        [
            "slotgacor88.com",
            "*.linkalternatif-zeus.com",
            "toto88.xyz",
            "pinjolcepat.top",
            "danakaget-klaim.site",
            "maxwin-zeus.com",
            "bri-kupon.xyz",
            "undian-bca.top",
            "mandiri-poin.sbs",
        ],
    )
    def test_suspicious_domains_matched(self, domain: str) -> None:
        assert is_suspicious_domain(domain) is True

    @pytest.mark.parametrize(
        "domain",
        [
            "blog.tokobudi.id",
            "portal-berita.com",
            "slot-machine-history.org",
            "mail.maxwin88.xyz",
            "app.github.io",
            "ib.bri.co.id",
            "slotgacor88.cn",
            "toto88.ru",
            "pinjolcepat.jp",
        ],
    )
    def test_benign_or_infra_domains_rejected(self, domain: str) -> None:
        assert is_suspicious_domain(domain) is False

    def test_certstream_heartbeat_tracker(self) -> None:
        tracker = CertstreamHeartbeatTracker(interval=2000)
        for _ in range(1999):
            assert tracker.record(0) is None
        msg = tracker.record(3)
        assert msg is not None
        assert "2000 sertifikat" in msg
        assert "3 domain" in msg

    def test_extract_domains_from_message(self) -> None:
        message = {
            "message_type": "certificate_update",
            "data": {
                "leaf_cert": {
                    "all_domains": [
                        "*.slotgacor88.xyz",
                        "slotgacor88.xyz",
                        "cpanel.slotgacor88.xyz",
                        "tokobudi.id",
                    ]
                }
            },
        }
        urls = extract_domains_from_message(message)
        assert urls == ["https://slotgacor88.xyz"]

    def test_extract_domains_from_dns_entries_message(self) -> None:
        message = {
            "message_type": "dns_entries",
            "data": [
                "*.maxwin777.xyz",
                "maxwin777.xyz",
                "slotgacor88.cn",
                "cpanel.slot88.xyz",
                "tokobudi.id",
            ],
        }
        urls = extract_domains_from_message(message)
        assert urls == ["https://maxwin777.xyz"]


class TestDorkerHelpers:
    """Uji kamus dork, penyaringan noise, decoder Bing, dan validasi config adapter."""

    def test_all_four_categories_have_queries(self) -> None:
        assert CYCLE_COOLDOWN_SECONDS >= 600.0
        for category in ("judol", "pinjol", "phishing", "defacement"):
            assert category in DORK_QUERIES
            assert len(DORK_QUERIES[category]) >= 25

    def test_filter_dork_urls_removes_blacklist_and_subdomains(self) -> None:
        raw = [
            "https://www.detik.com/news/judol",
            "https://www.komdigi.go.id/berita",
            "https://www.zhihu.com/question/123",
            "https://sub.zhihu.com/topic/456",
            "https://support.microsoft.com/en-us/topic",
            "https://www.calculator.com/math",
            "https://www.shopee.co.id/promo",
            "https://www.yahoo.co.jp/news",
            "https://heylink.me/slotgacor88/",
            "https://slot88vip.xyz/daftar?ref=1",
            "http://localhost/test",
            "https://pemda.go.id/slot-gacor/",
        ]
        filtered_judol = filter_dork_urls(raw, category="judol")
        assert "https://heylink.me/slotgacor88/" in filtered_judol
        assert "https://slot88vip.xyz/daftar?ref=1" in filtered_judol
        for bad in ("detik.com", "komdigi.go.id", "zhihu.com", "microsoft.com", "calculator.com", "shopee.co.id", "yahoo.co.jp"):
            assert all(bad not in u for u in filtered_judol)
        assert "zhihu.com" in DOMAIN_BLACKLIST

        filtered_deface = filter_dork_urls(raw, category="defacement")
        assert "https://pemda.go.id/slot-gacor/" in filtered_deface

    @pytest.mark.asyncio
    async def test_bing_pagination_and_negative_operators(self) -> None:
        assert "-site:zhihu.com" in build_bing_query('"slot gacor"')
        assert "-site:microsoft.com" in build_bing_query('"slot gacor"')

        captured_params: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_params.update(dict(request.url.params))
            return httpx.Response(
                200,
                text="<li class='b_algo'><h2><a href='https://slot77.xyz/'>Slot77</a></h2></li>",
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            urls = await search_bing(client, '"slot gacor"', max_results=20, first=11)

        assert urls == ["https://slot77.xyz/"]
        assert captured_params["first"] == "11"
        assert captured_params["mkt"] == "id-ID"
        assert captured_params["cc"] == "ID"
        assert captured_params["setlang"] == "id"
        assert "-site:zhihu.com" in captured_params["q"]

    def test_dork_queries_use_dotted_tlds_and_filter_extensions_and_gov(self) -> None:
        for cat, queries in DORK_QUERIES.items():
            for q in queries:
                for bare in ("site:xyz ", "site:top ", "site:vip ", "site:sbs ", "site:cfd ", "site:online "):
                    assert bare not in q, f"Query tanpa titik ditemukan di {cat}: {q}"

        raw = [
            "https://slot88.xyz/daftar",
            "https://contoh.xyz/panduan.pdf",
            "https://contoh.xyz/file.docx",
            "https://contoh.xyz/arsip.zip",
            "https://www.baidu.com/s?wd=slot",
            "https://apkpure.net/pinjol/com.app",
            "https://www.hukumonline.com/berita/pinjol",
            "https://pemda.go.id/slot-gacor/",
            "https://kampus.ac.id/maxwin/",
        ]
        filtered_pinjol = filter_dork_urls(raw, category="pinjol")
        assert filtered_pinjol == ["https://slot88.xyz/daftar"]

        filtered_deface = filter_dork_urls(raw, category="defacement")
        assert "https://pemda.go.id/slot-gacor/" in filtered_deface
        assert "https://kampus.ac.id/maxwin/" in filtered_deface

    def test_decode_bing_redirect_and_parse_html(self) -> None:
        bing_href = "https://www.bing.com/ck/a?!&&p=123&u=a1aHR0cHM6Ly9zbG90ODgueHl6L2RhZnRhcg&ntb=1"
        assert decode_bing_redirect_url(bing_href) == "https://slot88.xyz/daftar"
        assert decode_bing_redirect_url("https://plain.xyz/") == "https://plain.xyz/"

        html = (
            "<html><body><ol id='b_results'>"
            f"<li class='b_algo'><h2><a href='{bing_href}'>Slot88</a></h2></li>"
            "<li class='b_algo'><h2><a href='https://togel99.top/'>Togel99</a></h2></li>"
            "</ol></body></html>"
        )
        assert parse_bing_html(html) == [
            "https://slot88.xyz/daftar",
            "https://togel99.top/",
        ]

    @pytest.mark.asyncio
    async def test_missing_optional_engine_config_raises(self) -> None:
        async with httpx.AsyncClient() as client:
            with pytest.raises(ValueError):
                await search_searxng(client, "", "slot gacor")
            with pytest.raises(ValueError):
                await search_serper(client, "", "slot gacor")


class TestSnowballHelpers:
    """Uji ekstraksi link keluar, collapse path spam, meta-refresh, dan link-in-bio."""

    def test_is_linkbio_or_shortener(self) -> None:
        assert is_linkbio_or_shortener("https://heylink.me/SlotGacor") is True
        assert is_linkbio_or_shortener("https://s.id/slot88") is True
        assert is_linkbio_or_shortener("https://slot88.xyz/daftar") is False

    def test_collapse_common_gambling_path_preserves_defacement_and_linkbio(self) -> None:
        assert collapse_common_gambling_path("https://slot88.xyz/login") == "https://slot88.xyz/"
        assert collapse_common_gambling_path("https://slot88.xyz/Daftar/") == "https://slot88.xyz/"
        assert collapse_common_gambling_path("https://univ.ac.id/login") == "https://univ.ac.id/login"
        assert collapse_common_gambling_path("https://heylink.me/daftar") == "https://heylink.me/daftar"

    def test_extract_meta_refresh_and_js_redirect(self) -> None:
        html = (
            "<html><head>"
            "<meta http-equiv='refresh' content='0;url=https://mirror1.xyz/daftar'>"
            "</head><body>"
            "<script>window.location.href = 'https://mirror2.top/masuk';</script>"
            "</body></html>"
        )
        assert extract_meta_refresh_url(html, "https://asal.xyz/") == "https://mirror1.xyz/daftar"
        assert extract_js_redirect_urls(html, "https://asal.xyz/") == ["https://mirror2.top/masuk"]

    def test_extract_outbound_links_separates_direct_and_linkbio(self) -> None:
        html = """
        <html><body>
            <a href="/promo">Internal Promo</a>
            <a href="https://mirror-slot88.xyz/daftar">Link Alternatif 1</a>
            <a href="https://heylink.me/bosslot88">Link Resmi</a>
            <a href="https://instagram.com/slot88">IG</a>
            <a href="https://cdn.example.com/banner.png">Banner</a>
            <footer><a href="https://cadangan.vip/login">Mirror VIP</a></footer>
        </body></html>
        """
        direct, linkbio = extract_outbound_links(html, base_url="https://induk.xyz/")
        assert "https://mirror-slot88.xyz/" in direct
        assert "https://cadangan.vip/" in direct
        assert all("induk.xyz" not in u and "instagram.com" not in u and ".png" not in u for u in direct)
        assert linkbio == ["https://heylink.me/bosslot88"]

    def test_max_links_per_domain_capped_and_redirect_harvesting(self) -> None:
        assert MAX_LINKS_PER_DOMAIN == 2
        html = """
        <html><body>
            <a href="https://rebahinxxi3.mom/film-1">Film 1</a>
            <a href="https://rebahinxxi3.mom/film-2">Film 2</a>
            <a href="https://rebahinxxi3.mom/film-3">Film 3</a>
            <a href="https://rebahinxxi3.mom/film-4">Film 4</a>
            <a href="https://mirror-baru.vip/daftar">Mirror</a>
        </body></html>
        """
        direct, _ = extract_outbound_links(html, base_url="https://induk.xyz/")
        rebahin_links = [u for u in direct if "rebahinxxi3.mom" in u]
        assert len(rebahin_links) == 2
        assert "https://mirror-baru.vip/" in direct

        chain = [
            "https://induk.xyz/",
            "https://mirror-redirect.sbs/login",
            "https://lamanlabuh.aduankonten.id/?site=x",
            "https://sedoparking.com/park",
            "https://www.zhihu.com/question/1",
        ]
        harvested = extract_redirect_urls(chain, source_domain="induk.xyz")
        assert harvested == ["https://mirror-redirect.sbs/"]
