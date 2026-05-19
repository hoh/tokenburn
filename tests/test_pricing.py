from __future__ import annotations

from pathlib import Path

import pytest

from tokenburn.codex import ingest
from tokenburn.pricing import estimate_session_cost, model_key
from tokenburn.reports import snapshot
from test_ingest import base_events, rollout_path, write_jsonl


def test_estimates_openai_model_price_from_token_split() -> None:
    estimate = estimate_session_cost(
        {
            "model": "gpt-5.5",
            "input_tokens": 100,
            "cached_input_tokens": 10,
            "output_tokens": 20,
        }
    )

    assert estimate is not None
    assert estimate["total_usd"] == pytest.approx(0.001055)


def test_does_not_guess_unknown_model_price() -> None:
    assert estimate_session_cost({"model": "local/qwen", "input_tokens": 100, "output_tokens": 20}) is None


def test_accepts_public_model_snapshot_names() -> None:
    assert model_key("gpt-5.5-2026-04-23") == "gpt-5.5"
    assert model_key("gpt-5.3-codex-spark") is None


def test_snapshot_reports_priced_and_unpriced_sessions(tmp_path: Path) -> None:
    codex_home = tmp_path / "codex"
    write_jsonl(rollout_path(codex_home), base_events(total_tokens=120, model="gpt-5.5"))
    cache = tmp_path / "cache.sqlite"

    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["pricing"]["estimated_total_usd"] == pytest.approx(0.001055)
    assert data["pricing"]["priced_sessions"] == 1
    assert data["pricing"]["unpriced_sessions"] == 0
