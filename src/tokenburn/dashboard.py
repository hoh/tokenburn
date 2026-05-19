from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Footer, Static

from .codex import ingest
from .reports import snapshot


PERIOD_LABELS = {
    "today": "Today",
    "7d": "7 Days",
    "30d": "30 Days",
    "month": "This Month",
    "all": "All",
}


class TokenBurnApp(App[None]):
    CSS = """
    Screen {
        background: #111827;
        color: #d1d5db;
    }

    #dashboard {
        padding: 0 1 1 1;
    }

    .tabs {
        height: 1;
        margin: 0 1;
    }

    .row {
        height: auto;
    }

    .panel {
        width: 1fr;
        height: auto;
        margin-bottom: 1;
    }

    .row .panel {
        margin-right: 1;
    }

    .full {
        width: 100%;
    }

    .narrow .row {
        layout: vertical;
    }
    """
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "refresh", "Refresh"),
        ("t", "period_today", "Today"),
        ("7", "period_7d", "7 Days"),
        ("3", "period_30d", "30 Days"),
        ("m", "period_month", "Month"),
        ("a", "period_all", "All"),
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
        with VerticalScroll(id="dashboard"):
            yield Static(id="tabs", classes="tabs")
            yield Static(id="summary", classes="panel full")
            with Horizontal(classes="row"):
                yield Static(id="daily", classes="panel")
                yield Static(id="projects", classes="panel")
            with Horizontal(classes="row"):
                yield Static(id="task-types", classes="panel")
                yield Static(id="models", classes="panel")
            with Horizontal(classes="row"):
                yield Static(id="tools", classes="panel")
                yield Static(id="shells", classes="panel")
            yield Static(id="mcp", classes="panel full")
            yield Static(id="performance", classes="panel full")
        yield Footer()

    def on_mount(self) -> None:
        self.update_layout_class()
        self.refresh_dashboard()
        self.set_interval(self.refresh_interval, self.refresh_dashboard)

    def on_resize(self) -> None:
        self.update_layout_class()

    def action_refresh(self) -> None:
        self.refresh_dashboard()

    def action_period_today(self) -> None:
        self.set_period("today")

    def action_period_7d(self) -> None:
        self.set_period("7d")

    def action_period_30d(self) -> None:
        self.set_period("30d")

    def action_period_month(self) -> None:
        self.set_period("month")

    def action_period_all(self) -> None:
        self.set_period("all")

    def set_period(self, period: str) -> None:
        self.period = period
        self.refresh_dashboard()

    def update_layout_class(self) -> None:
        self.set_class(self.size.width < 120, "narrow")

    def refresh_dashboard(self) -> None:
        ingest(self.cache_path, codex_home=self.codex_home, state_db=self.state_db)
        for widget_id, renderable in renderables(snapshot(self.cache_path, self.period)).items():
            self.query_one(f"#{widget_id}", Static).update(renderable)


def render(data: dict[str, Any], width: int | None = None) -> Group:
    parts = renderables(data)
    output = [parts["tabs"], parts["summary"]]
    if width is not None and width < 120:
        output.extend(
            [
                parts["daily"],
                parts["projects"],
                parts["task-types"],
                parts["models"],
                parts["tools"],
                parts["shells"],
            ]
        )
    else:
        output.append(
            two_column_stack(
                Group(parts["daily"], parts["task-types"], parts["tools"]),
                Group(parts["projects"], parts["models"], parts["shells"]),
            )
        )
    output.extend([parts["mcp"], parts["performance"]])
    return Group(*output)


def renderables(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "tabs": tabs(data["period"]),
        "summary": summary_panel(data),
        "daily": list_panel(
            "Daily Activity",
            data["daily"],
            count_name="sessions",
            border="blue",
            bar="bright_blue",
        ),
        "projects": list_panel(
            "By Project",
            data["projects"],
            count_name="sessions",
            border="green",
            bar="green",
        ),
        "task-types": list_panel(
            "By Task Type",
            data["task_types"],
            count_name="sessions",
            border="yellow",
            bar="yellow",
        ),
        "models": list_panel(
            "By Model",
            data["models"],
            count_name="sessions",
            border="magenta",
            bar="magenta",
        ),
        "tools": activity_panel("Core Tools", data["tools"], value_key="calls", border="cyan", bar="cyan"),
        "shells": activity_panel(
            "Shell Commands",
            data["shell_commands"],
            value_key="calls",
            border="bright_red",
            bar="bright_red",
            failure_colored=True,
        ),
        "mcp": activity_panel("MCP Servers", data["mcp_servers"], value_key="calls", border="magenta", bar="magenta"),
        "performance": performance_panel(data["performance"], data["pricing"], data["period"]),
    }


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
    text.append("TokenBurn", style="bold #ff5c8a")
    text.append(f"  {PERIOD_LABELS[data['period']]}  ", style="dim")
    text.append(f"{fmt(totals['total_tokens'])} tokens", style="bold yellow")
    text.append(f"  {fmt(totals['sessions'])} sessions")
    text.append(f"  {fmt(totals['turns'])} turns")
    text.append(f"  {fmt(totals['tool_calls'])} tool calls")
    text.append(f"  {fmt(totals['shell_commands'])} shell commands")
    text.append(f"  {totals['cache_hit_percent']}% cache hit\n", style="bold green")
    text.append(f"{fmt(totals['input_tokens'])} in  ", style="blue")
    text.append(f"{fmt(totals['cached_input_tokens'])} cached  ", style="cyan")
    text.append(f"{fmt(totals['output_tokens'])} out  ", style="green")
    text.append(f"{fmt(totals['reasoning_output_tokens'])} reasoning", style="#ff5c8a")
    return Panel(text, border_style="#ff5c8a", box=box.ROUNDED)


