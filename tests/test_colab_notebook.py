"""Unit test untuk memastikan struktur, sintaks, multi-key, dan round-robin colab_runner.ipynb valid."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

NOTEBOOK_PATH = Path(__file__).resolve().parent.parent / "colab_runner.ipynb"


def _load_notebook() -> dict[str, Any]:
    return json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))


def _extract_symbols(cell_index: int, symbol_names: set[str]) -> dict[str, Any]:
    """Kompilasi fungsi/kelas tertentu dari sel notebook untuk diuji secara terisolasi."""
    nb = _load_notebook()
    source = "".join(nb["cells"][cell_index]["source"])
    tree = ast.parse(source)
    selected_nodes = [
        node
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        or (isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in symbol_names)
    ]
    module = ast.Module(body=selected_nodes, type_ignores=[])
    namespace: dict[str, Any] = {}
    exec(compile(module, str(NOTEBOOK_PATH), "exec"), namespace)
    return namespace


class TestColabNotebook:
    """Uji validitas format nbformat, sintaks Python, keamanan secret, dan logika helper."""

    def test_notebook_structure_syntax_and_no_hardcoded_secrets(self) -> None:
        nb = _load_notebook()
        assert nb["nbformat"] == 4
        cells = nb["cells"]
        assert len(cells) == 7

        raw_text = NOTEBOOK_PATH.read_text(encoding="utf-8")
        assert "neondb_owner" not in raw_text
        assert "sk-xxxx" not in raw_text

        code_cells = [c for c in cells if c["cell_type"] == "code"]
        assert len(code_cells) == 6
        for idx, cell in enumerate(code_cells, start=1):
            src = "".join(cell["source"])
            ast.parse(src, filename=f"colab_runner.ipynb#cell-{idx}")

    def test_validate_colab_ai_url_accepts_public_and_rejects_localhost(self) -> None:
        ns = _extract_symbols(2, {"validate_colab_ai_url"})
        validate_fn = ns["validate_colab_ai_url"]

        assert validate_fn("https://api.sandbase.ai/v1/") == "https://api.sandbase.ai/v1"
        assert validate_fn(" https://my-tunnel.trycloudflare.com/v1 ") == "https://my-tunnel.trycloudflare.com/v1"

        for bad_url in (
            "",
            "http://localhost:20128/v1",
            "http://127.0.0.1:20128/v1",
            "http://0.0.0.0:20128/v1",
        ):
            with pytest.raises(ValueError):
                validate_fn(bad_url)

    def test_parse_api_keys_handles_commas_newlines_and_duplicates(self) -> None:
        ns = _extract_symbols(2, {"parse_api_keys"})
        parse_fn = ns["parse_api_keys"]

        parsed = parse_fn(" sk-a , sk-b \nsk-a\n  sk-c  ", ["sk-b", "sk-d"])
        assert parsed == ["sk-a", "sk-b", "sk-c", "sk-d"]

        with pytest.raises(ValueError):
            parse_fn("  , \n  ", ["", "  "])

    def test_build_worker_plan_counts_and_guards(self) -> None:
        ns = _extract_symbols(3, {"build_worker_plan"})
        build_fn = ns["build_worker_plan"]

        plan = build_fn(num_certstream=1, num_dork=1, num_snowball=2, num_judge=3)
        assert plan == [
            ("certstream-1", "src.workers.certstream"),
            ("dork-1", "src.workers.dorker"),
            ("snowball-1", "src.workers.snowball"),
            ("snowball-2", "src.workers.snowball"),
            ("judge-1", "src.workers.judge"),
            ("judge-2", "src.workers.judge"),
            ("judge-3", "src.workers.judge"),
        ]

        with pytest.raises(ValueError, match="NUM_CERTSTREAM"):
            build_fn(num_certstream=2, num_dork=1, num_snowball=1, num_judge=1)

        with pytest.raises(ValueError, match="NUM_DORK"):
            build_fn(num_certstream=1, num_dork=2, num_snowball=1, num_judge=1)

    def test_key_rotator_round_robin_cooldown_and_recovery(self) -> None:
        ns = _extract_symbols(3, {"KeyRotator"})
        KeyRotator = ns["KeyRotator"]

        rotator = KeyRotator(["k1", "k2", "k3"], cooldown_seconds=30)

        # Putaran round-robin normal: k1 -> k2 -> k3 -> k1.
        assert [c[1] for c in rotator.pick_candidates(now=100.0)] == ["k1", "k2", "k3"]
        assert [c[1] for c in rotator.pick_candidates(now=101.0)] == ["k2", "k3", "k1"]
        assert [c[1] for c in rotator.pick_candidates(now=102.0)] == ["k3", "k1", "k2"]

        # k1 kena 429 pada t=103 -> dilewati sampai t=133.
        rotator.record_failure(0, status_code=429, now=103.0)
        cands = rotator.pick_candidates(now=104.0)
        assert [c[1] for c in cands] == ["k2", "k3", "k1"]

        # Jika semua key sedang cooldown, tetap urutkan berdasarkan cooldown terpendek.
        rotator.record_failure(1, status_code=402, now=105.0)
        rotator.record_failure(2, status_code=429, now=106.0)
        all_cooling = rotator.pick_candidates(now=110.0)
        assert [c[1] for c in all_cooling] == ["k1", "k3", "k2"]

        # Setelah lewat t=136 (k1 & k3 pulih), k2 yang kena 402 masih tetap cooldown.
        recovered = rotator.pick_candidates(now=140.0)
        assert recovered[-1][1] == "k2"

    def test_round_robin_proxy_failover_across_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        ns = _extract_symbols(3, {"KeyRotator", "create_round_robin_app"})
        KeyRotator = ns["KeyRotator"]
        create_app = ns["create_round_robin_app"]

        seen_auths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            auth = request.headers.get("authorization", "")
            seen_auths.append(auth)
            if auth == "Bearer key-bad-429":
                return httpx.Response(429, json={"error": "rate limit"})
            if auth == "Bearer key-bad-402":
                return httpx.Response(402, json={"error": "insufficient credit"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

        orig_async_client = httpx.AsyncClient

        def fake_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            kwargs["transport"] = httpx.MockTransport(handler)
            return orig_async_client(*args, **kwargs)

        monkeypatch.setattr(ns["httpx"], "AsyncClient", fake_async_client)

        rotator = KeyRotator(["key-bad-429", "key-bad-402", "key-good-1"], cooldown_seconds=60)
        app = create_app("https://api.sandbase.ai/v1", rotator)

        with TestClient(app) as client:
            res = client.post("/v1/chat/completions", json={"model": "test", "messages": []})
            assert res.status_code == 200
            assert seen_auths == [
                "Bearer key-bad-429",
                "Bearer key-bad-402",
                "Bearer key-good-1",
            ]
            snap = rotator.snapshot()
            assert snap[0]["err_429"] == 1
            assert snap[1]["err_auth_pay"] == 1
            assert snap[2]["ok"] == 1
