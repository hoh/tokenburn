#!/usr/bin/env python3
"""Exercise real Codex sessions to keep TokenBurn honest against live logs."""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tokenburn.codex import ingest, to_epoch
from tokenburn.paths import codex_home as default_codex_home
from tokenburn.reports import snapshot


def main() -> int:
    """Run the profiles users care about and report whether ingestion matched them."""
    args = parser().parse_args()
    codex_home = args.codex_home.expanduser()
    profiles = [None, "qwen36-llamacpp"] if args.profile is None else args.profile

    ok = True
    for profile in profiles:
        result = run_case(profile, codex_home, args.timeout)
        print(result["summary"])
        ok = ok and (result["ok"] or bool(result.get("skipped")))
    return 0 if ok else 1


def run_case(profile: str | None, codex_home: Path, timeout: int) -> dict[str, Any]:
    """Create one traceable Codex session and compare it with TokenBurn's cache."""
    marker = f"TOKENBURN_LIVE_CHECK_{uuid.uuid4().hex}"
    started = time.time()
    cmd = [
        "codex",
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--cd",
        tempfile.gettempdir(),
    ]
    if profile:
        cmd.extend(["--profile", profile])
    cmd.append(f"Reply exactly with {marker}. Do not run tools.")

    label = profile or "default"
    try:
        completed = subprocess.run(
            cmd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        return outcome(label, False, f"skipped: {exc}", skipped=bool(profile))

    if completed.returncode != 0:
        skipped = bool(profile)
        reason = completed.stderr.strip() or completed.stdout.strip() or f"exit {completed.returncode}"
        return outcome(label, False, f"{'skipped' if skipped else 'failed'}: {reason[:240]}", skipped=skipped)

    rollout = find_rollout(codex_home, marker, started)
    if rollout is None:
        return outcome(label, False, "failed: could not find Codex rollout containing marker")

    parsed = parse_rollout(rollout)
    with tempfile.TemporaryDirectory(prefix="tokenburn-live-") as tmp:
        cache = Path(tmp) / "tokenburn.sqlite"
        ingest(cache, codex_home=codex_home)
        reported = session_from_cache(cache, rollout)
        report = snapshot(cache, "all")

    problems = []
    if marker not in completed.stdout:
        problems.append("agent output marker missing")
    if not reported:
        problems.append("session missing from TokenBurn cache")
    elif parsed["session_id"] != reported["id"]:
        problems.append("session id mismatch")
    elif parsed.get("model") and parsed.get("model") != reported["model"]:
        problems.append("model mismatch")
    elif parsed.get("model_provider") and parsed.get("model_provider") != reported["model_provider"]:
        problems.append("provider mismatch")

    if problems:
        return outcome(label, False, "failed: " + ", ".join(problems))

    tokens = int(reported["state_tokens"] or parsed["token_total"] or 0)
    return outcome(
        label,
        True,
        (
            f"ok: session={parsed['session_id']} model={reported['model'] or '<unknown>'} "
            f"provider={reported['model_provider'] or '<unknown>'} tokens={tokens} "
            f"dashboard_sessions={report['totals']['sessions']}"
        ),
    )


def find_rollout(codex_home: Path, marker: str, started: float) -> Path | None:
    """Find the rollout written by this check without scanning historical logs."""
    sessions = codex_home / "sessions"
    if not sessions.exists():
        return None
    candidates = [
        path
        for path in sessions.glob("**/*.jsonl")
        if path.stat().st_mtime >= started - 2 and path.stat().st_size < 10_000_000
    ]
    for path in sorted(candidates, key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            if marker in path.read_text(errors="ignore"):
                return path
        except OSError:
            continue
    return None


def parse_rollout(path: Path) -> dict[str, Any]:
    """Read the source facts needed to validate TokenBurn's derived session row."""
    details: dict[str, Any] = {"source_path": str(path), "token_total": 0}
    with path.open("rb") as handle:
        for raw in handle:
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                continue
            payload = item.get("payload") or {}
            if item.get("type") == "session_meta":
                details["session_id"] = payload.get("id")
                details["model_provider"] = payload.get("model_provider")
                details["started_at"] = to_epoch(payload.get("timestamp"))
            elif item.get("type") == "turn_context":
                details["model"] = payload.get("model")
            elif payload.get("type") == "token_count" and payload.get("info"):
                usage = payload["info"].get("total_token_usage") or {}
                details["token_total"] = max(details["token_total"], int(usage.get("total_tokens") or 0))
    return details


def session_from_cache(cache: Path, rollout: Path) -> sqlite3.Row | None:
    """Verify the exact rollout was ingested instead of relying on aggregate totals."""
    conn = sqlite3.connect(cache)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM sessions WHERE source_path = ?", (str(rollout),)).fetchone()
    finally:
        conn.close()


def outcome(label: str, ok: bool, message: str, *, skipped: bool = False) -> dict[str, Any]:
    """Return script-friendly status while keeping console output human-readable."""
    return {"ok": ok, "skipped": skipped, "summary": f"{label}: {message}"}


def parser() -> argparse.ArgumentParser:
    """Keep live validation configurable without adding project-wide settings."""
    result = argparse.ArgumentParser(description="Compare live Codex output with TokenBurn ingestion.")
    result.add_argument("--codex-home", type=Path, default=default_codex_home())
    result.add_argument("--profile", action="append", help="profile to run; repeatable")
    result.add_argument("--timeout", type=int, default=180)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
