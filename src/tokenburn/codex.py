"""Convert Codex's local append-only records into dashboard-ready metrics.

Codex already records enough local state to understand usage, cost drivers, and
tool behavior. This module derives that view incrementally so TokenBurn can
refresh quickly without retaining raw transcripts or command output.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from .classify import classify_task
from .paths import codex_home as default_codex_home
from .storage import open_cache, reset_file


ROLLUP_ID = re.compile(
    r"rollout-.*-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$"
)
SYNTHETIC_TOOL_EVENTS = {
    "patch_apply_end": ("apply_patch", "custom"),
    "web_search_end": ("web_search", "function"),
    "view_image_tool_call": ("view_image", "function"),
}


@dataclass(frozen=True)
class ThreadMeta:
    """Preserve state-database context that session JSONL events may not repeat."""

    id: str
    path: Path
    created_at: float | None = None
    updated_at: float | None = None
    project: str | None = None
    title: str | None = None
    model: str | None = None
    model_provider: str | None = None
    cli_version: str | None = None
    source: str | None = None
    reasoning_effort: str | None = None
    tokens_used: int = 0


@dataclass(frozen=True)
class IngestStats:
    """Report refresh work so callers can distinguish new data from cached data."""

    files_seen: int = 0
    files_changed: int = 0
    lines_read: int = 0
    sessions_seen: int = 0


def ingest(
    cache_path: Path,
    codex_home: Path | None = None,
    state_db: Path | None = None,
) -> IngestStats:
    """Refresh derived metrics from the Codex data sources already on disk."""
    home = (codex_home or default_codex_home()).expanduser()
    db_path = (state_db or home / "state_5.sqlite").expanduser()
    thread_meta = load_thread_meta(db_path)
    files = sorted(candidate_session_files(home, thread_meta.values()))

    stats = IngestStats(files_seen=len(files), sessions_seen=len(thread_meta))
    conn = open_cache(cache_path)
    try:
        with conn:
            for meta in thread_meta.values():
                if meta.path.exists():
                    upsert_session(conn, meta)

            changed = 0
            lines = 0
            for path in files:
                file_lines = process_session_file(conn, path, thread_meta.get(str(path)))
                if file_lines:
                    changed += 1
                    lines += file_lines
            stats = IngestStats(
                files_seen=len(files),
                files_changed=changed,
                lines_read=lines,
                sessions_seen=len(thread_meta),
            )
    finally:
        conn.close()
    return stats


def load_thread_meta(state_db: Path) -> dict[str, ThreadMeta]:
    """Use Codex's state database to recover metadata missing from rollout files."""
    if not state_db.exists():
        return {}

    query = """
        SELECT id, rollout_path, created_at, updated_at, cwd, title, model,
               model_provider, cli_version, source, reasoning_effort, tokens_used
        FROM threads
        WHERE rollout_path IS NOT NULL AND rollout_path != ''
    """
    try:
        with closing(sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query).fetchall()
    except sqlite3.Error:
        return {}

    meta = {}
    for row in rows:
        path = Path(row["rollout_path"]).expanduser()
        item = ThreadMeta(
            id=row["id"],
            path=path,
            created_at=to_epoch(row["created_at"]),
            updated_at=to_epoch(row["updated_at"]),
            project=row["cwd"],
            title=row["title"],
            model=row["model"],
            model_provider=row["model_provider"],
            cli_version=row["cli_version"],
            source=row["source"],
            reasoning_effort=row["reasoning_effort"],
            tokens_used=int(row["tokens_used"] or 0),
        )
        meta[str(path)] = item
    return meta


def candidate_session_files(home: Path, metas: Any) -> set[Path]:
    """Watch both indexed threads and loose rollouts so no session is silently missed."""
    paths = {meta.path for meta in metas if meta.path.exists()}
    sessions = home / "sessions"
    if sessions.exists():
        paths.update(sessions.glob("**/*.jsonl"))
    return paths


