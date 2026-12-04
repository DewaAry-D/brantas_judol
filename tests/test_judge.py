"""Unit test untuk Pre-Filter, ekstraksi konten, parsing JSON AI, dan penentuan status Judge."""

from __future__ import annotations

import pytest

from src.db import (
    STATUS_DEAD,
    STATUS_NEEDS_REVIEW,
    STATUS_READY_TO_SUBMIT,
    STATUS_REJECTED_AI,
    STATUS_REJECTED_PREFILTER,
)
from src.workers import judge as judge_module
from src.workers.judge import (
    DEEPSEEK_MAX_TOKENS,
    DEEPSEEK_SYSTEM_PROMPT,
    MAX_BODY_CHARS,
    AIVerdict,
    PageContent,
    classify_with_deepseek,
    decide_status,
    evaluate_http_response,
    extract_operator_signals,
    extract_page_content,
    fetch_and_prefilter,
    parse_ai_verdict,
)


class TestPrefilterAndExtraction:
    """Uji Pre-Filter deterministik dan ekstraksi teks bersih."""

    @pytest.mark.parametrize("status_code", [404, 410, 500, 502, 503])
    def test_dead_http_status_rejected(self, status_code: int) -> None:
        result = evaluate_http_response(
            http_status=status_code,
            final_url="https://example.xyz/",
            content_type="text/html",
            html="<html><body>Not Found</body></html>",
        )
        assert result.passed is False
        assert result.status == STATUS_DEAD
        assert result.http_status == status_code

    def test_http_403_routes_to_needs_review(self) -> None:
        result = evaluate_http_response(
            http_status=403,
            final_url="https://example.xyz/",
            content_type="text/html",
            html="<html><body>Forbidden</body></html>",
        )
        assert result.passed is False
        assert result.status == STATUS_NEEDS_REVIEW

    @pytest.mark.asyncio
    async def test_fetch_http_403_uses_curl_cffi_fallback_and_bypasses(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import httpx

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, headers={"content-type": "text/html"}, text="Just a moment...")

        async def fake_curl_cffi(_url: str) -> tuple[int, str, str, str]:
            return (
                200,
                "https://slot88.xyz/",
                "text/html",
                "<html><head><title>Slot88</title></head><body>Daftar slot gacor maxwin deposit pulsa sekarang!</body></html>",
            )

        monkeypatch.setattr(judge_module, "_fetch_with_curl_cffi", fake_curl_cffi)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await fetch_and_prefilter(client, "https://slot88.xyz/")

        assert result.passed is True
        assert result.http_status == 200
        assert result.content is not None
        assert "Slot88" in result.content.title

    @pytest.mark.asyncio
    async def test_fetch_http_403_still_blocked_goes_needs_review(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import httpx

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, headers={"content-type": "text/html"}, text="Forbidden")

        async def fake_curl_cffi(_url: str) -> tuple[int, str, str, str]:
            return (403, "https://target-cf.xyz/", "text/html", "Forbidden")

        monkeypatch.setattr(judge_module, "_fetch_with_curl_cffi", fake_curl_cffi)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await fetch_and_prefilter(client, "https://target-cf.xyz/")

        assert result.passed is False
        assert result.status == STATUS_NEEDS_REVIEW
        assert result.http_status == 403

    @pytest.mark.parametrize("content_type", ["application/pdf", "image/png", "application/octet-stream"])
    def test_non_html_content_type_rejected(self, content_type: str) -> None:
        result = evaluate_http_response(
            http_status=200,
            final_url="https://example.xyz/file",
            content_type=content_type,
            html="binary content",
        )
        assert result.passed is False
        assert result.status == STATUS_REJECTED_PREFILTER

    def test_isp_block_redirect_url_rejected(self) -> None:
        result = evaluate_http_response(
            http_status=200,
            final_url="https://lamanlabuh.aduankonten.id/?site=judol.xyz",
            content_type="text/html; charset=utf-8",
            html="<html><body>Halaman informasi pemblokiran situs web</body></html>",
        )
        assert result.passed is False
        assert result.status == STATUS_REJECTED_PREFILTER

    def test_isp_block_body_text_rejected(self) -> None:
        result = evaluate_http_response(
            http_status=200,
            final_url="https://judol123.xyz/",
            content_type="text/html",
            html=(
                "<html><head><title>Internet Positif</title></head>"
                "<body><h1>Situs Diblokir</h1><p>Akses ke situs ini diblokir oleh TrustPositif.</p></body></html>"
            ),
        )
        assert result.passed is False
        assert result.status == STATUS_REJECTED_PREFILTER

    @pytest.mark.parametrize(
        ("final_url", "html"),
        [
            ("https://sedoparking.com/search/registrar.php", "<html><body>Domain parking page here</body></html>"),
            ("https://dan.com/buy-domain/slot123.xyz", "<html><body>Buy domain safely</body></html>"),
            (
                "https://slot123.xyz/",
                "<html><head><title>slot123.xyz</title></head><body>This domain is for sale at GoDaddy!</body></html>",
            ),
        ],
    )
    def test_parked_domain_rejected(self, final_url: str, html: str) -> None:
        result = evaluate_http_response(
            http_status=200,
            final_url=final_url,
            content_type="text/html",
            html=html,
        )
        assert result.passed is False
        assert result.status == STATUS_REJECTED_PREFILTER

    def test_empty_or_tiny_html_rejected(self) -> None:
        result = evaluate_http_response(
            http_status=200,
            final_url="https://empty.xyz/",
            content_type="text/html",
            html="<html><body>Hi</body></html>",
        )
        assert result.passed is False
        assert result.status == STATUS_REJECTED_PREFILTER

    def test_legitimate_news_mentioning_kominfo_passes_prefilter(self) -> None:
        html = (
            "<html><head><title>Berita Teknologi Hari Ini</title>"
            "<meta name='description' content='Liputan kebijakan digital nasional'></head>"
            "<body><article>Kementerian Kominfo menggelar seminar keamanan siber bersama komunitas developer.</article></body></html>"
        )
        result = evaluate_http_response(
            http_status=200,
            final_url="https://beritatech.id/kominfo-seminar",
            content_type="text/html",
            html=html,
        )
        assert result.passed is True
        assert result.content is not None
        assert result.content.title == "Berita Teknologi Hari Ini"

    def test_active_gambling_site_passes_and_truncates_cleanly(self) -> None:
        long_text = "Slot Gacor Maxwin RTP Live Deposit Pulsa " * 120
        html = (
            "<html><head><title>SlotGacor88 - Situs Resmi</title>"
            "<meta name='description' content='Daftar slot gacor terpercaya'>"
            "<style>.hidden{display:none;}</style></head>"
            f"<body><script>console.log('secret')</script><main>{long_text}</main></body></html>"
        )
        result = evaluate_http_response(
            http_status=200,
            final_url="https://slotgacor88.xyz/",
            content_type="text/html; charset=utf-8",
            html=html,
        )
        assert result.passed is True
        assert result.content is not None
        assert "console.log" not in result.content.body_text
        assert "display:none" not in result.content.body_text
        assert len(result.content.body_text) <= MAX_BODY_CHARS

    def test_extract_page_content_og_description_fallback(self) -> None:
        html = (
            "<html><head><title>Pinjol Cepat</title>"
            "<meta property='og:description' content='Pinjaman langsung cair tanpa KTP'></head>"
            "<body><p>Ajukan pinjaman uang tunai hanya 5 menit cair ke rekening.</p></body></html>"
        )
        content = extract_page_content(html, final_url="https://pinjolcepat.top/", http_status=200)
        assert content.title == "Pinjol Cepat"
        assert content.meta_description == "Pinjaman langsung cair tanpa KTP"

    def test_extract_operator_signals_detects_operator_and_ignores_script_noise(self) -> None:
        operator_html = (
            "<html><body><form action='/login'><input type='password' name='pw'>"
            "<button>Daftar</button></form>"
            "<p>Minimal deposit 10rb via QRIS dan DANA.</p></body></html>"
        )
        op_content = extract_page_content(operator_html, final_url="https://slot88.xyz/", http_status=200)
        assert op_content.operator_signals is not None
        assert op_content.operator_signals["has_login_or_register_form"] is True
        assert op_content.operator_signals["mentions_deposit_or_withdraw"] is True
        assert op_content.operator_signals["mentions_local_payment_or_cs"] is True
        assert op_content.operator_signals["score"] == 3

        noisy_article_html = (
            "<html><body><script>var a = 'login deposit qris dana';</script>"
            "<style>.login-btn{color:red;}</style>"
            "<article>Panduan berita sejarah permainan meja klasik.</article></body></html>"
        )
        art_content = extract_page_content(noisy_article_html, final_url="https://artikel.xyz/", http_status=200)
        assert art_content.operator_signals == {
            "has_login_or_register_form": False,
            "mentions_deposit_or_withdraw": False,
            "mentions_local_payment_or_cs": False,
            "score": 0,
        }
        # Uji pemanggilan langsung tanpa visible_text
        direct_signals = extract_operator_signals(noisy_article_html)
        assert direct_signals["score"] == 0


