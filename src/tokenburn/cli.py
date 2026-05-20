"""Command-line entry points for batch reports and the live dashboard."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .codex import ingest
from .paths import codex_home as default_codex_home
from .paths import default_cache_path
from .reports import PERIODS, snapshot


def main(argv: Sequence[str] | None = None) -> int:
    """Offer the same data through JSON, one-shot rendering, and live TUI modes."""
    args = parser().parse_args(argv)
    codex_home = args.codex_home.expanduser()
    cache_path = args.cache.expanduser()
    state_db = args.state_db.expanduser() if args.state_db else None

    if args.json:
        print(
            json.dumps(
                read_snapshot(cache_path, codex_home, state_db, args.period),
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    if args.once:
        from rich.console import Console

        from .dashboard import render

        console = Console()
        console.print(
            render(
                read_snapshot(cache_path, codex_home, state_db, args.period),
                console.size.width,
                args.view,
            )
        )
        return 0

    from .dashboard import TokenBurnApp

    TokenBurnApp(
        cache_path=cache_path,
        codex_home=codex_home,
        state_db=state_db,
        period=args.period,
        refresh_interval=args.refresh,
    ).run()
    return 0


def read_snapshot(cache_path: Path, codex_home: Path, state_db: Path | None, period: str) -> dict:
    """Refresh before reading so every output mode reflects the latest local Codex logs."""
    ingest(cache_path, codex_home=codex_home, state_db=state_db)
    return snapshot(cache_path, period)


def parser() -> argparse.ArgumentParser:
    """Expose only the knobs needed to inspect a local Codex usage cache."""
    result = argparse.ArgumentParser(
        prog="tokenburn",
        description="Track local OpenAI Codex token usage and tool activity.",
    )
    result.add_argument("--period", choices=PERIODS, default="7d")
    result.add_argument("--view", choices=("overview", "shell-failures"), default="overview")
    result.add_argument("--once", action="store_true", help="render one dashboard snapshot and exit")
    result.add_argument("--json", action="store_true", help="emit stable JSON instead of a dashboard")
    result.add_argument("--refresh", type=float, default=5.0, help="live dashboard refresh interval in seconds")
    result.add_argument("--codex-home", type=Path, default=default_codex_home())
    result.add_argument("--state-db", type=Path, help="override Codex state_5.sqlite path")
    result.add_argument("--cache", type=Path, default=default_cache_path())
    return result
