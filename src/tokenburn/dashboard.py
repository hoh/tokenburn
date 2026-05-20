"""Render TokenBurn's report as a dense terminal dashboard."""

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

SESSION_PANELS = (
    ("daily", "Daily Activity", "daily", "blue", "bright_blue"),
    ("projects", "By Project", "projects", "green", "green"),
    ("task-types", "By Task Type", "task_types", "yellow", "yellow"),
    ("models", "By Model", "models", "magenta", "magenta"),
)

ACTIVITY_PANELS = (
    ("tools", "Core Tools", "tools", "cyan", "cyan", False),
    ("shells", "Shell Commands", "shell_commands", "bright_red", "bright_red", True),
    ("mcp", "MCP Servers", "mcp_servers", "magenta", "magenta", False),
)


class TokenBurnApp(App[None]):
    """Keep the live dashboard aligned with the one-shot terminal render."""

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
        ("t", "set_period('today')", "Today"),
        ("7", "set_period('7d')", "7 Days"),
        ("3", "set_period('30d')", "30 Days"),
        ("m", "set_period('month')", "Month"),
        ("a", "set_period('all')", "All"),
        ("o", "set_view('overview')", "Overview"),
        ("f", "set_view('shell-failures')", "Failures"),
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
        """Carry data-source settings so refreshes can follow the active Codex home."""
        super().__init__()
        self.cache_path = cache_path
        self.codex_home = codex_home
        self.state_db = state_db
        self.period = period
        self.refresh_interval = refresh_interval
        self.view = "overview"

    def compose(self) -> ComposeResult:
        """Reserve stable regions so refreshes update content without reshaping the UI."""
        with VerticalScroll(id="dashboard"):
            yield Static(id="tabs", classes="tabs")
            yield Static(id="summary", classes="panel full")
            yield Static(id="content", classes="panel full")
        yield Footer()

    def on_mount(self) -> None:
        """Load data immediately because the dashboard is an operational status screen."""
        self.update_layout_class()
        self.refresh_dashboard()
        self.set_interval(self.refresh_interval, self.refresh_dashboard)

    def on_resize(self) -> None:
        """Adapt density when the terminal crosses the wide-layout threshold."""
        self.update_layout_class()

    def action_refresh(self) -> None:
        """Let users force a read after running Codex in another terminal."""
        self.refresh_dashboard()

    def action_set_period(self, period: str) -> None:
        """Make period changes recompute the report instead of filtering stale panels."""
        self.period = period
        self.refresh_dashboard()

    def action_set_view(self, view: str) -> None:
        """Keep reliability analysis available without leaving the dashboard."""
        self.view = view
        self.refresh_dashboard()

    def update_layout_class(self) -> None:
        """Switch layout strategy based on scanability rather than fixed terminal sizes."""
        self.set_class(self.size.width < 120, "narrow")

    def refresh_dashboard(self) -> None:
        """Ingest before rendering so the UI follows Codex's append-only logs."""
        ingest(self.cache_path, codex_home=self.codex_home, state_db=self.state_db)
        data = snapshot(self.cache_path, self.period)
        parts = renderables(data, self.view)
        self.query_one("#tabs", Static).update(parts["tabs"])
        self.query_one("#summary", Static).update(parts["summary"])
        self.query_one("#content", Static).update(body(parts, self.size.width, self.view))


def render(data: dict[str, Any], width: int | None = None, view: str = "overview") -> Group:
    """Support screenshots and logs with the same panels used by the live TUI."""
    parts = renderables(data, view)
    return Group(parts["tabs"], parts["summary"], body(parts, width, view))


def body(parts: dict[str, Any], width: int | None, view: str) -> Group:
    """Route selected views without duplicating period and summary rendering."""
    if view == "shell-failures":
        return shell_failures_body(parts, width)
    return overview_body(parts, width)


def overview_body(parts: dict[str, Any], width: int | None) -> Group:
    """Keep the main view optimized for comparing usage across dimensions."""
    output = []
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


def shell_failures_body(parts: dict[str, Any], width: int | None) -> Group:
    """Give failures a focused view so reliability issues are not buried in totals."""
    if width is not None and width < 120:
        return Group(parts["failure-reasons"], parts["failure-commands"], parts["failure-details"])
    return Group(
        two_column_stack(parts["failure-reasons"], parts["failure-commands"]),
        parts["failure-details"],
    )


def renderables(data: dict[str, Any], view: str = "overview") -> dict[str, Any]:
    """Build panels from report data once so Textual and one-shot output agree."""
    parts = {
        "tabs": tabs(data["period"], view),
        "summary": summary_panel(data),
    }
    for widget_id, title, data_key, border, bar in SESSION_PANELS:
        parts[widget_id] = list_panel(title, data[data_key], count_name="sessions", border=border, bar=bar)
    for widget_id, title, data_key, border, bar, failure_colored in ACTIVITY_PANELS:
        parts[widget_id] = activity_panel(
            title,
            data[data_key],
            value_key="calls",
            border=border,
            bar=bar,
            failure_colored=failure_colored,
        )
    parts["performance"] = performance_panel(data["performance"], data["pricing"], data["period"])
    parts["failure-reasons"] = failure_reasons_panel(data["shell_failure_reasons"])
    parts["failure-commands"] = failure_commands_panel(data["shell_failure_commands"])
    parts["failure-details"] = failure_details_panel(data["shell_failures"])
    return parts


