"""Shape cached telemetry into stable report dictionaries for every output mode."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, time as day_time, timedelta
from pathlib import Path
from typing import Any

from .pricing import estimate_session_cost, estimate_sessions_cost
from .storage import open_cache


PERIODS = ("today", "7d", "30d", "month", "all")


def snapshot(cache_path: Path, period: str = "7d") -> dict[str, Any]:
    """Build one period-scoped report so every surface uses the same numbers."""
    if period not in PERIODS:
        raise ValueError(f"unknown period: {period}")

    conn = open_cache(cache_path)
    try:
        cutoff = period_start(period)
        sessions = session_rows(conn, cutoff)
        all_tools = tool_rows(conn, cutoff)
        all_shells = shell_rows(conn, cutoff)
        turns = turn_rows(conn, cutoff)
        failure_reasons = shell_failure_reason_rows(conn, cutoff)
        failure_commands = shell_failure_command_rows(conn, cutoff)
        failures = shell_failure_rows(conn, cutoff)
    finally:
        conn.close()

    return {
        "period": period,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "totals": totals(sessions, all_tools, all_shells, turns),
        "daily": daily_sessions(sessions),
        "projects": grouped_sessions(sessions, lambda row: row["project"] or "<unknown>"),
        "task_types": grouped_sessions(sessions, lambda row: row["task_type"] or "unknown"),
        "models": grouped_sessions(sessions, lambda row: row["model"] or row["model_provider"] or "<unknown>"),
        "tools": core_tool_rows(all_tools),
        "mcp_servers": mcp_rows(all_tools),
        "shell_commands": all_shells[:12],
        "shell_failure_reasons": failure_reasons,
        "shell_failure_commands": failure_commands,
        "shell_failures": failures,
        "performance": performance(turns, all_shells),
        "pricing": estimate_sessions_cost(sessions),
    }


def period_start(period: str) -> float:
    """Keep period filters consistent across dashboard panels and JSON output."""
    now = datetime.now().astimezone()
    if period == "all":
        return 0.0
    if period == "today":
        return datetime.combine(now.date(), day_time.min, tzinfo=now.tzinfo).timestamp()
    if period == "7d":
        return (now - timedelta(days=7)).timestamp()
    if period == "30d":
        return (now - timedelta(days=30)).timestamp()
    if period == "month":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    raise ValueError(f"unknown period: {period}")


def session_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Join session totals once so groupings share the same token math."""
    query = """
        WITH event_totals AS (
            SELECT
                session_id,
                SUM(delta_input_tokens) AS input_tokens,
                SUM(delta_cached_input_tokens) AS cached_input_tokens,
                SUM(delta_output_tokens) AS output_tokens,
                SUM(delta_reasoning_output_tokens) AS reasoning_output_tokens,
                SUM(delta_total_tokens) AS event_total_tokens
            FROM token_events
            GROUP BY session_id
        ),
        turn_totals AS (
            SELECT
                session_id,
                SUM(COALESCE(duration_ms, 0)) AS duration_ms
            FROM turns
            GROUP BY session_id
        )
        SELECT
            s.id,
            s.project,
            s.title,
            s.task_type,
            s.model,
            s.model_provider,
            s.started_at,
            s.updated_at,
            s.state_tokens,
            COALESCE(e.input_tokens, 0) AS input_tokens,
            COALESCE(e.cached_input_tokens, 0) AS cached_input_tokens,
            COALESCE(e.output_tokens, 0) AS output_tokens,
            COALESCE(e.reasoning_output_tokens, 0) AS reasoning_output_tokens,
            COALESCE(e.event_total_tokens, 0) AS event_total_tokens,
            COALESCE(t.duration_ms, 0) AS duration_ms
        FROM sessions AS s
        LEFT JOIN event_totals AS e ON e.session_id = s.id
        LEFT JOIN turn_totals AS t ON t.session_id = s.id
        WHERE COALESCE(s.updated_at, s.started_at, 0) >= ?
        ORDER BY COALESCE(s.updated_at, s.started_at, 0) DESC
    """
    rows = []
    for row in conn.execute(query, (cutoff,)):
        item = dict(row)
        item["total_tokens"] = max(int(item["state_tokens"] or 0), int(item["event_total_tokens"] or 0))
        rows.append(item)
    return rows


