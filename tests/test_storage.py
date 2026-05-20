"""Protect cache behavior because every TokenBurn surface shares the same DB."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from tokenburn.storage import open_cache


def test_cache_open_waits_for_short_write_lock(tmp_path: Path) -> None:
    """Allow dashboard and one-shot reports to overlap during cache refreshes."""
    cache = tmp_path / "tokenburn.sqlite"
    blocker = sqlite3.connect(cache)
    blocker.execute("CREATE TABLE lock_holder(id INTEGER)")
    blocker.commit()
    blocker.execute("BEGIN EXCLUSIVE")

    opened = threading.Event()
    errors: list[Exception] = []

    def open_while_locked() -> None:
        """Exercise the same cache-opening path another TokenBurn process uses."""
        try:
            conn = open_cache(cache)
        except Exception as exc:  # pragma: no cover - preserved for assertion detail
            errors.append(exc)
        else:
            conn.close()
            opened.set()

    thread = threading.Thread(target=open_while_locked)
    thread.start()
    time.sleep(0.05)
    assert not opened.is_set()

    blocker.rollback()
    blocker.close()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert not errors
    assert opened.is_set()
