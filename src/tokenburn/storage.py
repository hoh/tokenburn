"""Own the local SQLite cache schema for derived Codex telemetry.

TokenBurn should never need raw command output or full transcripts to render its
dashboard. The cache keeps only derived metrics that make refreshes incremental
and cheap.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS file_state (
    path TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    offset INTEGER NOT NULL,
    line_no INTEGER NOT NULL,
    session_id TEXT,
    turn_id TEXT,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    source_path TEXT UNIQUE NOT NULL,
    started_at REAL,
    updated_at REAL,
    project TEXT,
    title TEXT,
    task_type TEXT,
    model TEXT,
    model_provider TEXT,
    cli_version TEXT,
    source TEXT,
    reasoning_effort TEXT,
    state_tokens INTEGER NOT NULL DEFAULT 0,
    last_agent_message_chars INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    started_at REAL,
    completed_at REAL,
    duration_ms INTEGER,
    time_to_first_token_ms INTEGER,
    status TEXT,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS token_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    turn_id TEXT,
    source_path TEXT NOT NULL,
    line_no INTEGER NOT NULL,
    ts REAL,
    input_tokens INTEGER NOT NULL,
    cached_input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    reasoning_output_tokens INTEGER NOT NULL,
    total_tokens INTEGER NOT NULL,
    delta_input_tokens INTEGER NOT NULL,
    delta_cached_input_tokens INTEGER NOT NULL,
    delta_output_tokens INTEGER NOT NULL,
    delta_reasoning_output_tokens INTEGER NOT NULL,
    delta_total_tokens INTEGER NOT NULL,
    UNIQUE(source_path, line_no),
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tool_calls (
    session_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    turn_id TEXT,
    ts REAL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT,
    input_chars INTEGER NOT NULL DEFAULT 0,
    output_chars INTEGER NOT NULL DEFAULT 0,
    output_tokens_est INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(session_id, call_id, kind),
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shell_commands (
    session_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    turn_id TEXT,
    ts REAL,
    cwd TEXT,
    command TEXT,
    command_head TEXT,
    status TEXT,
    exit_code INTEGER,
    failure_reason TEXT,
    duration_ms INTEGER,
    output_chars INTEGER NOT NULL DEFAULT 0,
    output_tokens_est INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(session_id, call_id),
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_updated_at ON sessions(updated_at);
CREATE INDEX IF NOT EXISTS idx_token_events_ts ON token_events(ts);
CREATE INDEX IF NOT EXISTS idx_token_events_session_turn ON token_events(session_id, turn_id, id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_name ON tool_calls(name);
CREATE INDEX IF NOT EXISTS idx_shell_commands_head ON shell_commands(command_head);
"""

CACHE_VERSION = 5
RUNTIME_INDEXES = {
    "idx_token_events_session_turn": (
        "CREATE INDEX IF NOT EXISTS idx_token_events_session_turn "
        "ON token_events(session_id, turn_id, id)"
    ),
}


def open_cache(path: Path) -> sqlite3.Connection:
    """Give readers a consistent metrics store regardless of first run or upgrade."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA temp_store = MEMORY")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    needs_version_write = version != CACHE_VERSION
    if needs_version_write:
        drop_cache(conn)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {CACHE_VERSION}")
    else:
        ensure_runtime_indexes(conn)
    return conn


def ensure_runtime_indexes(conn: sqlite3.Connection) -> None:
    """Install additive indexes without opening a write transaction every refresh."""
    for name, statement in RUNTIME_INDEXES.items():
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
            (name,),
        ).fetchone()
        if not exists:
            conn.execute(statement)


def drop_cache(conn: sqlite3.Connection) -> None:
    """Prefer rebuilding derived metrics over migrating stale interpretations."""
    conn.executescript(
        """
        DROP TABLE IF EXISTS file_state;
        DROP TABLE IF EXISTS sessions;
        DROP TABLE IF EXISTS turns;
        DROP TABLE IF EXISTS token_events;
        DROP TABLE IF EXISTS tool_calls;
        DROP TABLE IF EXISTS shell_commands;
        """
    )


def reset_file(conn: sqlite3.Connection, path: Path) -> None:
    """Keep one rewritten rollout from leaving duplicate or contradictory metrics."""
    source_path = str(path)
    conn.execute("DELETE FROM token_events WHERE source_path = ?", (source_path,))
    conn.execute("DELETE FROM tool_calls WHERE source_path = ?", (source_path,))
    conn.execute("DELETE FROM shell_commands WHERE source_path = ?", (source_path,))
    conn.execute("DELETE FROM turns WHERE source_path = ?", (source_path,))
    conn.execute("DELETE FROM sessions WHERE source_path = ?", (source_path,))
    conn.execute("DELETE FROM file_state WHERE path = ?", (source_path,))
