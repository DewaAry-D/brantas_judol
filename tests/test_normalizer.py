"""Unit test aturan validasi dan normalisasi URL panitia IMPHNEN."""

from __future__ import annotations

import pytest

from src.normalizer import MAX_URL_LENGTH, extract_domain, is_valid_url, normalize_url, root_domain


class TestCommitteeExamples:
    """Uji contoh resmi dari dokumen aturan panitia dan arsitektur."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://www.TokoBudi.id/", "tokobudi.id"),
            ("https://tokobudi.id", "tokobudi.id"),
            ("http://TOKOBUDI.id/?utm=ig#promo", "tokobudi.id"),
            ("https://tokobudi.id/produk", "tokobudi.id/produk"),
            ("https://tokobudi.id/Produk", "tokobudi.id/Produk"),
            ("https://blog.tokobudi.id", "blog.tokobudi.id"),
            ("https://blog.tokobudi.id/", "blog.tokobudi.id"),
            ("https://www.TokoJudol.XYZ/Daftar/?ref=123#top", "tokojudol.xyz/Daftar"),
            ("https://www.blog.tokobudi.id/Promo/?a=1#s", "blog.tokobudi.id/Promo"),
        ],
    )
    def test_committee_examples(self, raw: str, expected: str) -> None:
        assert normalize_url(raw) == expected

    def test_path_is_case_sensitive(self) -> None:
        lower = normalize_url("https://tokobudi.id/produk")
        upper = normalize_url("https://tokobudi.id/Produk")
        assert lower == "tokobudi.id/produk"
        assert upper == "tokobudi.id/Produk"
        assert lower != upper

    def test_non_www_subdomain_is_separate(self) -> None:
        root = normalize_url("https://www.tokobudi.id/")
        sub = normalize_url("https://blog.tokobudi.id/")
        assert root == "tokobudi.id"
        assert sub == "blog.tokobudi.id"
        assert root != sub


class TestNormalizationEdgeCases:
    """Uji kasus tepi normalisasi www, trailing slash, whitespace, dan query/fragment."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://www2.tokobudi.id/", "www2.tokobudi.id"),
            ("https://www.com/", "www.com"),
            ("https://tokobudi.id/Daftar///?x=1", "tokobudi.id/Daftar"),
            ("  https://TokoBudi.id/  ", "tokobudi.id"),
            ("HTTP://SUB.DOMAIN.CO.ID/Path/SubPath/?a=1&b=2#frag", "sub.domain.co.id/Path/SubPath"),
            ("https://tokobudi.id/#section-1", "tokobudi.id"),
            ("https://tokobudi.id?foo=bar", "tokobudi.id"),
        ],
    )
    def test_edge_cases(self, raw: str, expected: str) -> None:
        assert normalize_url(raw) == expected


class TestValidationRejections:
    """Uji penolakan URL yang melanggar syarat entri sah panitia."""

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "tokobudi.id",
            "www.tokobudi.id/daftar",
            "ftp://tokobudi.id/",
            "javascript:alert(1)",
            "mailto:admin@tokobudi.id",
            "http:tokobudi.id",
            "https://tokobudi.id:8080/",
            "https://tokobudi.id:443/login",
            "http://tokobudi.id:80",
            "https://tokobudi.id:/",
            "https://user:pass@tokobudi.id/",
            "https://admin@tokobudi.id/panel",
            "http://127.0.0.1/",
            "https://8.8.8.8/path",
            "http://192.168.1.1/login",
            "http://[::1]/",
            "http://[2001:db8::1]/",
            "http://2130706433/",
            "http://127.1/",
            "http://localhost/",
            "https://localhost/admin",
            "http://sub.localhost/test",
            "http://router.local/",
            "https://toko budi.id/",
            "https://tokobudi.id/\nfoo",
            "https://-bad.id/",
            "https://bad..id/",
            "https://tokobudi.id./",
            "https://",
        ],
    )
    def test_invalid_urls_rejected(self, raw: str) -> None:
        assert normalize_url(raw) is None
        assert is_valid_url(raw) is False

    def test_non_string_rejected(self) -> None:
        assert normalize_url(None) is None  # type: ignore[arg-type]

    def test_max_length_boundary(self) -> None:
        prefix = "https://example.com/"
        exact_300 = prefix + ("a" * (MAX_URL_LENGTH - len(prefix)))
        over_300 = prefix + ("a" * (MAX_URL_LENGTH - len(prefix) + 1))

        assert len(exact_300) == MAX_URL_LENGTH
        assert len(over_300) == MAX_URL_LENGTH + 1
        assert normalize_url(exact_300) == f"example.com/{'a' * (MAX_URL_LENGTH - len(prefix))}"
        assert normalize_url(over_300) is None


class TestHelpers:
    """Uji fungsi bantu is_valid_url, extract_domain, dan root_domain."""

    def test_is_valid_url_and_extract_domain(self) -> None:
        normalized = normalize_url("https://www.SlotGacor.xyz/Daftar/Bonus?ref=9")
        assert normalized == "slotgacor.xyz/Daftar/Bonus"
        assert is_valid_url("https://www.SlotGacor.xyz/Daftar/Bonus?ref=9") is True
        assert extract_domain(normalized) == "slotgacor.xyz"
        assert extract_domain("blog.tokobudi.id") == "blog.tokobudi.id"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("a.b.1222.buzz", "1222.buzz"),
            ("c.1222.buzz", "1222.buzz"),
            ("sub.example.co.id", "example.co.id"),
            ("lcb.org", "lcb.org"),
            ("https://www.sub.slot88.xyz/daftar?ref=1", "slot88.xyz"),
            ("", ""),
            ("localhost", "localhost"),
        ],
    )
    def test_root_domain_offline(self, raw: str, expected: str) -> None:
        assert root_domain(raw) == expected
