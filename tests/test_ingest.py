"""Protect Codex ingestion because every dashboard number depends on it."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from tokenburn.codex import command_head, ingest, shell_failure_reason
from tokenburn.reports import snapshot


SESSION_ID = "019e41b9-9325-77d2-a3d4-df0800f7700e"
ROLLOUT_META_ID = "019e41b9-9325-77d2-a3d4-df0800f7700f"


def test_ingests_jsonl_incrementally(tmp_path: Path) -> None:
    """Avoid recomputing historical logs while still accepting appended usage."""
    codex_home = tmp_path / "codex"
    rollout = rollout_path(codex_home)
    write_jsonl(rollout, base_events(total_tokens=120))
    cache = tmp_path / "cache.sqlite"

    stats = ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert stats.files_changed == 1
    assert data["totals"]["total_tokens"] == 120
    assert data["totals"]["tool_calls"] == 1
    assert data["shell_commands"][0]["command"] == "git"
    assert data["shell_commands"][0]["duration_ms"] == 1500

    append_jsonl(
        rollout,
        [
            event(
                "event_msg",
                {"type": "token_count", "info": token_info(total_tokens=150)},
                "2026-05-19T19:37:04.000Z",
            )
        ],
    )
    second = ingest(cache, codex_home=codex_home)
    assert second.lines_read == 1
    assert snapshot(cache, "all")["totals"]["total_tokens"] == 150

    unchanged = ingest(cache, codex_home=codex_home)
    assert unchanged.files_changed == 0
    assert snapshot(cache, "all")["totals"]["total_tokens"] == 150


def test_reingests_same_size_rewritten_jsonl(tmp_path: Path) -> None:
    """Avoid stale metrics when Codex rewrites a rollout without changing its size."""
    codex_home = tmp_path / "codex"
    rollout = rollout_path(codex_home)
    write_jsonl(rollout, base_events(total_tokens=120))
    cache = tmp_path / "cache.sqlite"

    ingest(cache, codex_home=codex_home)
    first_stat = rollout.stat()
    write_jsonl(rollout, base_events(total_tokens=121))
    assert rollout.stat().st_size == first_stat.st_size
    os.utime(rollout, ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns + 1_000_000_000))

    stats = ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert stats.files_changed == 1
    assert data["totals"]["total_tokens"] == 121


def test_state_db_metadata_supplies_session_totals_and_task_type(tmp_path: Path) -> None:
    """Use Codex state metadata when rollout fragments lack dashboard context."""
    codex_home = tmp_path / "codex"
    rollout = rollout_path(codex_home)
    write_jsonl(rollout, base_events(total_tokens=120))
    create_state_db(codex_home / "state_5.sqlite", rollout)

    cache = tmp_path / "cache.sqlite"
    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["totals"]["total_tokens"] == 999
    assert data["models"][0]["name"] == "gpt-test"
    assert data["task_types"][0]["name"] == "debugging"


def test_state_db_and_rollout_session_ids_can_differ(tmp_path: Path) -> None:
    """Merge Codex thread metadata with rollout metadata even when ids diverge."""
    codex_home = tmp_path / "codex"
    rollout = rollout_path(codex_home)
    rows = base_events(total_tokens=120)
    payload = rows[0]["payload"]
    assert isinstance(payload, dict)
    payload["id"] = ROLLOUT_META_ID
    write_jsonl(rollout, rows)
    create_state_db(codex_home / "state_5.sqlite", rollout)

    cache = tmp_path / "cache.sqlite"
    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["totals"]["sessions"] == 1
    assert data["totals"]["total_tokens"] == 999
    assert data["totals"]["tool_calls"] == 1

    conn = sqlite3.connect(cache)
    conn.row_factory = sqlite3.Row
    try:
        sessions = conn.execute("SELECT id, source_path FROM sessions").fetchall()
    finally:
        conn.close()
    assert [row["id"] for row in sessions] == [SESSION_ID]
    assert sessions[0]["source_path"] == str(rollout)


def test_late_state_db_metadata_updates_existing_rollout_session(tmp_path: Path) -> None:
    """Enrich an already-ingested rollout without duplicating the session row."""
    codex_home = tmp_path / "codex"
    rollout = rollout_path(codex_home)
    rows = base_events(total_tokens=120)
    payload = rows[0]["payload"]
    assert isinstance(payload, dict)
    payload["id"] = ROLLOUT_META_ID
    write_jsonl(rollout, rows)
    cache = tmp_path / "cache.sqlite"

    ingest(cache, codex_home=codex_home)
    create_state_db(codex_home / "state_5.sqlite", rollout)
    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["totals"]["sessions"] == 1
    assert data["totals"]["total_tokens"] == 999
    assert data["task_types"][0]["name"] == "debugging"

    conn = sqlite3.connect(cache)
    conn.row_factory = sqlite3.Row
    try:
        sessions = conn.execute("SELECT id, title FROM sessions").fetchall()
    finally:
        conn.close()
    assert [row["id"] for row in sessions] == [SESSION_ID]
    assert sessions[0]["title"] == "Fix failing tests"


def test_structured_session_source_is_stored_as_text(tmp_path: Path) -> None:
    """Accept newer Codex metadata where source describes subagent provenance."""
    codex_home = tmp_path / "codex"
    rollout = rollout_path(codex_home)
    rows = base_events(total_tokens=120)
    payload = rows[0]["payload"]
    assert isinstance(payload, dict)
    payload["source"] = {"subagent": "review"}
    write_jsonl(rollout, rows)
    cache = tmp_path / "cache.sqlite"

    ingest(cache, codex_home=codex_home)

    conn = sqlite3.connect(cache)
    conn.row_factory = sqlite3.Row
    try:
        session = conn.execute("SELECT source FROM sessions").fetchone()
    finally:
        conn.close()
    assert session["source"] == '{"subagent": "review"}'


def test_cli_json_report(tmp_path: Path) -> None:
    """Keep machine-readable reports aligned with the same cache as the TUI."""
    codex_home = tmp_path / "codex"
    write_jsonl(rollout_path(codex_home), base_events(total_tokens=88))
    cache = tmp_path / "cache.sqlite"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tokenburn",
            "--json",
            "--period",
            "all",
            "--codex-home",
            str(codex_home),
            "--cache",
            str(cache),
        ],
        check=True,
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")},
        text=True,
        stdout=subprocess.PIPE,
    )

    data = json.loads(result.stdout)
    assert data["totals"]["total_tokens"] == 88
    assert data["projects"][0]["name"] == "/tmp/project"
    assert data["projects"][0]["input_tokens"] == 68
    assert data["projects"][0]["output_tokens"] == 20


def test_summary_counts_all_tools_even_when_display_is_limited(tmp_path: Path) -> None:
    """Prevent compact dashboard panels from shrinking headline totals."""
    codex_home = tmp_path / "codex"
    rows = base_events(total_tokens=120)
    for index in range(13):
        rows.insert(
            3,
            event(
                "response_item",
                {
                    "type": "function_call",
                    "call_id": f"call-extra-{index}",
                    "name": f"tool_{index:02d}",
                    "arguments": "{}",
                },
            ),
        )
    write_jsonl(rollout_path(codex_home), rows)

    cache = tmp_path / "cache.sqlite"
    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["totals"]["tool_calls"] == 14
    assert len(data["tools"]) == 12
    assert data["totals"]["cache_hit_percent"] == 10


def test_reports_mcp_server_activity(tmp_path: Path) -> None:
    """Keep external integrations visible separately from core Codex tools."""
    codex_home = tmp_path / "codex"
    rows = base_events(total_tokens=0)
    rows.insert(
        3,
        event(
            "response_item",
            {
                "type": "function_call",
                "call_id": "call-mcp",
                "name": "mcp__github__fetch_pr",
                "arguments": "{}",
            },
        ),
    )
    write_jsonl(rollout_path(codex_home), rows)

    cache = tmp_path / "cache.sqlite"
    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["mcp_servers"][0]["name"] == "github"
    assert data["mcp_servers"][0]["calls"] == 1
    assert all(not row["name"].startswith("mcp__") for row in data["tools"])


def test_reports_shell_failure_reasons(tmp_path: Path) -> None:
    """Turn failed commands into actionable reliability categories."""
    codex_home = tmp_path / "codex"
    rows = base_events(total_tokens=120)
    rows.insert(
        3,
        event(
            "response_item",
            {
                "type": "function_call",
                "call_id": "call-failed",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": "pytest -q"}),
            },
        ),
    )
    rows.insert(
        4,
        event(
            "event_msg",
            {
                "type": "exec_command_end",
                "turn_id": "turn-1",
                "call_id": "call-failed",
                "cwd": "/tmp/project",
                "command": ["/bin/bash", "-lc", "pytest -q"],
                "parsed_cmd": [{"cmd": "pytest", "type": "pytest"}],
                "duration": {"secs": 2, "nanos": 0},
                "status": "failed",
                "exit_code": 1,
                "aggregated_output": "FAILED tests/test_app.py",
                "stdout": "",
                "stderr": "",
            },
        ),
    )
    write_jsonl(rollout_path(codex_home), rows)

    cache = tmp_path / "cache.sqlite"
    ingest(cache, codex_home=codex_home)
    data = snapshot(cache, "all")

    assert data["shell_failure_reasons"][0]["reason"] == "tests failed"
    assert data["shell_failure_commands"][0]["command"] == "pytest"
    assert data["shell_failures"][0]["command_text"] == "pytest -q"
    assert data["shell_failures"][0]["reason"] == "tests failed"


def test_command_head_skips_environment_assignments() -> None:
    """Group shell work by the program users can actually optimize."""
    assert command_head("PYTHONPATH=src python3 -m tokenburn") == "python3"


def test_classifies_shell_failure_reasons() -> None:
    """Keep failure labels stable enough for trend comparisons."""
    assert shell_failure_reason("rg missing", "failed", 1, "") == "no matches"
    assert shell_failure_reason("nix build", "failed", 1, "Operation not permitted") == "permission denied"
    assert shell_failure_reason("cd /repo && nix build .#default", "failed", 1, "error: failed") == "nix command failed"
    assert shell_failure_reason("git diff --bad", "failed", 129, "") == "git usage error"
    assert shell_failure_reason("git commit", "failed", 128, "Author identity unknown") == "git identity missing"
    assert shell_failure_reason("missing-tool", "failed", 127, "command not found") == "missing command"


def rollout_path(codex_home: Path) -> Path:
    """Use Codex's dated layout so fixtures exercise real path assumptions."""
    return codex_home / "sessions" / "2026" / "05" / "19" / f"rollout-2026-05-19T19-37-00-{SESSION_ID}.jsonl"