def tabs(active_period: str) -> Text:
    text = Text()
    for key, period in [("t", "today"), ("7", "7d"), ("3", "30d"), ("m", "month"), ("a", "all")]:
        label = PERIOD_LABELS[period]
        if period == active_period:
            text.append(f"[{key}] {label}  ", style="bold #ffb86b")
        else:
            text.append(f"{label}  ", style="dim")
    return text


def list_panel(
    title: str,
    rows: list[dict[str, Any]],
    *,
    count_name: str,
    border: str,
    bar: str,
) -> Panel:
    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("", ratio=3, overflow="ellipsis")
    table.add_column("in", justify="right", style="blue")
    table.add_column("out", justify="right", style="green")
    table.add_column("price", justify="right", style="yellow")
    table.add_column("duration", justify="right", style="magenta")
    table.add_column(count_name, justify="right")
    max_value = max((int(row.get("tokens") or 0) for row in rows), default=0)
    for row in rows:
        value = int(row.get("tokens") or 0)
        table.add_row(
            label_with_bar(str(row["name"]), value, max_value, bar),
            fmt(row.get("input_tokens") or 0),
            fmt(row.get("output_tokens") or 0),
            usd(row.get("estimated_total_usd") or 0),
            duration(row.get("duration_ms") or 0),
            fmt(row.get(count_name) or 0),
        )
    if not rows:
        table.add_row(Text("No Codex data for this period", style="dim"), "", "", "", "", "")
    return Panel(table, title=title, title_align="left", border_style=border, box=box.ROUNDED)


def activity_panel(
    title: str,
    rows: list[dict[str, Any]],
    *,
    value_key: str,
    border: str,
    bar: str,
    failure_colored: bool = False,
) -> Panel:
    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("", ratio=3, overflow="ellipsis")
    table.add_column(value_key, justify="right")
    table.add_column("out est", justify="right", style="cyan")
    max_value = max((int(row.get(value_key) or 0) for row in rows), default=0)
    for row in rows:
        value = int(row.get(value_key) or 0)
        row_style = failure_style(row) if failure_colored else bar
        table.add_row(
            label_with_bar(
                str(row.get("name") or row.get("command")),
                value,
                max_value,
                row_style,
                label_style=row_style if failure_colored else None,
            ),
            fmt(value),
            fmt(row.get("output_tokens_est") or 0),
        )
    if not rows:
        table.add_row(Text("No activity for this period", style="dim"), "", "")
    return Panel(table, title=title, title_align="left", border_style=border, box=box.ROUNDED)


def performance_panel(row: dict[str, Any], pricing: dict[str, Any], period: str) -> Panel:
    table = Table(box=None, expand=True)
    table.add_column("metric", style="dim")
    table.add_column("value", justify="right")
    table.add_row("completed turns", fmt(row["completed_turns"]))
    table.add_row("avg turn", ms(row["avg_turn_ms"]))
    table.add_row("avg first token", ms(row["avg_time_to_first_token_ms"]))
    table.add_row("shell time", ms(row["shell_duration_ms"]))
    table.add_row("failed shell commands", fmt(row["failed_shell_commands"]))
    table.add_section()
    table.add_row(f"estimated API price ({PERIOD_LABELS[period]})", usd(pricing["estimated_total_usd"]))
    table.add_row("priced sessions", fmt(pricing["priced_sessions"]))
    if pricing["unpriced_sessions"]:
        table.add_row("unpriced sessions", fmt(pricing["unpriced_sessions"]))
        table.add_row("unpriced models", Text(", ".join(pricing["unpriced_models"]), style="dim"))
    return Panel(table, title="Performance & Cost", title_align="left", border_style="magenta", box=box.ROUNDED)


def label_with_bar(
    label: str,
    value: int,
    max_value: int,
    style: str,
    width: int = 8,
    label_style: str | None = None,
) -> Text:
    filled = int((value / max_value) * width) if max_value else 0
    text = Text()
    text.append("█" * filled, style=style)
    text.append("░" * (width - filled), style="#2f3747")
    text.append(" ")
    text.append(label, style=label_style)
    return text


def failure_style(row: dict[str, Any]) -> str:
    calls = int(row.get("calls") or 0)
    failures = int(row.get("failures") or 0)
    if calls <= 0 or failures <= 0:
        return "green"

    rate = failures / calls
    if rate < 0.10:
        return "yellow"
    if rate < 0.50:
        return "#ff9f43"
    return "bright_red"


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


def duration(value: Any) -> str:
    seconds = int(value or 0) // 1000
    if seconds < 1:
        return ms(value)
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def usd(value: Any) -> str:
    amount = float(value or 0)
    if amount >= 1:
        return f"${amount:,.2f}"
    if amount >= 0.01:
        return f"${amount:.4f}"
    return f"${amount:.6f}"
