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
from src.workers.judge import (
    MAX_BODY_CHARS,
    AIVerdict,
    decide_status,
    evaluate_http_response,
    extract_page_content,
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

    def test_http_403_rejected_prefilter(self) -> None:
        result = evaluate_http_response(
            http_status=403,
            final_url="https://example.xyz/",
            content_type="text/html",
            html="<html><body>Forbidden</body></html>",
        )
        assert result.passed is False
        assert result.status == STATUS_REJECTED_PREFILTER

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


class TestAIVerdictParsingAndDecision:
    """Uji parsing JSON DeepSeek dan pemetaan threshold status."""

    def test_parse_plain_json(self) -> None:
        raw = '{"is_illegal": true, "category": "judol", "confidence": 0.96, "reason": "Menawarkan slot gacor dan deposit pulsa"}'
        verdict = parse_ai_verdict(raw)
        assert verdict.is_illegal is True
        assert verdict.category == "judol"
        assert verdict.confidence == pytest.approx(0.96)
        assert "slot gacor" in verdict.reason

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
        ("is_illegal", "confidence", "expected_status"),
        [
            (True, 0.96, STATUS_READY_TO_SUBMIT),
            (True, 0.85, STATUS_READY_TO_SUBMIT),
            (True, 0.84, STATUS_NEEDS_REVIEW),
            (True, 0.60, STATUS_NEEDS_REVIEW),
            (True, 0.59, STATUS_REJECTED_AI),
            (False, 0.99, STATUS_REJECTED_AI),
            (False, 0.85, STATUS_REJECTED_AI),
        ],
    )
    def test_decide_status_thresholds(
        self,
        is_illegal: bool,
        confidence: float,
        expected_status: str,
    ) -> None:
        verdict = AIVerdict(
            is_illegal=is_illegal,
            category="judol" if is_illegal else "safe",
            confidence=confidence,
            reason="test",
        )
        assert decide_status(verdict) == expected_status