def process_session_file(
    conn: sqlite3.Connection,
    path: Path,
    meta: ThreadMeta | None = None,
) -> int:
    """Read only changed rollout lines so dashboard refresh stays cheap."""
    stat = path.stat()
    row = conn.execute("SELECT * FROM file_state WHERE path = ?", (str(path),)).fetchone()
    if row and row["size"] == stat.st_size and row["mtime_ns"] == stat.st_mtime_ns:
        return 0

    offset = int(row["offset"]) if row else 0
    line_no = int(row["line_no"]) if row else 0
    session_id = (meta.id if meta else None) or (row["session_id"] if row else None) or guess_session_id(path)
    turn_id = row["turn_id"] if row else None

    if row and stat.st_size <= offset:
        reset_file(conn, path)
        offset = 0
        line_no = 0
        turn_id = None

    if session_id and not meta:
        session_id = upsert_session(
            conn,
            ThreadMeta(id=session_id, path=path, created_at=to_epoch_from_file(path), updated_at=stat.st_mtime),
        )
    elif meta:
        session_id = upsert_session(conn, meta)

    lines_read = 0
    token_totals: dict[tuple[str, str | None], dict[str, int]] = {}
    with path.open("rb") as handle:
        handle.seek(offset)
        for raw in handle:
            line_no += 1
            lines_read += 1
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                continue

            payload = item.get("payload") or {}
            event_ts = to_epoch(item.get("timestamp"))
            top_type = item.get("type")
            payload_type = payload.get("type")

            if top_type == "session_meta":
                session_id = upsert_session_from_payload(conn, path, payload, stat.st_mtime)
                continue

            if not session_id:
                continue

            if top_type == "turn_context":
                turn_id = payload.get("turn_id") or turn_id
                update_session_context(conn, session_id, payload)
                continue

            if payload_type == "task_started":
                turn_id = payload.get("turn_id") or turn_id
                upsert_turn(conn, session_id, path, turn_id, started_at=to_epoch(payload.get("started_at")))
            elif payload_type in {"task_complete", "turn_aborted"}:
                turn_id = payload.get("turn_id") or turn_id
                upsert_turn(
                    conn,
                    session_id,
                    path,
                    turn_id,
                    completed_at=to_epoch(payload.get("completed_at")),
                    duration_ms=payload.get("duration_ms"),
                    time_to_first_token_ms=payload.get("time_to_first_token_ms"),
                    status="completed" if payload_type == "task_complete" else payload.get("reason", "aborted"),
                )
                if payload_type == "task_complete":
                    update_last_message_chars(conn, session_id, payload.get("last_agent_message"))
            elif payload_type == "agent_message":
                update_last_message_chars(conn, session_id, payload.get("message"))
            elif payload_type == "token_count":
                record_token_count(
                    conn,
                    session_id,
                    turn_id,
                    path,
                    line_no,
                    event_ts,
                    payload.get("info"),
                    token_totals,
                )
            elif payload_type in {"function_call", "custom_tool_call"}:
                name = str(payload.get("name") or "unknown")
                call_id = str(payload.get("call_id") or f"{line_no}:{name}")
                kind = "custom" if payload_type == "custom_tool_call" else "function"
                raw_input = payload.get("input") if kind == "custom" else payload.get("arguments")
                record_tool_call(conn, session_id, turn_id, path, event_ts, call_id, name, kind, raw_input)
                if name == "exec_command":
                    record_shell_start(conn, session_id, turn_id, path, event_ts, call_id, raw_input)
            elif payload_type in {"function_call_output", "custom_tool_call_output"}:
                kind = "custom" if payload_type == "custom_tool_call_output" else "function"
                update_tool_output(conn, session_id, str(payload.get("call_id")), kind, payload.get("output"))
            elif payload_type == "exec_command_end":
                record_shell_end(conn, session_id, path, payload, event_ts)
            elif payload_type in SYNTHETIC_TOOL_EVENTS:
                name, kind = SYNTHETIC_TOOL_EVENTS[payload_type]
                call_id = str(payload.get("call_id") or f"{line_no}:{name}")
                record_tool_call(conn, session_id, turn_id, path, event_ts, call_id, name, kind, "")
                if payload_type == "patch_apply_end":
                    update_tool_output(conn, session_id, call_id, kind, payload.get("stdout") or payload.get("stderr"))

    conn.execute(
        """
        INSERT INTO file_state(path, size, mtime_ns, offset, line_no, session_id, turn_id, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            size = excluded.size,
            mtime_ns = excluded.mtime_ns,
            offset = excluded.offset,
            line_no = excluded.line_no,
            session_id = excluded.session_id,
            turn_id = excluded.turn_id,
            updated_at = excluded.updated_at
        """,
        (str(path), stat.st_size, stat.st_mtime_ns, stat.st_size, line_no, session_id, turn_id, time.time()),
    )
    if session_id:
        refresh_task_type(conn, session_id)
    return lines_read


