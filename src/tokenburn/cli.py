from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Sequence

from .codex import ingest
from .paths import codex_home as default_codex_home
from .paths import default_cache_path
from .reports import PERIODS, snapshot


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    codex_home = args.codex_home.expanduser()
    cache_path = args.cache.expanduser()
    state_db = args.state_db.expanduser() if args.state_db else None

    if args.once or args.json:
        ingest(cache_path, codex_home=codex_home, state_db=state_db)
        data = snapshot(cache_path, args.period)
        if args.json:
            print(json.dumps(data, indent=2, sort_keys=True))
        else:
            from rich.console import Console

            from .dashboard import render

            console = Console()
            console.print(render(data, console.size.width))
        return 0

    from rich.console import Console
    from rich.live import Live

    from .dashboard import render

    console = Console()
    try:
        with Live(console=console, refresh_per_second=4, screen=False) as live:
            while True:
                ingest(cache_path, codex_home=codex_home, state_db=state_db)
                live.update(render(snapshot(cache_path, args.period), console.size.width))
                time.sleep(args.refresh)
    except KeyboardInterrupt:
        return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="tokenburn",
        description="Track local OpenAI Codex token usage and tool activity.",
    )
    result.add_argument("--period", choices=PERIODS, default="7d")
    result.add_argument("--once", action="store_true", help="render one dashboard snapshot and exit")
    result.add_argument("--json", action="store_true", help="emit stable JSON instead of a dashboard")
    result.add_argument("--refresh", type=float, default=5.0, help="live dashboard refresh interval in seconds")
    result.add_argument("--codex-home", type=Path, default=default_codex_home())
    result.add_argument("--state-db", type=Path, help="override Codex state_5.sqlite path")
    result.add_argument("--cache", type=Path, default=default_cache_path())
    return result