def tool_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Surface tool pressure so users can see which integrations expand context."""
    query = """
        SELECT
            t.name,
            COUNT(*) AS calls,
            SUM(t.output_chars) AS output_chars,
            SUM(t.output_tokens_est) AS output_tokens_est
        FROM tool_calls AS t
        JOIN sessions AS s ON s.id = t.session_id
        WHERE COALESCE(t.ts, s.updated_at, s.started_at, 0) >= ?
        GROUP BY t.name
        ORDER BY calls DESC, output_tokens_est DESC
    """
    return fetch_rows(conn, query, cutoff)


def shell_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Summarize command families so reliability and output pressure are visible."""
    query = """
        SELECT
            COALESCE(command_head, '<unknown>') AS command,
            COUNT(*) AS calls,
            SUM(COALESCE(duration_ms, 0)) AS duration_ms,
            SUM(output_chars) AS output_chars,
            SUM(output_tokens_est) AS output_tokens_est,
            SUM(CASE WHEN exit_code IS NOT NULL AND exit_code != 0 THEN 1 ELSE 0 END) AS failures
        FROM shell_commands AS c
        JOIN sessions AS s ON s.id = c.session_id
        WHERE COALESCE(c.ts, s.updated_at, s.started_at, 0) >= ?
        GROUP BY COALESCE(command_head, '<unknown>')
        ORDER BY calls DESC, output_tokens_est DESC
    """
    return fetch_rows(conn, query, cutoff)


def shell_failure_reason_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Show why shell work failed before users inspect individual commands."""
    query = """
        SELECT
            COALESCE(failure_reason, '<unknown>') AS reason,
            COUNT(*) AS failures,
            COUNT(DISTINCT COALESCE(command_head, '<unknown>')) AS commands,
            SUM(COALESCE(duration_ms, 0)) AS duration_ms,
            SUM(output_tokens_est) AS output_tokens_est
        FROM shell_commands AS c
        JOIN sessions AS s ON s.id = c.session_id
        WHERE COALESCE(c.ts, s.updated_at, s.started_at, 0) >= ?
          AND c.exit_code IS NOT NULL
          AND c.exit_code != 0
        GROUP BY COALESCE(failure_reason, '<unknown>')
        ORDER BY failures DESC, output_tokens_est DESC
        LIMIT 10
    """
    return fetch_rows(conn, query, cutoff)


def shell_failure_command_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Connect failure categories back to the command families causing them."""
    query = """
        SELECT
            COALESCE(command_head, '<unknown>') AS command,
            COALESCE(failure_reason, '<unknown>') AS reason,
            GROUP_CONCAT(DISTINCT exit_code) AS exit_codes,
            COUNT(*) AS failures,
            SUM(COALESCE(duration_ms, 0)) AS duration_ms,
            SUM(output_tokens_est) AS output_tokens_est
        FROM shell_commands AS c
        JOIN sessions AS s ON s.id = c.session_id
        WHERE COALESCE(c.ts, s.updated_at, s.started_at, 0) >= ?
          AND c.exit_code IS NOT NULL
          AND c.exit_code != 0
        GROUP BY COALESCE(command_head, '<unknown>'), COALESCE(failure_reason, '<unknown>')
        ORDER BY failures DESC, output_tokens_est DESC
        LIMIT 12
    """
    return fetch_rows(conn, query, cutoff)


def shell_failure_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Keep recent failed commands inspectable without storing raw command output."""
    query = """
        SELECT
            c.ts,
            COALESCE(c.command_head, '<unknown>') AS command,
            COALESCE(c.failure_reason, '<unknown>') AS reason,
            c.exit_code,
            c.status,
            COALESCE(c.duration_ms, 0) AS duration_ms,
            COALESCE(s.project, c.cwd, '<unknown>') AS project,
            COALESCE(c.command, '<unknown>') AS command_text
        FROM shell_commands AS c
        JOIN sessions AS s ON s.id = c.session_id
        WHERE COALESCE(c.ts, s.updated_at, s.started_at, 0) >= ?
          AND c.exit_code IS NOT NULL
          AND c.exit_code != 0
        ORDER BY COALESCE(c.ts, s.updated_at, s.started_at, 0) DESC
        LIMIT 20
    """
    rows = fetch_rows(conn, query, cutoff)
    for row in rows:
        row["time"] = time_label(row["ts"])
    return rows


def turn_rows(conn: sqlite3.Connection, cutoff: float) -> list[dict[str, Any]]:
    """Expose turn latency so performance can be compared with token spend."""
    query = """
        SELECT duration_ms, time_to_first_token_ms, status
        FROM turns
        WHERE COALESCE(completed_at, started_at, 0) >= ?
    """
    return fetch_rows(conn, query, cutoff)


def totals(
    sessions: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    shells: list[dict[str, Any]],
    turns: list[dict[str, Any]],
) -> dict[str, int]:
    """Provide the headline numbers used by every report surface."""
    return {
        "sessions": len(sessions),
        "turns": len(turns),
        "total_tokens": sum_int(sessions, "total_tokens"),
        "input_tokens": sum_int(sessions, "input_tokens"),
        "cached_input_tokens": sum_int(sessions, "cached_input_tokens"),
        "output_tokens": sum_int(sessions, "output_tokens"),
        "reasoning_output_tokens": sum_int(sessions, "reasoning_output_tokens"),
        "tool_calls": sum_int(tools, "calls"),
        "shell_commands": sum_int(shells, "calls"),
        "shell_duration_ms": sum_int(shells, "duration_ms"),
        "cache_hit_percent": cache_hit_percent(sessions),
    }


def mcp_rows(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Separate MCP/plugin servers because they represent external integrations."""
    rows = []
    for row in tools:
        name = str(row["name"])
        if name.startswith("mcp__"):
            server = name.split("__", 2)[1] if "__" in name else name
        elif name.startswith("plugin_"):
            server = name.split("_", 2)[1] if "_" in name else name
        else:
            continue
        rows.append({**row, "name": server})
    return sorted(rows, key=lambda item: (-int(item["calls"] or 0), item["name"]))[:8]


