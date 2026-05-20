"""Assign coarse task labels where Codex does not provide them.

The dashboard is most useful when usage can be grouped by work intent, but the
local Codex logs only expose titles and tool activity. These heuristics keep that
classification visible and auditable instead of hiding it behind a model call.
"""

from __future__ import annotations

from collections.abc import Mapping


KEYWORDS = {
    "debugging": ("bug", "debug", "error", "traceback", "failing", "failure", "fix"),
    "review": ("review", "audit", "find issues", "risks"),
    "testing": ("test", "pytest", "coverage", "integration"),
    "planning": ("plan", "design", "architecture", "spec"),
    "research": ("search", "research", "what is", "explain", "compare"),
    "git ops": ("commit", "merge", "pull request", "pr ", "branch", "rebase"),
    "ops": ("deploy", "nix", "flake", "ci", "infra", "dns", "server"),
    "coding": ("implement", "create", "build", "add", "develop", "refactor"),
}


def classify_task(title: str | None, tool_counts: Mapping[str, int] | None = None) -> str:
    """Use transparent heuristics because Codex does not record task labels."""
    text = (title or "").lower()
    for task_type, words in KEYWORDS.items():
        if any(word in text for word in words):
            return task_type

    tools = tool_counts or {}
    if tools.get("apply_patch", 0):
        return "coding"
    if tools.get("web_search", 0):
        return "research"
    if tools.get("exec_command", 0) and "git" in text:
        return "git ops"
    if text.strip():
        return "conversation"
    return "unknown"