def two_column_stack(left: Group, right: Group) -> Table:
    """Keep wide terminals dense without coupling unrelated panel heights."""
    grid = Table.grid(expand=True)
    grid.add_column(ratio=1)
    grid.add_column(width=2)
    grid.add_column(ratio=1)
    grid.add_row(left, "", right)
    return grid


def summary_panel(data: dict[str, Any]) -> Panel:
    """Put the period's cost drivers in the first scan line."""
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


def tabs(active_period: str, active_view: str) -> Text:
    """Expose the important filters as visible keyboard affordances."""
    text = Text()
    for key, view, label in [("o", "overview", "Overview"), ("f", "shell-failures", "Shell Failures")]:
        if view == active_view:
            text.append(f"[{key}] {label}  ", style="bold #ffb86b")
        else:
            text.append(f"{label}  ", style="dim")
    text.append("|  ", style="dim")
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
    """Use a shared shape for session groupings so comparisons stay consistent."""
    if not rows:
        return empty_panel(title, "No Codex data for this period", border)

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
    """Rank operational activity by call volume while preserving output pressure."""
    if not rows:
        return empty_panel(title, "No activity for this period", border)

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
    return Panel(table, title=title, title_align="left", border_style=border, box=box.ROUNDED)


def failure_reasons_panel(rows: list[dict[str, Any]]) -> Panel:
    """Start failure analysis with causes instead of noisy individual commands."""
    if not rows:
        return empty_panel("Failure Reasons", "No failed shell commands for this period", "bright_red")

    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("reason", ratio=3, overflow="ellipsis")
    table.add_column("fail", justify="right", style="bright_red")
    table.add_column("cmds", justify="right")
    table.add_column("duration", justify="right", style="magenta")
    for row in rows:
        table.add_row(
            str(row["reason"]),
            fmt(row["failures"]),
            fmt(row["commands"]),
            duration(row["duration_ms"]),
        )
    return Panel(table, title="Failure Reasons", title_align="left", border_style="bright_red", box=box.ROUNDED)


def failure_commands_panel(rows: list[dict[str, Any]]) -> Panel:
    """Show which command families turn failure causes into repeated waste."""
    if not rows:
        return empty_panel("Failed Commands", "No failed shell commands for this period", "bright_red")

    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("command", ratio=2, overflow="ellipsis")
    table.add_column("reason", ratio=3, overflow="ellipsis")
    table.add_column("fail", justify="right", style="bright_red")
    table.add_column("exit", justify="right")
    max_value = max_failures(rows)
    for row in rows:
        table.add_row(
            label_with_bar(str(row["command"]), int(row["failures"] or 0), max_value, "bright_red"),
            str(row["reason"]),
            fmt(row["failures"]),
            str(row["exit_codes"] or ""),
        )
    return Panel(table, title="Failed Commands", title_align="left", border_style="bright_red", box=box.ROUNDED)


def failure_details_panel(rows: list[dict[str, Any]]) -> Panel:
    """Keep concrete recent examples available for debugging reliability patterns."""
    if not rows:
        return empty_panel("Recent Failed Shell Commands", "No failed shell commands for this period", "bright_red")

    table = Table(box=None, expand=True, padding=(0, 1))
    table.add_column("time", width=11)
    table.add_column("command", ratio=3, overflow="fold")
    table.add_column("reason", ratio=2, overflow="ellipsis")
    table.add_column("exit", justify="right")
    table.add_column("duration", justify="right", style="magenta")
    table.add_column("project", ratio=2, overflow="ellipsis")
    for row in rows:
        table.add_row(
            str(row["time"]),
            one_line(row["command_text"]),
            str(row["reason"]),
            str(row["exit_code"]),
            duration(row["duration_ms"]),
            str(row["project"]),
        )
    return Panel(table, title="Recent Failed Shell Commands", title_align="left", border_style="bright_red", box=box.ROUNDED)


def empty_panel(title: str, message: str, border: str) -> Panel:
    """Keep empty states readable instead of forcing them through dense tables."""
    return Panel(Text(message, style="dim"), title=title, title_align="left", border_style=border, box=box.ROUNDED)


def max_failures(rows: list[dict[str, Any]]) -> int:
    """Scale failure bars against the period's worst offender."""
    return max((int(row.get("failures") or 0) for row in rows), default=0)


def one_line(value: Any) -> str:
    """Preserve command text while making it fit terminal tables."""
    return " ".join(str(value).split())


def performance_panel(row: dict[str, Any], pricing: dict[str, Any], period: str) -> Panel:
    """Pair speed and estimated spend so productivity and cost stay connected."""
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
    """Make ranking visible without depending on color alone."""
    filled = int((value / max_value) * width) if max_value else 0
    text = Text()
    text.append("█" * filled, style=style)
    text.append("░" * (width - filled), style="#2f3747")
    text.append(" ")
    text.append(label, style=label_style)
    return text


def failure_style(row: dict[str, Any]) -> str:
    """Color shell commands by failure rate because raw counts hide reliability."""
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
    """Keep large terminal numbers readable without losing their relative scale."""
    number = int(value or 0)
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}K"
    return str(number)


def ms(value: Any) -> str:
    """Render latency in the unit people can compare at a glance."""
    number = int(value or 0)
    if number >= 1000:
        return f"{number / 1000:.1f}s"
    return f"{number}ms"


def duration(value: Any) -> str:
    """Use compact elapsed times so duration columns remain scannable."""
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
    """Show small API estimates without rounding them down to zero."""
    amount = float(value or 0)
    if amount >= 1:
        return f"${amount:,.2f}"
    if amount >= 0.01:
        return f"${amount:.4f}"
    return f"${amount:.6f}"