def base_events(total_tokens: int, model: str = "gpt-test") -> list[dict[str, object]]:
    """Provide a small realistic rollout that carries every metric family."""
    return [
        event(
            "session_meta",
            {
                "id": SESSION_ID,
                "timestamp": "2026-05-19T19:37:00.000Z",
                "cwd": "/tmp/project",
                "originator": "codex-cli",
                "cli_version": "0.130.0",
                "source": "cli",
                "thread_source": "user",
                "model_provider": "openai",
            },
        ),
        event("event_msg", {"type": "task_started", "turn_id": "turn-1", "started_at": 1779219420}),
        event(
            "turn_context",
            {"turn_id": "turn-1", "cwd": "/tmp/project", "model": model, "effort": "medium"},
        ),
        event(
            "response_item",
            {
                "type": "function_call",
                "call_id": "call-1",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": "git status --short"}),
            },
        ),
        event("response_item", {"type": "function_call_output", "call_id": "call-1", "output": "clean"}),
        event(
            "event_msg",
            {
                "type": "exec_command_end",
                "turn_id": "turn-1",
                "call_id": "call-1",
                "cwd": "/tmp/project",
                "command": ["/bin/bash", "-lc", "git status --short"],
                "parsed_cmd": [{"cmd": "git", "type": "git_status"}],
                "duration": {"secs": 1, "nanos": 500_000_000},
                "status": "completed",
                "exit_code": 0,
                "aggregated_output": "clean",
                "stdout": "",
                "stderr": "",
            },
        ),
        event("event_msg", {"type": "token_count", "info": token_info(total_tokens=total_tokens)}),
        event(
            "event_msg",
            {
                "type": "task_complete",
                "turn_id": "turn-1",
                "completed_at": 1779219422,
                "duration_ms": 2000,
                "time_to_first_token_ms": 300,
                "last_agent_message": "done",
            },
        ),
    ]


