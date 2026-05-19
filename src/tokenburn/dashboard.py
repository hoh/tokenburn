from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Container
from textual.widgets import Footer, Static

from .codex import ingest
from .reports import snapshot


class TokenBurnApp(App[None]):
    CSS = """
    Screen {
        background: #111827;
        color: #d1d5db;
    }

    #dashboard {
        layout: grid;
        grid-size: 2;
        grid-gutter: 1 2;
        padding: 0 1;
    }

    #summary,
    #performance {
        column-span: 2;
    }

    .panel {
        height: auto;
    }

    .narrow #dashboard {
        grid-size: 1;
    }

    .narrow #summary,
    .narrow #performance {
        column-span: 1;
    }
    """
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "refresh", "Refresh"),
    ]

    def __init__(
        self,
        *,
        cache_path: Any,
        codex_home: Any,
        state_db: Any,
        period: str,
        refresh_interval: float,
    ) -> None:
        super().__init__()
        self.cache_path = cache_path
        self.codex_home = codex_home
        self.state_db = state_db
        self.period = period
        self.refresh_interval = refresh_interval

    def compose(self) -> ComposeResult:
        with Container(id="dashboard"):
            yield Static(id="summary", classes="panel")
            yield Static(id="daily", classes="panel")
            yield Static(id="projects", classes="panel")
            yield Static(id="task-types", classes="panel")
            yield Static(id="models", classes="panel")
            yield Static(id="tools", classes="panel")
            yield Static(id="shells", classes="panel")
            yield Static(id="performance", classes="panel")
        yield Footer()

    def on_mount(self) -> None:
        self.update_layout_class()
        self.refresh_dashboard()
        self.set_interval(self.refresh_interval, self.refresh_dashboard)

    def on_resize(self) -> None:
        self.update_layout_class()

    def action_refresh(self) -> None:
        self.refresh_dashboard()

    def update_layout_class(self) -> None:
        self.set_class(self.size.width < 120, "narrow")

    def refresh_dashboard(self) -> None:
        ingest(self.cache_path, codex_home=self.codex_home, state_db=self.state_db)
        data = snapshot(self.cache_path, self.period)
        self.query_one("#summary", Static).update(summary_panel(data))
        self.query_one("#daily", Static).update(
            list_panel("Daily Activity", data["daily"], value_name="tokens", count_name="sessions", border="blue")
        )
        self.query_one("#projects", Static).update(
            list_panel("By Project", data["projects"], value_name="tokens", count_name="sessions", border="green")
        )
        self.query_one("#task-types", Static).update(
            list_panel("By Task Type", data["task_types"], value_name="tokens", count_name="sessions", border="yellow")
        )
        self.query_one("#models", Static).update(
            list_panel("By Model", data["models"], value_name="tokens", count_name="sessions", border="magenta")
        )
        self.query_one("#tools", Static).update(activity_panel("Core Tools", data["tools"], value_key="calls", border="cyan"))
        self.query_one("#shells", Static).update(
            activity_panel("Shell Commands", data["shell_commands"], value_key="calls", border="bright_red")
        )
        self.query_one("#performance", Static).update(performance_panel(data["performance"]))


def render(data: dict[str, Any], width: int | None = None) -> Group:
    daily = list_panel("Daily Activity", data["daily"], value_name="tokens", count_name="sessions", border="blue")
    projects = list_panel("By Project", data["projects"], value_name="tokens", count_name="sessions", border="green")
    task_types = list_panel("By Task Type", data["task_types"], value_name="tokens", count_name="sessions", border="yellow")
    models = list_panel("By Model", data["models"], value_name="tokens", count_name="sessions", border="magenta")
    tools = activity_panel("Core Tools", data["tools"], value_key="calls", border="cyan")
    shells = activity_panel("Shell Commands", data["shell_commands"], value_key="calls", border="bright_red")
    panels = [summary_panel(data)]
    if width is not None and width < 120:
        panels.extend([daily, projects, task_types, models, tools, shells])
    else:
        panels.append(two_column_stack(Group(daily, task_types, tools), Group(projects, models, shells)))
    panels.append(performance_panel(data["performance"]))
    return Group(*panels)


def two_column_stack(left: Group, right: Group) -> Table:
    """Independent columns avoid row-height gaps on wide terminals."""
    grid = Table.grid(expand=True)
    grid.add_column(ratio=1)
    grid.add_column(width=2)
    grid.add_column(ratio=1)
    grid.add_row(left, "", right)
    return grid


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
    table.add_column("", ratio=3, overflow="ellipsis")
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
    table.add_column("", ratio=3, overflow="ellipsis")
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
