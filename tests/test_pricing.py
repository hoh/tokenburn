"""Protect pricing estimates because they are useful only when their limits are clear."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tokenburn.codex import ingest
from tokenburn.pricing import estimate_session_cost, model_key
from tokenburn.reports import snapshot
from tokenburn.storage import open_cache
from test_ingest import base_events, rollout_path, write_jsonl


def test_estimates_openai_model_price_from_token_split() -> None:
    """Price known OpenAI sessions when Codex records directional token counts."""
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
    """Avoid pretending local or unknown models have public OpenAI prices."""
    assert estimate_session_cost({"model": "local/qwen", "input_tokens": 100, "output_tokens": 20}) is None


def test_accepts_public_model_snapshot_names() -> None:
    """Treat dated OpenAI snapshots as the same priced product."""
    assert model_key("gpt-5.5-2026-04-23") == "gpt-5.5"
    assert model_key("gpt-5.3-codex-spark") is None


def test_estimates_gpt_5_1_codex_family_prices() -> None:
    """Keep public Codex-family pricing coverage aligned with real local sessions."""
    base = {"input_tokens": 100, "cached_input_tokens": 10, "output_tokens": 20}

    assert estimate_session_cost({"model": "gpt-5.1-codex", **base})["total_usd"] == pytest.approx(0.00031375)
    assert estimate_session_cost({"model": "gpt-5.1-codex-max", **base})["total_usd"] == pytest.approx(0.00031375)
    assert estimate_session_cost({"model": "gpt-5.1-codex-mini", **base})["total_usd"] == pytest.approx(0.00006275)


def test_snapshot_reports_priced_and_unpriced_sessions(tmp_path: Path) -> None:
    """Expose pricing coverage so estimates are not mistaken for invoices."""
    codex_home = tmp_path / "codex"
    write_jsonl(rollout_path(codex_home), base_events(total_tokens=120, model="gpt-5.5"))
    cache = tmp_path / "cache.sqlite"

    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["pricing"]["estimated_total_usd"] == pytest.approx(0.001055)
    assert data["pricing"]["priced_sessions"] == 1
    assert data["pricing"]["unpriced_sessions"] == 0
    assert data["models"][0]["estimated_total_usd"] == pytest.approx(0.001055)
    assert data["models"][0]["duration_ms"] == 2000
    assert data["projects"][0]["estimated_total_usd"] == pytest.approx(0.001055)
    assert data["projects"][0]["duration_ms"] == 2000


def test_snapshot_pricing_follows_selected_period(tmp_path: Path) -> None:
    """Keep the bottom-line estimate tied to the selected dashboard period."""
    cache = tmp_path / "cache.sqlite"
    now = time.time()

    conn = open_cache(cache)
    try:
        with conn:
            insert_priced_session(conn, "recent", now - 60, input_tokens=100, cached_input_tokens=10, output_tokens=20)
            insert_priced_session(
                conn,
                "older",
                now - (8 * 24 * 60 * 60),
                input_tokens=200,
                cached_input_tokens=20,
                output_tokens=40,
            )
    finally:
        conn.close()

    assert snapshot(cache, "7d")["pricing"]["estimated_total_usd"] == pytest.approx(0.001055)
    assert snapshot(cache, "all")["pricing"]["estimated_total_usd"] == pytest.approx(0.003165)


def test_daily_activity_is_chronological(tmp_path: Path) -> None:
    """Preserve daily activity as a timeline rather than a leaderboard."""
    cache = tmp_path / "cache.sqlite"

    conn = open_cache(cache)
    try:
        with conn:
            insert_priced_session(
                conn,
                "later",
                epoch("2026-01-03"),
                input_tokens=100,
                cached_input_tokens=0,
                output_tokens=1,
            )
            insert_priced_session(
                conn,
                "earlier",
                epoch("2026-01-01"),
                input_tokens=100,
                cached_input_tokens=0,
                output_tokens=1,
            )
            insert_priced_session(
                conn,
                "middle",
                epoch("2026-01-02"),
                input_tokens=100,
                cached_input_tokens=0,
                output_tokens=1,
            )
    finally:
        conn.close()

    assert [row["name"] for row in snapshot(cache, "all")["daily"]] == ["01-01", "01-02", "01-03"]


def epoch(date: str) -> float:
    """Keep time-based fixtures readable while storing real epoch values."""
    return datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()


def insert_priced_session(
    conn,
    session_id: str,
    updated_at: float,
    *,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
) -> None:
    """Insert priced rows without depending on Codex rollout fixtures."""
    total_tokens = input_tokens + output_tokens
    source_path = f"/tmp/{session_id}.jsonl"
    conn.execute(
        """
        INSERT INTO sessions(id, source_path, started_at, updated_at, model, model_provider)
        VALUES (?, ?, ?, ?, 'gpt-5.5', 'openai')
        """,
        (session_id, source_path, updated_at, updated_at),
    )
    conn.execute(
        """
        INSERT INTO token_events(
            session_id, source_path, line_no, ts,
            input_tokens, cached_input_tokens, output_tokens, reasoning_output_tokens, total_tokens,
            delta_input_tokens, delta_cached_input_tokens, delta_output_tokens,
            delta_reasoning_output_tokens, delta_total_tokens
        )
        VALUES (?, ?, 1, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0, ?)
        """,
        (
            session_id,
            source_path,
            updated_at,
            input_tokens,
            cached_input_tokens,
            output_tokens,
            total_tokens,
            input_tokens,
            cached_input_tokens,
            output_tokens,
            total_tokens,
        ),
    )