def token_info(total_tokens: int) -> dict[str, object]:
    """Keep token fixtures shaped like Codex usage events."""
    return {
        "total_token_usage": {
            "input_tokens": total_tokens - 20,
            "cached_input_tokens": 10,
            "output_tokens": 20,
            "reasoning_output_tokens": 5,
            "total_tokens": total_tokens,
        }
    }


def event(
    top_type: str,
    payload: dict[str, object],
    timestamp: str = "2026-05-19T19:37:01.000Z",
) -> dict[str, object]:
    """Stamp fixture events with the envelope TokenBurn ingests."""
    return {"timestamp": timestamp, "type": top_type, "payload": payload}


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    """Write rollouts in Codex's append-only session format."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")


def append_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    """Model the new lines TokenBurn should pick up on later refreshes."""
    with path.open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def create_state_db(path: Path, rollout: Path) -> None:
    """Create the small slice of Codex state needed to test metadata enrichment."""
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY,
            rollout_path TEXT NOT NULL,
            created_at INTEGER,
            updated_at INTEGER,
            cwd TEXT,
            title TEXT,
            model TEXT,
            model_provider TEXT,
            cli_version TEXT,
            source TEXT,
            reasoning_effort TEXT,
            tokens_used INTEGER
        )
        """
    )
    conn.execute(
        """
        INSERT INTO threads VALUES (
            ?, ?, 1779219420, 1779219422, '/tmp/project',
            'Fix failing tests', 'gpt-fixture', 'openai', '0.130.0', 'cli', 'medium', 999
        )
        """,
        (SESSION_ID, str(rollout)),
    )
    conn.commit()
    conn.close()
