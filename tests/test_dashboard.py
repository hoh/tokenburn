"""Protect dashboard behavior that users rely on while scanning usage."""

from __future__ import annotations

import asyncio

from textual.widgets import Static

from tokenburn.dashboard import TokenBurnApp, failure_style
from tokenburn.reports import snapshot
from test_ingest import base_events, rollout_path, write_jsonl


def test_textual_app_mounts_and_renders_fixture(tmp_path) -> None:
    """Exercise the live TUI path because it owns refresh and keybinding behavior."""
    codex_home = tmp_path / "codex"
    write_jsonl(rollout_path(codex_home), base_events(total_tokens=123))
    cache = tmp_path / "cache.sqlite"

    async def run_app() -> None:
        """Drive Textual through its test harness to catch integration regressions."""
        app = TokenBurnApp(
            cache_path=cache,
            codex_home=codex_home,
            state_db=None,
            period="all",
            refresh_interval=60,
        )
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.query_one("#summary", Static) is not None
            await pilot.press("t")
            assert app.period == "today"
            await pilot.press("7")
            assert app.period == "7d"
            await pilot.press("f")
            assert app.view == "shell-failures"
            await pilot.press("o")
            assert app.view == "overview"

    asyncio.run(run_app())
    assert snapshot(cache, "all")["totals"]["total_tokens"] == 123


def test_shell_command_color_reflects_failure_rate() -> None:
    """Make reliability visible when command counts alone look healthy."""
    assert failure_style({"calls": 10, "failures": 0}) == "green"
    assert failure_style({"calls": 20, "failures": 1}) == "yellow"
    assert failure_style({"calls": 10, "failures": 2}) == "#ff9f43"
    assert failure_style({"calls": 10, "failures": 5}) == "bright_red"