class TestAIVerdictParsingAndDecision:
    """Uji parsing JSON DeepSeek dan pemetaan threshold status."""

    def test_parse_plain_json_with_new_fields_and_defaults(self) -> None:
        raw = (
            '{"is_illegal": true, "category": "judol", "page_type": "operator", '
            '"targets_indonesia": true, "confidence": 0.96, '
            '"reason": "Menawarkan slot gacor dan deposit pulsa"}'
        )
        verdict = parse_ai_verdict(raw)
        assert verdict.is_illegal is True
        assert verdict.category == "judol"
        assert verdict.page_type == "operator"
        assert verdict.targets_indonesia is True
        assert verdict.confidence == pytest.approx(0.96)
        assert "slot gacor" in verdict.reason

        legacy = parse_ai_verdict('{"is_illegal": true, "category": "judol", "confidence": 0.90, "reason": "legacy"}')
        assert legacy.page_type == "other"
        assert legacy.targets_indonesia is False

    @pytest.mark.parametrize(
        ("raw_category", "expected_category"),
        [
            ("porn", "pornografi"),
            ("pornography", "pornografi"),
            ("adult", "pornografi"),
            ("nsfw", "pornografi"),
            ("bokep", "pornografi"),
            ("illegal", "other_illegal"),
            ("ilegal", "other_illegal"),
            ("lainnya", "other_illegal"),
            ("malware", "other_illegal"),
            ("narkoba", "other_illegal"),
        ],
    )
    def test_parse_ai_verdict_normalizes_category_aliases(
        self,
        raw_category: str,
        expected_category: str,
    ) -> None:
        raw = f'{{"is_illegal": true, "category": "{raw_category}", "page_type": "other", "targets_indonesia": true, "confidence": 0.92, "reason": "test"}}'
        verdict = parse_ai_verdict(raw)
        assert verdict.category == expected_category

    def test_parse_json_with_markdown_fence(self) -> None:
        raw = """```json
        {"is_illegal": false, "category": "safe", "confidence": 0.91, "reason": "Portal berita umum"}
        ```"""
        verdict = parse_ai_verdict(raw)
        assert verdict.is_illegal is False
        assert verdict.category == "safe"
        assert verdict.confidence == pytest.approx(0.91)

    def test_confidence_clamped_to_unit_interval(self) -> None:
        high = parse_ai_verdict('{"is_illegal": true, "category": "pinjol", "confidence": 1.5, "reason": "x"}')
        low = parse_ai_verdict('{"is_illegal": false, "category": "safe", "confidence": -0.2, "reason": "y"}')
        assert high.confidence == 1.0
        assert low.confidence == 0.0

    @pytest.mark.parametrize("raw", ["", "bukan json", '{"category": "judol"}', "{invalid json}"])
    def test_invalid_ai_output_raises(self, raw: str) -> None:
        with pytest.raises(ValueError):
            parse_ai_verdict(raw)

    @pytest.mark.parametrize(
        ("is_illegal", "category", "page_type", "targets_indonesia", "confidence", "expected_status"),
        [
            # Operator target Indonesia untuk 3 kategori utama -> READY
            (True, "judol", "operator", True, 0.96, STATUS_READY_TO_SUBMIT),
            (True, "pinjol", "operator", True, 0.85, STATUS_READY_TO_SUBMIT),
            (True, "phishing", "operator", True, 0.90, STATUS_READY_TO_SUBMIT),
            # Kategori ilegal langsung (defacement, scam, pornografi, other_illegal) -> READY
            (True, "defacement", "other", True, 0.92, STATUS_READY_TO_SUBMIT),
            (True, "scam", "other", True, 0.88, STATUS_READY_TO_SUBMIT),
            (True, "scam", "operator", True, 0.95, STATUS_READY_TO_SUBMIT),
            (True, "other_illegal", "other", True, 0.88, STATUS_READY_TO_SUBMIT),
            (True, "pornografi", "other", True, 0.92, STATUS_READY_TO_SUBMIT),
            (True, "pornografi", "other", False, 0.92, STATUS_READY_TO_SUBMIT),
            # Doorway Indonesia -> NEEDS_REVIEW; doorway asing -> REJECTED_AI
            (True, "judol", "doorway_seo", True, 0.90, STATUS_NEEDS_REVIEW),
            (True, "judol", "doorway_seo", True, 0.65, STATUS_NEEDS_REVIEW),
            (True, "judol", "doorway_seo", False, 0.99, STATUS_REJECTED_AI),
            # Review/afiliasi dan demo/token -> REJECTED_AI walau confidence tinggi
            (True, "judol", "review_affiliate", True, 0.99, STATUS_REJECTED_AI),
            (True, "judol", "demo", True, 0.99, STATUS_REJECTED_AI),
            # Kategori non-global tanpa target Indonesia -> NEEDS_REVIEW
            (True, "scam", "other", False, 0.95, STATUS_NEEDS_REVIEW),
            (True, "other_illegal", "other", False, 0.95, STATUS_NEEDS_REVIEW),
            (True, "judol", "operator", False, 0.95, STATUS_NEEDS_REVIEW),
            # Threshold confidence & safe
            (True, "judol", "operator", True, 0.84, STATUS_NEEDS_REVIEW),
            (True, "judol", "operator", True, 0.60, STATUS_NEEDS_REVIEW),
            (True, "judol", "operator", True, 0.59, STATUS_REJECTED_AI),
            (False, "safe", "other", False, 0.99, STATUS_REJECTED_AI),
            (False, "safe", "operator", True, 0.85, STATUS_REJECTED_AI),
        ],
    )
    def test_decide_status_thresholds(
        self,
        is_illegal: bool,
        category: str,
        page_type: str,
        targets_indonesia: bool,
        confidence: float,
        expected_status: str,
    ) -> None:
        verdict = AIVerdict(
            is_illegal=is_illegal,
            category=category,
            confidence=confidence,
            reason="test",
            page_type=page_type,
            targets_indonesia=targets_indonesia,
        )
        assert decide_status(verdict) == expected_status

    def test_prompt_and_token_budget_updated(self) -> None:
        assert DEEPSEEK_MAX_TOKENS >= 500
        assert MAX_BODY_CHARS >= 3000
        lowered = DEEPSEEK_SYSTEM_PROMPT.lower()
        assert "dewasa" in lowered
        assert "12 kata" in lowered
        assert "page_type" in lowered
        assert "targets_indonesia" in lowered
        assert "defacement" in lowered
        assert "pornografi" in lowered
        assert "other_illegal" in lowered

    @pytest.mark.asyncio
    async def test_classify_retries_empty_and_broken_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        responses = iter(
            [
                "",
                '{"is_illegal": true, "category": "judol", "reason": "terpotong',
                '{"is_illegal": true, "category": "judol", "confidence": 0.94, "reason": "Menawarkan slot gacor deposit pulsa"}',
            ]
        )
        calls = 0

        async def fake_create(**_kwargs: object) -> object:
            nonlocal calls
            calls += 1
            text = next(responses)

            class Msg:
                content = text

            class Choice:
                message = Msg()

            class Resp:
                choices = [Choice()]

            return Resp()

        class FakeCompletions:
            create = staticmethod(fake_create)

        class FakeChat:
            completions = FakeCompletions()

        class FakeClient:
            chat = FakeChat()

        async def no_sleep(_sec: float) -> None:
            return None

        monkeypatch.setattr(judge_module.asyncio, "sleep", no_sleep)
        content = PageContent(
            final_url="https://222iindo.com/",
            http_status=200,
            title="222iindo Slot",
            meta_description="Slot gacor",
            body_text="Daftar slot gacor deposit pulsa dan RTP live",
        )
        verdict = await classify_with_deepseek(FakeClient(), "deepseek-flash", "https://222iindo.com/", content)  # type: ignore[arg-type]
        assert calls == 3
        assert verdict.is_illegal is True
        assert verdict.category == "judol"
        assert verdict.confidence == pytest.approx(0.94)

    @pytest.mark.asyncio
    async def test_classify_raises_after_three_invalid_outputs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def always_empty(**_kwargs: object) -> object:
            class Msg:
                content = ""

            class Choice:
                message = Msg()

            class Resp:
                choices = [Choice()]

            return Resp()

        class FakeCompletions:
            create = staticmethod(always_empty)

        class FakeChat:
            completions = FakeCompletions()

        class FakeClient:
            chat = FakeChat()

        async def no_sleep(_sec: float) -> None:
            return None

        monkeypatch.setattr(judge_module.asyncio, "sleep", no_sleep)
        content = PageContent(
            final_url="https://broken.xyz/",
            http_status=200,
            title="Test",
            meta_description="",
            body_text="Konten uji halaman slot gacor.",
        )
        with pytest.raises(ValueError):
            await classify_with_deepseek(FakeClient(), "deepseek-flash", "https://broken.xyz/", content)  # type: ignore[arg-type]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("raw_url", "norm_url", "expected_host"),
        [
            ("https://www.zhihu.com/question/1", "zhihu.com/question/1", "zhihu.com"),
            ("https://lcb.org/casinos/1", "lcb.org/casinos/1", "lcb.org"),
            ("https://apkpure.com/pinjol", "apkpure.com/pinjol", "apkpure.com"),
            ("https://bit.ly/slot88", "bit.ly/slot88", "bit.ly"),
        ],
    )
    async def test_judge_skips_blacklisted_and_linkbio_domain_before_fetch(
        self,
        monkeypatch: pytest.MonkeyPatch,
        raw_url: str,
        norm_url: str,
        expected_host: str,
    ) -> None:
        import httpx
        from src.config import Settings
        from src.workers.judge import JudgeWorker

        recorded: list[tuple[int, str, str | None]] = []

        class FakeDB:
            async def update_verdict(
                self,
                url_id: int,
                status: str,
                http_status: int | None = None,
                ai_category: str | None = None,
                ai_confidence: float | None = None,
                ai_reason: str | None = None,
                worker_id: str | None = None,
                page_type: str | None = None,
                targets_indonesia: bool | None = None,
            ) -> None:
                recorded.append((url_id, status, ai_reason))

        async def fail_if_called(*_args: object, **_kwargs: object) -> object:
            raise AssertionError("fetch_and_prefilter tidak boleh dipanggil untuk domain terblokir")

        monkeypatch.setattr(judge_module, "fetch_and_prefilter", fail_if_called)

        settings = Settings(
            database_url="postgresql://u:p@localhost/db",
            db_pool_min=1,
            db_pool_max=4,
            deepseek_api_key="sk-test",
            deepseek_base_url="https://api.deepseek.com/v1",
            deepseek_model="deepseek-flash",
            worker_id="laptop-1",
            max_concurrency=2,
            stale_lock_minutes=5,
            dork_category="judol",
            dork_engine="bing",
            dork_delay_seconds=5.0,
        )
        worker = JudgeWorker(settings=settings, db=FakeDB())  # type: ignore[arg-type]
        async with httpx.AsyncClient() as http_client:
            status = await worker.process_item(
                {"id": 99, "raw_url": raw_url, "normalized_url": norm_url},
                http_client,
                None,  # type: ignore[arg-type]
            )

        assert status == STATUS_REJECTED_PREFILTER
        assert recorded == [(99, STATUS_REJECTED_PREFILTER, f"Domain blacklist: {expected_host}")]

    @pytest.mark.asyncio
    async def test_judge_process_item_persists_page_type_and_targets_indonesia(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import httpx
        from src.config import Settings
        from src.workers.judge import JudgeWorker, PrefilterResult

        recorded: list[dict[str, object]] = []

        class FakeDB:
            async def update_verdict(
                self,
                url_id: int,
                status: str,
                http_status: int | None = None,
                ai_category: str | None = None,
                ai_confidence: float | None = None,
                ai_reason: str | None = None,
                worker_id: str | None = None,
                page_type: str | None = None,
                targets_indonesia: bool | None = None,
            ) -> None:
                recorded.append(
                    {
                        "url_id": url_id,
                        "status": status,
                        "ai_category": ai_category,
                        "page_type": page_type,
                        "targets_indonesia": targets_indonesia,
                    }
                )

        async def fake_prefilter(_client: object, _url: str) -> PrefilterResult:
            return PrefilterResult(
                passed=True,
                status=None,
                http_status=200,
                reason="OK",
                content=PageContent(
                    final_url="https://slotgacor88.xyz/",
                    http_status=200,
                    title="SlotGacor88",
                    meta_description="Deposit QRIS",
                    body_text="Daftar dan deposit sekarang",
                ),
            )

        async def fake_classify(**_kwargs: object) -> AIVerdict:
            return AIVerdict(
                is_illegal=True,
                category="judol",
                confidence=0.95,
                reason="Operator judol Indonesia",
                page_type="operator",
                targets_indonesia=True,
            )

        monkeypatch.setattr(judge_module, "fetch_and_prefilter", fake_prefilter)
        monkeypatch.setattr(judge_module, "classify_with_deepseek", fake_classify)

        settings = Settings(
            database_url="postgresql://u:p@localhost/db",
            db_pool_min=1,
            db_pool_max=4,
            deepseek_api_key="sk-test",
            deepseek_base_url="https://api.deepseek.com/v1",
            deepseek_model="deepseek-flash",
            worker_id="laptop-1",
            max_concurrency=2,
            stale_lock_minutes=5,
            dork_category="judol",
            dork_engine="bing",
            dork_delay_seconds=5.0,
        )
        worker = JudgeWorker(settings=settings, db=FakeDB())  # type: ignore[arg-type]
        async with httpx.AsyncClient() as http_client:
            status = await worker.process_item(
                {"id": 77, "raw_url": "https://slotgacor88.xyz/", "normalized_url": "slotgacor88.xyz"},
                http_client,
                None,  # type: ignore[arg-type]
            )

        assert status == STATUS_READY_TO_SUBMIT
        assert recorded == [
            {
                "url_id": 77,
                "status": STATUS_READY_TO_SUBMIT,
                "ai_category": "judol",
                "page_type": "operator",
                "targets_indonesia": True,
            }
        ]

    @pytest.mark.asyncio
    async def test_rate_limit_triggers_global_cooldown_callback(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import httpx
        import openai
        from src.config import Settings
        from src.workers.judge import JudgeWorker

        cooldown_triggered = False

        async def raise_rate_limit(**_kwargs: object) -> object:
            req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
            resp = httpx.Response(429, request=req)
            raise openai.RateLimitError("Too Many Requests", response=resp, body=None)

        class FakeCompletions:
            create = staticmethod(raise_rate_limit)

        class FakeChat:
            completions = FakeCompletions()

        class FakeClient:
            chat = FakeChat()

        settings = Settings(
            database_url="postgresql://u:p@localhost/db",
            db_pool_min=1,
            db_pool_max=4,
            deepseek_api_key="sk-test",
            deepseek_base_url="https://api.deepseek.com/v1",
            deepseek_model="deepseek-flash",
            worker_id="laptop-1",
            max_concurrency=2,
            stale_lock_minutes=5,
            dork_category="judol",
            dork_engine="bing",
            dork_delay_seconds=5.0,
        )
        worker = JudgeWorker(settings=settings, db=None)

        def on_rl() -> None:
            nonlocal cooldown_triggered
            cooldown_triggered = True
            worker._trigger_rate_limit_cooldown()

        content = PageContent(
            final_url="https://slot88.xyz/",
            http_status=200,
            title="Slot88",
            meta_description="",
            body_text="Daftar slot gacor deposit pulsa",
        )
        # Uji helper retry loop internal dengan cepat (mock sleep agar instan)
        with pytest.raises(openai.RateLimitError):
            import time
            monkeypatch.setattr(time, "sleep", lambda _s: None)
            async def no_sleep(_s: float) -> None:
                return None
            # Override asyncio.sleep di tenacity
            import tenacity._utils
            _ = tenacity._utils
            await classify_with_deepseek(
                FakeClient(),  # type: ignore[arg-type]
                "deepseek-flash",
                "https://slot88.xyz/",
                content,
                on_rate_limit=on_rl,
            )

        assert cooldown_triggered is True
        assert worker._rate_limit_until > 0.0
