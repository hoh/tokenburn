"""Estimate API-equivalent spend from token splits recorded by Codex.

Codex logs are not invoices. This module keeps pricing conservative by only
charging models with public OpenAI rates and by surfacing unpriced usage instead
of pretending local or unknown models have a known cost.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


PRICING_SOURCE = "https://developers.openai.com/api/docs/pricing"


@dataclass(frozen=True)
class ModelPrice:
    """Keep public per-token rates explicit so estimates are easy to audit."""

    input_usd_per_million: float
    cached_input_usd_per_million: float | None
    output_usd_per_million: float


# Public standard short-context API rates. Long-context, Batch, Flex, Priority,
# regional, and tool/container fees need data Codex does not currently log.
PRICES: dict[str, ModelPrice] = {
    "codex-mini-latest": ModelPrice(1.50, 0.375, 6.00),
    "gpt-5-codex": ModelPrice(1.25, 0.125, 10.00),
    "gpt-5.1-codex": ModelPrice(1.25, 0.125, 10.00),
    "gpt-5.1-codex-max": ModelPrice(1.25, 0.125, 10.00),
    "gpt-5.1-codex-mini": ModelPrice(0.25, 0.025, 2.00),
    "gpt-5.2-codex": ModelPrice(1.75, 0.175, 14.00),
    "gpt-5.3-codex": ModelPrice(1.75, 0.175, 14.00),
    "gpt-5.4": ModelPrice(2.50, 0.25, 15.00),
    "gpt-5.4-mini": ModelPrice(0.75, 0.075, 4.50),
    "gpt-5.4-nano": ModelPrice(0.20, 0.02, 1.25),
    "gpt-5.4-pro": ModelPrice(30.00, None, 180.00),
    "gpt-5.5": ModelPrice(5.00, 0.50, 30.00),
    "gpt-5.5-pro": ModelPrice(30.00, None, 180.00),
}


def estimate_sessions_cost(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize priced and unpriced usage so the dashboard shows coverage risk."""
    total = input_cost = cached_cost = output_cost = 0.0
    priced_sessions = unpriced_sessions = 0
    unpriced_models: set[str] = set()

    for row in sessions:
        estimate = estimate_session_cost(row)
        if estimate is None:
            if has_token_usage(row):
                unpriced_sessions += 1
                unpriced_models.add(str(row.get("model") or row.get("model_provider") or "<unknown>"))
            continue

        priced_sessions += 1
        input_cost += estimate["input_usd"]
        cached_cost += estimate["cached_input_usd"]
        output_cost += estimate["output_usd"]
        total += estimate["total_usd"]

    return {
        "estimated_total_usd": round(total, 6),
        "estimated_input_usd": round(input_cost, 6),
        "estimated_cached_input_usd": round(cached_cost, 6),
        "estimated_output_usd": round(output_cost, 6),
        "priced_sessions": priced_sessions,
        "unpriced_sessions": unpriced_sessions,
        "unpriced_models": sorted(unpriced_models),
        "source": PRICING_SOURCE,
    }


def estimate_session_cost(row: dict[str, Any]) -> dict[str, Any] | None:
    """Price one session only when its model and token split are trustworthy."""
    model = model_key(str(row.get("model") or ""))
    if model is None or not has_priced_token_split(row):
        return None

    price = PRICES[model]
    input_tokens = int(row.get("input_tokens") or 0)
    cached_input_tokens = min(int(row.get("cached_input_tokens") or 0), input_tokens)
    output_tokens = int(row.get("output_tokens") or 0)

    if price.cached_input_usd_per_million is None:
        uncached_input_tokens = input_tokens
        cached_input_cost = 0.0
    else:
        uncached_input_tokens = input_tokens - cached_input_tokens
        cached_input_cost = cost(cached_input_tokens, price.cached_input_usd_per_million)

    uncached_input_cost = cost(uncached_input_tokens, price.input_usd_per_million)
    output_cost = cost(output_tokens, price.output_usd_per_million)

    return {
        "model": model,
        "input_usd": uncached_input_cost,
        "cached_input_usd": cached_input_cost,
        "output_usd": output_cost,
        "total_usd": uncached_input_cost + cached_input_cost + output_cost,
    }


def model_key(model: str) -> str | None:
    """Treat dated OpenAI snapshots as the same product without matching local models."""
    value = model.strip().lower()
    if value in PRICES:
        return value

    for key in sorted(PRICES, key=len, reverse=True):
        if value.startswith(f"{key}-20"):
            return key
    return None


def has_priced_token_split(row: dict[str, Any]) -> bool:
    """Require directional tokens because input and output have different prices."""
    return int(row.get("input_tokens") or 0) + int(row.get("output_tokens") or 0) > 0


def has_token_usage(row: dict[str, Any]) -> bool:
    """Count unpriced usage when tokens exist but a reliable price does not."""
    return int(row.get("total_tokens") or 0) + int(row.get("input_tokens") or 0) + int(row.get("output_tokens") or 0) > 0


def cost(tokens: int, usd_per_million: float) -> float:
    """Keep unit conversion in one place so pricing rows stay comparable."""
    return (tokens / 1_000_000) * usd_per_million
