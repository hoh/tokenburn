"""Centralize local filesystem defaults used by Codex and TokenBurn."""

from __future__ import annotations

import os
from pathlib import Path


def codex_home() -> Path:
    """Honor Codex's configured home so usage is read from the active account."""
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()


def state_home() -> Path:
    """Follow XDG state conventions so derived cache data stays out of the repo."""
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")).expanduser()


def default_cache_path() -> Path:
    """Keep TokenBurn's incremental cache stable across dashboard refreshes."""
    return state_home() / "tokenburn" / "tokenburn.sqlite"
