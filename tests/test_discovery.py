"""Unit test untuk Stage 1 Discovery Workers: certstream, dorker, dan snowball."""

from __future__ import annotations

from typing import cast

import httpx
import pytest

from src.config import Settings, load_settings
from src.db import Database
from src.domain_policy import (
    DOMAIN_BLACKLIST,
    LINKBIO_DOMAINS,
    host_matches,
    is_blacklisted_domain,
    is_gov_edu_domain,
    is_judge_blocked_domain,
    is_linkbio_domain,
)
from src.workers.certstream import (
    STRONG_KEYWORDS,
    CertstreamHeartbeatTracker,
    _ANY_KEYWORD_RE,
    clean_cert_domain,
    extract_domains_from_message,
    is_suspicious_domain,
)
from src.workers.dorker import (
    ALL_DORK_CATEGORIES,
    CYCLE_COOLDOWN_SECONDS,
    DOMAIN_BLACKLIST,
    DORK_QUERIES,
    DorkerWorker,
    build_bing_query,
    decode_bing_redirect_url,
    filter_dork_urls,
    parse_bing_html,
    resolve_dork_categories,
    search_bing,
    search_searxng,
    search_serper,
)
from src.workers.snowball import (
    MAX_LINKS_PER_DOMAIN,
    SnowballWorker,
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

    def test_minimal_any_keyword_prefilter_preserves_all_strong_keywords(self) -> None:
        for kw in STRONG_KEYWORDS:
            candidate = f"{kw}.com"
            assert _ANY_KEYWORD_RE.search(candidate) is not None, f"{kw} terlewat oleh _ANY_KEYWORD_RE"
            assert is_suspicious_domain(candidate) is True, f"{candidate} gagal lolos is_suspicious_domain"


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

    def test_domain_policy_separation_and_extended_gov_edu(self) -> None:
        for blocked in ("apkpure.com", "t.me", "lcb.org", "direct.lc.chat", "askgamblers.com", "wizardofodds.com"):
            assert is_blacklisted_domain(blocked) is True
            assert is_judge_blocked_domain(blocked) is True

        assert "heylink.me" in LINKBIO_DOMAINS
        assert is_linkbio_domain("heylink.me") is True
        assert is_linkbio_domain("bit.ly") is True
        assert is_blacklisted_domain("heylink.me") is False
        assert is_judge_blocked_domain("heylink.me") is True
        assert is_judge_blocked_domain("bit.ly") is True

        assert is_gov_edu_domain("sman1.sch.id") is True
        assert is_gov_edu_domain("example.edu") is True
        assert is_gov_edu_domain("slot88.xyz") is False

        urls = [
            "https://sman1.sch.id/slot-gacor",
            "https://desa-maju.desa.id/maxwin",
            "https://portal.gov/judol",
            "https://kampus.edu/slot",
            "https://heylink.me/slot88",
            "https://lcb.org/casinos/review",
            "https://apkpure.com/pinjol",
            "https://slot88baru.xyz/daftar",
        ]
        filtered_judol = filter_dork_urls(urls, category="judol")
        assert filtered_judol == ["https://heylink.me/slot88", "https://slot88baru.xyz/daftar"]

        filtered_deface = filter_dork_urls(urls, category="defacement")
        assert "https://sman1.sch.id/slot-gacor" in filtered_deface
        assert "https://desa-maju.desa.id/maxwin" in filtered_deface
        assert "https://kampus.edu/slot" in filtered_deface

    def test_host_matches_exact_subdomain_and_negative_partial(self) -> None:
        assert host_matches("zhihu.com", DOMAIN_BLACKLIST) is True
        assert host_matches("sub.zhihu.com", DOMAIN_BLACKLIST) is True
        assert host_matches("a.b.support.microsoft.com", DOMAIN_BLACKLIST) is True
        assert host_matches("shop.shopee.co.id", DOMAIN_BLACKLIST) is True
        assert host_matches("evilzhihu.com", DOMAIN_BLACKLIST) is False
        assert host_matches("notmicrosoft.com", DOMAIN_BLACKLIST) is False
        assert host_matches("", DOMAIN_BLACKLIST) is False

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
        direct_meta, _ = extract_outbound_links(html, base_url="https://asal.xyz/")
        assert "https://mirror1.xyz/" in direct_meta
        assert "https://mirror2.top/" in direct_meta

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

    def test_snowball_caps_per_root_domain_and_skips_sibling_subdomains(self) -> None:
        html = """
        <html><body>
            <a href="https://b.1222.buzz/page1">Sibling</a>
            <a href="https://x.otherdoorway.buzz/p1">Other 1</a>
            <a href="https://y.otherdoorway.buzz/p2">Other 2</a>
            <a href="https://z.otherdoorway.buzz/p3">Other 3</a>
            <a href="https://lcb.org/review">Review</a>
            <a href="https://heylink.me/operator88">Bio</a>
        </body></html>
        """
        direct, linkbio = extract_outbound_links(html, base_url="https://a.1222.buzz/")
        assert all("1222.buzz" not in u for u in direct)
        assert all("lcb.org" not in u for u in direct)
        other_links = [u for u in direct if "otherdoorway.buzz" in u]
        assert len(other_links) == MAX_LINKS_PER_DOMAIN
        assert linkbio == ["https://heylink.me/operator88"]

    @pytest.mark.asyncio
    async def test_snowball_process_item_forwards_incremented_depth(self) -> None:
        recorded_inserts: list[tuple[list[str], str, int]] = []

        class FakeDB:
            async def insert_urls(
                self,
                raw_urls: list[str],
                source: str,
                snowball_depth: int = 0,
                max_per_root: int = 5,
            ) -> int:
                recorded_inserts.append((list(raw_urls), source, snowball_depth))
                return len(raw_urls)

            async def mark_snowball_done(self, _url_id: int) -> None:
                return None

            async def reset_snowball_status(self, _url_id: int) -> None:
                return None

        def handler(request: httpx.Request) -> httpx.Response:
            if "induk88.xyz" in str(request.url):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html"},
                    text="<html><body><a href='https://mirror88.vip/daftar'>Daftar</a></body></html>",
                )
            return httpx.Response(404)

        fake_settings = Settings(
            database_url="postgresql://user:pass@localhost/db",
            db_pool_min=1,
            db_pool_max=2,
            deepseek_api_key="dummy",
            deepseek_base_url="http://localhost:20128/v1",
            deepseek_model="dummy-model",
            worker_id="laptop-2",
            max_concurrency=2,
            stale_lock_minutes=5,
            dork_category="pinjol",
            dork_engine="bing",
            dork_delay_seconds=5.0,
        )
        worker = SnowballWorker(settings=fake_settings, db=cast(Database, FakeDB()))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await worker.process_item(
                {
                    "id": 10,
                    "raw_url": "https://induk88.xyz/",
                    "normalized_url": "induk88.xyz",
                    "snowball_depth": 1,
                },
                client,
            )

        assert recorded_inserts == [
            (["https://mirror88.vip/"], "snowball", 2),
            ([], "linkbio", 2),
        ]