def upsert_session(conn: sqlite3.Connection, meta: ThreadMeta) -> str:
    """Keep the best-known session metadata as state and rollout records converge."""
    source_path = str(meta.path)
    project = optional_text(meta.project)
    title = optional_text(meta.title)
    model = optional_text(meta.model)
    model_provider = optional_text(meta.model_provider)
    cli_version = optional_text(meta.cli_version)
    source = optional_text(meta.source)
    reasoning_effort = optional_text(meta.reasoning_effort)

    by_path = conn.execute("SELECT * FROM sessions WHERE source_path = ?", (source_path,)).fetchone()
    if by_path:
        canonical_id = str(by_path["id"])
        title_changed = title is not None and title != by_path["title"]
        task_type = classify_task(title) if title_changed else by_path["task_type"]
        next_values = {
            "started_at": coalesce(meta.created_at, by_path["started_at"]),
            "updated_at": coalesce(meta.updated_at, by_path["updated_at"]),
            "project": coalesce(project, by_path["project"]),
            "title": coalesce(title, by_path["title"]),
            "task_type": task_type,
            "model": coalesce(model, by_path["model"]),
            "model_provider": coalesce(model_provider, by_path["model_provider"]),
            "cli_version": coalesce(cli_version, by_path["cli_version"]),
            "source": coalesce(source, by_path["source"]),
            "reasoning_effort": coalesce(reasoning_effort, by_path["reasoning_effort"]),
            "state_tokens": max(meta.tokens_used, int(by_path["state_tokens"] or 0)),
        }
        if session_matches(by_path, next_values):
            return canonical_id

        conn.execute(
            """
            UPDATE sessions
            SET started_at = COALESCE(?, started_at),
                updated_at = COALESCE(?, updated_at),
                project = COALESCE(?, project),
                title = COALESCE(?, title),
                task_type = CASE WHEN ? IS NOT NULL THEN ? ELSE task_type END,
                model = COALESCE(?, model),
                model_provider = COALESCE(?, model_provider),
                cli_version = COALESCE(?, cli_version),
                source = COALESCE(?, source),
                reasoning_effort = COALESCE(?, reasoning_effort),
                state_tokens = MAX(?, state_tokens)
            WHERE id = ?
            """,
            (
                meta.created_at,
                meta.updated_at,
                project,
                title,
                title,
                next_values["task_type"],
                model,
                model_provider,
                cli_version,
                source,
                reasoning_effort,
                meta.tokens_used,
                canonical_id,
            ),
        )
        return canonical_id

    task_type = classify_task(title)
    conn.execute(
        """
        INSERT INTO sessions(
            id, source_path, started_at, updated_at, project, title, task_type,
            model, model_provider, cli_version, source, reasoning_effort, state_tokens
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            source_path = excluded.source_path,
            started_at = COALESCE(excluded.started_at, sessions.started_at),
            updated_at = COALESCE(excluded.updated_at, sessions.updated_at),
            project = COALESCE(excluded.project, sessions.project),
            title = COALESCE(excluded.title, sessions.title),
            model = COALESCE(excluded.model, sessions.model),
            model_provider = COALESCE(excluded.model_provider, sessions.model_provider),
            cli_version = COALESCE(excluded.cli_version, sessions.cli_version),
            source = COALESCE(excluded.source, sessions.source),
            reasoning_effort = COALESCE(excluded.reasoning_effort, sessions.reasoning_effort),
            task_type = CASE
                WHEN excluded.title IS NOT NULL THEN excluded.task_type
                ELSE sessions.task_type
            END,
            state_tokens = MAX(excluded.state_tokens, sessions.state_tokens)
        """,
        (
            meta.id,
            source_path,
            meta.created_at,
            meta.updated_at,
            project,
            title,
            task_type,
            model,
            model_provider,
            cli_version,
            source,
            reasoning_effort,
            meta.tokens_used,
        ),
    )
    return meta.id


