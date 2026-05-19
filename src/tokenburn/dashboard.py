from __future__ import annotations

from typing import Any

from rich import box
from rich.columns import Columns
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


def render(data: dict[str, Any]) -> Group:
    return Group(
        summary_panel(data),
        Columns(
            [
                list_panel("Daily Activity", data["daily"], value_name="tokens", count_name="sessions", border="blue"),
                list_panel("By Project", data["projects"], value_name="tokens", count_name="sessions", border="green"),
            ],
            expand=True,
            equal=True,
        ),
        Columns(
            [
                list_panel("By Task Type", data["task_types"], value_name="tokens", count_name="sessions", border="yellow"),
                list_panel("By Model", data["models"], value_name="tokens", count_name="sessions", border="magenta"),
            ],
            expand=True,
            equal=True,
        ),
        Columns(
            [
                activity_panel("Core Tools", data["tools"], value_key="calls", border="cyan"),
                activity_panel("Shell Commands", data["shell_commands"], value_key="calls", border="bright_red"),
            ],
            expand=True,
            equal=True,
        ),
        performance_panel(data["performance"]),
    )


def summary_panel(data: dict[str, Any]) -> Panel:
    totals = data["totals"]
    text = Text()
    text.append("TokenBurn", style="bold bright_red")
    text.append(f"  {data['period']}  ", style="dim")
    text.append(f"{fmt(totals['total_tokens'])} tokens", style="bold yellow")
    text.append(f"  {fmt(totals['sessions'])} sessions")
    text.append(f"  {fmt(totals['turns'])} turns")
    text.append(f"  {fmt(totals['tool_calls'])} tool calls")
    text.append(f"  {fmt(totals['shell_commands'])} shell commands\n")
    text.append(f"{fmt(totals['input_tokens'])} in  ", style="blue")
    text.append(f"{fmt(totals['cached_input_tokens'])} cached  ", style="cyan")
    text.append(f"{fmt(totals['output_tokens'])} out  ", style="green")
    text.append(f"{fmt(totals['reasoning_output_tokens'])} reasoning", style="magenta")
    return Panel(text, border_style="bright_red", box=box.ROUNDED)


def list_panel(
    title: str,
    rows: list[dict[str, Any]],
    *,
    value_name: str,
    count_name: str,
    border: str,
) -> Panel:
    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("", ratio=3, overflow="fold")
    table.add_column(value_name, justify="right", style="yellow")
    table.add_column(count_name, justify="right")
    max_value = max((int(row.get(value_name) or 0) for row in rows), default=0)
    for row in rows:
        value = int(row.get(value_name) or 0)
        table.add_row(label_with_bar(str(row["name"]), value, max_value), fmt(value), fmt(row.get(count_name) or 0))
    if not rows:
        table.add_row(Text("No Codex data for this period", style="dim"), "", "")
    return Panel(table, title=title, title_align="left", border_style=border, box=box.ROUNDED)


def activity_panel(title: str, rows: list[dict[str, Any]], *, value_key: str, border: str) -> Panel:
    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("", ratio=3, overflow="fold")
    table.add_column(value_key, justify="right")
    table.add_column("out est", justify="right", style="cyan")
    max_value = max((int(row.get(value_key) or 0) for row in rows), default=0)
    for row in rows:
        value = int(row.get(value_key) or 0)
        table.add_row(
            label_with_bar(str(row.get("name") or row.get("command")), value, max_value),
            fmt(value),
            fmt(row.get("output_tokens_est") or 0),
        )
    if not rows:
        table.add_row(Text("No activity for this period", style="dim"), "", "")
    return Panel(table, title=title, title_align="left", border_style=border, box=box.ROUNDED)


def performance_panel(row: dict[str, Any]) -> Panel:
    table = Table(box=None, expand=True)
    table.add_column("metric", style="dim")
    table.add_column("value", justify="right")
    table.add_row("completed turns", fmt(row["completed_turns"]))
    table.add_row("avg turn", ms(row["avg_turn_ms"]))
    table.add_row("avg first token", ms(row["avg_time_to_first_token_ms"]))
    table.add_row("shell time", ms(row["shell_duration_ms"]))
    table.add_row("failed shell commands", fmt(row["failed_shell_commands"]))
    return Panel(table, title="Performance", title_align="left", border_style="magenta", box=box.ROUNDED)


def label_with_bar(label: str, value: int, max_value: int) -> Text:
    width = 12
    filled = int((value / max_value) * width) if max_value else 0
    text = Text()
    text.append("█" * filled, style="bright_blue")
    text.append("░" * (width - filled), style="dim")
    text.append(" ")
    text.append(label)
    return text


def fmt(value: Any) -> str:
    number = int(value or 0)
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}K"
    return str(number)


def ms(value: Any) -> str:
    number = int(value or 0)
    if number >= 1000:
        return f"{number / 1000:.1f}s"
    return f"{number}ms"