def core_tool_rows(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the core tool panel focused on built-in Codex activity."""
    return [row for row in tools if not is_external_tool(str(row["name"]))][:12]


def is_external_tool(name: str) -> bool:
    """Recognize integrations that deserve their own dashboard grouping."""
    return name.startswith("mcp__") or name.startswith("plugin_")


def cache_hit_percent(sessions: list[dict[str, Any]]) -> int:
    """Show whether reuse is reducing billable input pressure."""
    input_tokens = sum_int(sessions, "input_tokens")
    if input_tokens == 0:
        return 0
    return int((sum_int(sessions, "cached_input_tokens") / input_tokens) * 100)


def grouped_sessions(
    sessions: list[dict[str, Any]],
    key_func: Any,
    *,
    limit: int = 10,
    sort_key: Any | None = None,
) -> list[dict[str, Any]]:
    """Share grouping math so panels cannot disagree on tokens, cost, or duration."""
    groups: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "tokens": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "estimated_total_usd": 0.0,
            "duration_ms": 0,
            "sessions": 0,
        }
    )
    for row in sessions:
        key = key_func(row)
        price = estimate_session_cost(row)
        groups[key]["name"] = key
        groups[key]["tokens"] += int(row["total_tokens"] or 0)
        groups[key]["input_tokens"] += int(row["input_tokens"] or 0)
        groups[key]["output_tokens"] += int(row["output_tokens"] or 0)
        groups[key]["estimated_total_usd"] += price["total_usd"] if price else 0
        groups[key]["duration_ms"] += int(row["duration_ms"] or 0)
        groups[key]["sessions"] += 1
    for row in groups.values():
        row["estimated_total_usd"] = round(row["estimated_total_usd"], 6)
    sort_key = sort_key or cost_sort_key
    return sorted(groups.values(), key=sort_key)[:limit]


def daily_sessions(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep day rows chronological because daily activity is read as a timeline."""
    rows = grouped_sessions(
        sessions,
        lambda row: day_key(row["updated_at"] or row["started_at"]),
        limit=max(len(sessions), 31),
        sort_key=lambda row: row["name"],
    )
    for row in rows:
        row["name"] = compact_day_label(row["name"])
    return rows[-31:]


def cost_sort_key(row: dict[str, Any]) -> tuple[float, int, str]:
    """Prioritize the groups most responsible for estimated spend."""
    return (-row["estimated_total_usd"], -row["tokens"], row["name"])


def day_key(timestamp: float | None) -> str:
    """Sort days by full date while allowing compact display labels later."""
    if not timestamp:
        return "9999-99-99"
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")


def compact_day_label(value: str) -> str:
    """Keep daily labels dense enough for terminal panels."""
    if value == "9999-99-99":
        return "<unknown>"
    return value[5:]


def time_label(timestamp: float | None) -> str:
    """Make failed-command timestamps readable in narrow terminal tables."""
    if not timestamp:
        return "<unknown>"
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M")


def performance(turns: list[dict[str, Any]], shells: list[dict[str, Any]]) -> dict[str, int]:
    """Summarize responsiveness and shell reliability alongside usage."""
    durations = [int(row["duration_ms"]) for row in turns if row.get("duration_ms") is not None]
    ttft = [int(row["time_to_first_token_ms"]) for row in turns if row.get("time_to_first_token_ms") is not None]
    return {
        "completed_turns": sum(1 for row in turns if row.get("status") == "completed"),
        "avg_turn_ms": average(durations),
        "avg_time_to_first_token_ms": average(ttft),
        "shell_duration_ms": sum_int(shells, "duration_ms"),
        "failed_shell_commands": sum_int(shells, "failures"),
    }


def average(values: list[int]) -> int:
    """Use zero instead of exceptions for empty periods."""
    return int(sum(values) / len(values)) if values else 0


def sum_int(rows: list[dict[str, Any]], key: str) -> int:
    """Centralize tolerant integer aggregation for sparse SQLite rows."""
    return sum(int(row.get(key) or 0) for row in rows)


def fetch_rows(conn: sqlite3.Connection, query: str, *params: Any) -> list[dict[str, Any]]:
    """Keep report functions focused on SQL intent instead of row conversion."""
    return [dict(row) for row in conn.execute(query, params)]