def coalesce(value: Any, fallback: Any) -> Any:
    """Mirror SQLite's COALESCE so unchanged metadata can skip a write."""
    return fallback if value is None else value


def session_matches(row: sqlite3.Row, values: dict[str, Any]) -> bool:
    """Tell warm refreshes when state metadata would leave a row unchanged."""
    return all(row[key] == value for key, value in values.items())


def upsert_session_from_payload(
    conn: sqlite3.Connection,
    path: Path,
    payload: dict[str, Any],
    fallback_updated_at: float,
) -> str:
    """Create a session from rollout metadata when the state database is unavailable."""
    session_id = str(payload.get("id") or guess_session_id(path))
    return upsert_session(
        conn,
        ThreadMeta(
            id=session_id,
            path=path,
            created_at=to_epoch(payload.get("timestamp")),
            updated_at=fallback_updated_at,
            project=payload.get("cwd"),
            model_provider=payload.get("model_provider"),
            cli_version=payload.get("cli_version"),
            source=payload.get("source"),
        ),
    )


def update_session_context(conn: sqlite3.Connection, session_id: str, payload: dict[str, Any]) -> None:
    """Capture turn context because it carries model and project identity."""
    conn.execute(
        """
        UPDATE sessions
        SET project = COALESCE(?, project),
            model = COALESCE(?, model),
            reasoning_effort = COALESCE(?, reasoning_effort)
        WHERE id = ?
        """,
        (payload.get("cwd"), payload.get("model"), payload.get("effort"), session_id),
    )


def upsert_turn(
    conn: sqlite3.Connection,
    session_id: str,
    path: Path,
    turn_id: str | None,
    *,
    started_at: float | None = None,
    completed_at: float | None = None,
    duration_ms: int | None = None,
    time_to_first_token_ms: int | None = None,
    status: str | None = None,
) -> None:
    """Track turn timing so cost can be compared with responsiveness."""
    if not turn_id:
        return
    conn.execute(
        """
        INSERT INTO turns(
            id, session_id, source_path, started_at, completed_at,
            duration_ms, time_to_first_token_ms, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            started_at = COALESCE(excluded.started_at, turns.started_at),
            completed_at = COALESCE(excluded.completed_at, turns.completed_at),
            duration_ms = COALESCE(excluded.duration_ms, turns.duration_ms),
            time_to_first_token_ms = COALESCE(excluded.time_to_first_token_ms, turns.time_to_first_token_ms),
            status = COALESCE(excluded.status, turns.status)
        """,
        (
            turn_id,
            session_id,
            str(path),
            started_at,
            completed_at,
            duration_ms,
            time_to_first_token_ms,
            status,
        ),
    )