class TestDorkerRotation:
    """Uji konfigurasi DORK_CATEGORY=all dan rotasi 4 kategori pada 1 proses DorkerWorker."""

    def test_load_settings_accepts_all_and_rejects_invalid(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        empty_env = tmp_path / ".env"
        empty_env.write_text("", encoding="utf-8")

        monkeypatch.setenv("DORK_CATEGORY", "all")
        loaded = load_settings(env_file=str(empty_env), override=False)
        assert loaded.dork_category == "all"

        monkeypatch.setenv("DORK_CATEGORY", "invalid_cat")
        with pytest.raises(ValueError, match="DORK_CATEGORY tidak valid"):
            load_settings(env_file=str(empty_env), override=False)

    def test_resolve_dork_categories(self) -> None:
        assert resolve_dork_categories("all") == ALL_DORK_CATEGORIES
        assert resolve_dork_categories("pinjol") == ("pinjol",)
        assert resolve_dork_categories("tidak_ada") == ("judol",)

    @pytest.mark.asyncio
    async def test_dorker_worker_rotates_all_categories(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import src.workers.dorker as dorker_mod

        class FakeDB:
            def __init__(self) -> None:
                self.connected = False
                self.closed = False
                self.inserted_batches: list[list[tuple[str, str]]] = []

            async def connect(self) -> None:
                self.connected = True

            async def close(self) -> None:
                self.closed = True

            async def insert_urls(self, urls: list[tuple[str, str]], source: str = "dork") -> int:
                assert source == "dork"
                self.inserted_batches.append(urls)
                return len(urls)

        seen_categories: list[str] = []
        seen_queries: list[str] = []

        # Batasi query tiap kategori agar test berjalan cepat.
        sample_queries = {cat: [f"q-{cat}"] for cat in ALL_DORK_CATEGORIES}
        monkeypatch.setattr(dorker_mod, "DORK_QUERIES", sample_queries)

        async def fake_search_query(**kwargs) -> list[str]:
            seen_queries.append(kwargs["query"])
            return ["https://contoh-situs.xyz/promo"]

        def fake_filter_dork_urls(urls: list[str], category: str) -> list[tuple[str, str]]:
            seen_categories.append(category)
            return [(f"contoh-{category}.xyz", f"https://contoh-{category}.xyz")]

        monkeypatch.setattr(dorker_mod, "search_query", fake_search_query)
        monkeypatch.setattr(dorker_mod, "filter_dork_urls", fake_filter_dork_urls)

        fake_settings = Settings(
            database_url="postgresql://user:pass@localhost/db",
            db_pool_min=1,
            db_pool_max=2,
            deepseek_api_key="dummy",
            deepseek_base_url="http://localhost:20128/v1",
            deepseek_model="dummy-model",
            worker_id="laptop-4",
            max_concurrency=3,
            stale_lock_minutes=5,
            dork_category="all",
            dork_engine="bing",
            dork_delay_seconds=0.5,
        )
        fake_db = FakeDB()
        worker = DorkerWorker(settings=fake_settings, db=cast(Database, fake_db))

        async def fake_sleep(seconds: float) -> None:
            # Hentikan loop begitu masuk cooldown akhir siklus pertama.
            if seconds == CYCLE_COOLDOWN_SECONDS:
                worker._stop_event.set()

        monkeypatch.setattr(dorker_mod.asyncio, "sleep", fake_sleep)

        await worker.run()

        assert fake_db.connected is True
        assert fake_db.closed is True
        assert seen_categories == list(ALL_DORK_CATEGORIES)
        assert seen_queries == [f"q-{cat}" for cat in ALL_DORK_CATEGORIES]
        assert len(fake_db.inserted_batches) == 4