def record_token_count(
    conn: sqlite3.Connection,
    session_id: str,
    turn_id: str | None,
    path: Path,
    line_no: int,
    ts: float | None,
    info: dict[str, Any] | None,
    token_totals: dict[tuple[str, str | None], dict[str, int]] | None = None,
) -> None:
    """Store token deltas so repeated Codex snapshots do not overcount usage."""
    if not info:
        return
    totals = info.get("total_token_usage") or info.get("last_token_usage") or {}
    current = {
        "input_tokens": int(totals.get("input_tokens") or 0),
        "cached_input_tokens": int(totals.get("cached_input_tokens") or 0),
        "output_tokens": int(totals.get("output_tokens") or 0),
        "reasoning_output_tokens": int(totals.get("reasoning_output_tokens") or 0),
        "total_tokens": int(totals.get("total_tokens") or 0),
    }
    token_key = (session_id, turn_id)
    previous = token_totals.get(token_key) if token_totals is not None else None
    if previous is None:
        previous = previous_token_totals(conn, session_id, turn_id)
    delta = {key: max(0, value - previous.get(key, 0)) for key, value in current.items()}
    conn.execute(
        """
        INSERT OR IGNORE INTO token_events(
            session_id, turn_id, source_path, line_no, ts,
            input_tokens, cached_input_tokens, output_tokens, reasoning_output_tokens, total_tokens,
            delta_input_tokens, delta_cached_input_tokens, delta_output_tokens,
            delta_reasoning_output_tokens, delta_total_tokens
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            turn_id,
            str(path),
            line_no,
            ts,
            current["input_tokens"],
            current["cached_input_tokens"],
            current["output_tokens"],
            current["reasoning_output_tokens"],
            current["total_tokens"],
            delta["input_tokens"],
            delta["cached_input_tokens"],
            delta["output_tokens"],
            delta["reasoning_output_tokens"],
            delta["total_tokens"],
        ),
    )
    if token_totals is not None:
        token_totals[token_key] = current


def previous_token_totals(conn: sqlite3.Connection, session_id: str, turn_id: str | None) -> dict[str, int]:
    """Anchor each token snapshot to the prior one for stable incremental totals."""
    row = conn.execute(
        """
        SELECT input_tokens, cached_input_tokens, output_tokens, reasoning_output_tokens, total_tokens
        FROM token_events
        WHERE session_id = ? AND ((? IS NULL AND turn_id IS NULL) OR turn_id = ?)
        ORDER BY id DESC
        LIMIT 1
        """,
        (session_id, turn_id, turn_id),
    ).fetchone()
    return dict(row) if row else {}


def record_tool_call(
    conn: sqlite3.Connection,
    session_id: str,
    turn_id: str | None,
    path: Path,
    ts: float | None,
    call_id: str,
    name: str,
    kind: str,
    raw_input: Any,
) -> None:
    """Count tool pressure because tool use explains both latency and context growth."""
    conn.execute(
        """
        INSERT INTO tool_calls(session_id, call_id, source_path, turn_id, ts, name, kind, status, input_chars)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(session_id, call_id, kind) DO UPDATE SET
            turn_id = COALESCE(excluded.turn_id, tool_calls.turn_id),
            ts = COALESCE(excluded.ts, tool_calls.ts),
            name = excluded.name,
            status = COALESCE(excluded.status, tool_calls.status),
            input_chars = MAX(excluded.input_chars, tool_calls.input_chars)
        """,
        (session_id, call_id, str(path), turn_id, ts, name, kind, "started", text_len(raw_input)),
    )


def update_tool_output(
    conn: sqlite3.Connection,
    session_id: str,
    call_id: str,
    kind: str,
    output: Any,
) -> None:
    """Keep output size estimates without retaining potentially sensitive output."""
    output_chars = text_len(output)
    conn.execute(
        """
        UPDATE tool_calls
        SET status = 'completed',
            output_chars = MAX(output_chars, ?),
            output_tokens_est = MAX(output_tokens_est, ?)
        WHERE session_id = ? AND call_id = ? AND kind = ?
        """,
        (output_chars, estimate_tokens(output_chars), session_id, call_id, kind),
    )


def record_shell_start(
    conn: sqlite3.Connection,
    session_id: str,
    turn_id: str | None,
    path: Path,
    ts: float | None,
    call_id: str,
    raw_input: Any,
) -> None:
    """Associate exec_command tool calls with shell-command breakdowns."""
    command = command_from_arguments(raw_input)
    conn.execute(
        """
        INSERT INTO shell_commands(session_id, call_id, source_path, turn_id, ts, command, command_head, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(session_id, call_id) DO UPDATE SET
            turn_id = COALESCE(excluded.turn_id, shell_commands.turn_id),
            ts = COALESCE(excluded.ts, shell_commands.ts),
            command = COALESCE(excluded.command, shell_commands.command),
            command_head = COALESCE(excluded.command_head, shell_commands.command_head),
            status = COALESCE(excluded.status, shell_commands.status)
        """,
        (session_id, call_id, str(path), turn_id, ts, command, command_head(command), "started"),
    )


def record_shell_end(
    conn: sqlite3.Connection,
    session_id: str,
    path: Path,
    payload: dict[str, Any],
    ts: float | None,
) -> None:
    """Capture command outcomes so failures and runtime hotspots are visible."""
    call_id = str(payload.get("call_id") or "")
    command = command_from_end_event(payload) or None
    output = shell_output(payload)
    output_chars = text_len(payload.get("aggregated_output")) + text_len(payload.get("stdout")) + text_len(payload.get("stderr"))
    duration_ms = duration_to_ms(payload.get("duration"))
    conn.execute(
        """
        INSERT INTO shell_commands(
            session_id, call_id, source_path, turn_id, ts, cwd, command, command_head,
            status, exit_code, failure_reason, duration_ms, output_chars, output_tokens_est
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(session_id, call_id) DO UPDATE SET
            cwd = COALESCE(excluded.cwd, shell_commands.cwd),
            command = COALESCE(shell_commands.command, excluded.command),
            command_head = COALESCE(shell_commands.command_head, excluded.command_head),
            status = COALESCE(excluded.status, shell_commands.status),
            exit_code = COALESCE(excluded.exit_code, shell_commands.exit_code),
            failure_reason = COALESCE(excluded.failure_reason, shell_commands.failure_reason),
            duration_ms = COALESCE(excluded.duration_ms, shell_commands.duration_ms),
            output_chars = MAX(excluded.output_chars, shell_commands.output_chars),
            output_tokens_est = MAX(excluded.output_tokens_est, shell_commands.output_tokens_est)
        """,
        (
            session_id,
            call_id,
            str(path),
            payload.get("turn_id"),
            ts,
            payload.get("cwd"),
            command,
            command_head(command),
            payload.get("status"),
            payload.get("exit_code"),
            shell_failure_reason(command, payload.get("status"), payload.get("exit_code"), output),
            duration_ms,
            output_chars,
            estimate_tokens(output_chars),
        ),
    )
    update_tool_output(conn, session_id, call_id, "function", payload.get("aggregated_output"))


def update_last_message_chars(conn: sqlite3.Connection, session_id: str, message: Any) -> None:
    """Retain response size pressure without storing assistant message text."""
    conn.execute(
        "UPDATE sessions SET last_agent_message_chars = MAX(last_agent_message_chars, ?) WHERE id = ?",
        (text_len(message), session_id),
    )


def refresh_task_type(conn: sqlite3.Connection, session_id: str) -> None:
    """Reclassify sessions when later tool use clarifies the work type."""
    session = conn.execute("SELECT title FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if not session:
        return
    rows = conn.execute(
        "SELECT name, COUNT(*) AS count FROM tool_calls WHERE session_id = ? GROUP BY name",
        (session_id,),
    ).fetchall()
    conn.execute(
        "UPDATE sessions SET task_type = ? WHERE id = ?",
        (classify_task(session["title"], {row["name"]: row["count"] for row in rows}), session_id),
    )


def guess_session_id(path: Path) -> str:
    """Fall back to rollout filenames when Codex metadata is incomplete."""
    match = ROLLUP_ID.search(path.name)
    if match:
        return match.group(1)
    return path.stem


def to_epoch(value: Any) -> float | None:
    """Normalize Codex timestamps so period filters compare like with like."""
    if value is None:
        return None
    if isinstance(value, int | float):
        number = float(value)
        return number / 1000 if number > 10_000_000_000 else number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            return None
    return None


def to_epoch_from_file(path: Path) -> float | None:
    """Use rollout filenames as a last-resort session time source."""
    match = re.match(r"rollout-(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})-", path.name)
    if not match:
        return None
    date, hour, minute, second = match.groups()
    return datetime.fromisoformat(f"{date}T{hour}:{minute}:{second}+00:00").timestamp()


def text_len(value: Any) -> int:
    """Measure output pressure without retaining the underlying content."""
    return len(text_value(value))


def text_value(value: Any) -> str:
    """Normalize arbitrary Codex payload values for privacy-preserving metrics."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def optional_text(value: Any) -> str | None:
    """Store optional Codex metadata as SQLite-compatible text."""
    if value is None:
        return None
    return text_value(value)


def shell_output(payload: dict[str, Any]) -> str:
    """Read transient command output only to derive a failure category."""
    return "\n".join(
        text
        for text in (
            text_value(payload.get("aggregated_output")),
            text_value(payload.get("stdout")),
            text_value(payload.get("stderr")),
        )
        if text
    )


def shell_failure_reason(command: str | None, status: Any, exit_code: Any, output: str) -> str | None:
    """Turn raw shell outcomes into categories a user can act on."""
    try:
        code = int(exit_code)
    except (TypeError, ValueError):
        return None
    if code == 0:
        return None

    head = command_head(command) or "<unknown>"
    command_text = (command or "").lower()
    text = output.lower()

    if head in {"pkill", "kill"} and "|| true" in command_text:
        return "cleanup command interrupted"
    if code in {-1, 124, 137, 143} or str(status).lower() in {"timeout", "timed_out", "cancelled"}:
        return "interrupted or timed out"
    if code == 127 or "command not found" in text:
        return "missing command"
    if "permission denied" in text or "operation not permitted" in text:
        return "permission denied"
    if "no such file or directory" in text:
        return "missing path"
    if "database is busy" in text or "database is locked" in text:
        return "locked resource"
    if head in {"nix", "nix-env", "nixos-rebuild"} or "nix " in command_text or "nix-" in command_text:
        return "nix command failed"
    if head in {"which", "command"} or "command -v" in command_text:
        return "missing command"
    if head in {"find", "lsof", "ps", "rg"} and code == 1 and not text.strip():
        return "no matches"
    if head == "ss" and code == 1:
        return "cleanup command had no target"
    if head == "git" and code == 129:
        return "git usage error"
    if head == "git" and "author identity unknown" in text:
        return "git identity missing"
    if head == "git" and code == 128:
        return "git repository error"
    if head == "git" and code == 1:
        return "git command failed"
    if head in {"pytest", "integration-test"} or "pytest" in command_text:
        return "tests failed"
    if head in {"ruff", "mypy", "eslint"}:
        return "lint or typecheck failed"
    if head in {"npm", "npx", "node", "python", "python3"}:
        return "runtime or script error"
    return f"exit {code}"


def estimate_tokens(chars: int) -> int:
    """Rank tool-output pressure even when exact tokenizer accounting is unavailable."""
    return (max(chars, 0) + 3) // 4


def command_from_arguments(raw_input: Any) -> str | None:
    """Recover the user's shell intent from the exec_command call payload."""
    if isinstance(raw_input, str):
        try:
            parsed = json.loads(raw_input)
        except json.JSONDecodeError:
            return raw_input
    elif isinstance(raw_input, dict):
        parsed = raw_input
    else:
        return None
    return command_text(parsed.get("cmd") or parsed.get("command"))


def command_from_end_event(payload: dict[str, Any]) -> str | None:
    """Prefer Codex's parsed command when explaining completed shell commands."""
    parsed_cmd = payload.get("parsed_cmd") or []
    if parsed_cmd and isinstance(parsed_cmd[0], dict):
        command = command_text(parsed_cmd[0].get("cmd"))
        if command:
            return command
    return command_text(payload.get("command"))


def command_text(value: Any) -> str | None:
    """Normalize Codex command payload values to display text."""
    if isinstance(value, list):
        return " ".join(map(str, value))
    return value if isinstance(value, str) else None


@lru_cache(maxsize=8192)
def command_head(command: str | None) -> str | None:
    """Group commands by executable so the dashboard reveals repeated patterns."""
    if not command:
        return None
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = command.split()
    while parts and is_env_assignment(parts[0]):
        parts.pop(0)
    if not parts:
        return None
    return os.path.basename(parts[0])


def is_env_assignment(part: str) -> bool:
    """Ignore environment prefixes so command groups reflect the executable."""
    name, separator, value = part.partition("=")
    return bool(separator and name and value and name.replace("_", "").isalnum() and not name[0].isdigit())


def duration_to_ms(duration: Any) -> int | None:
    """Normalize Codex duration payloads for shared report math."""
    if not isinstance(duration, dict):
        return None
    return int(duration.get("secs") or 0) * 1000 + int((duration.get("nanos") or 0) / 1_000_000)
