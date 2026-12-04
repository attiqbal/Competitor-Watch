"""Nightly copy of the SQLite database, kept next to it on the disk.

Render also snapshots the disk daily on paid plans; these copies are a second line of
defence (e.g. against a bad deploy that damages data) and are easy to download.
Uses SQLite's online backup, which is safe while the app is running.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app import config

log = logging.getLogger(__name__)

KEEP = int(config.env("BACKUP_KEEP", "7"))


def backup_dir() -> Path:
    return Path(config.env("BACKUP_DIR") or Path(config.DATABASE_PATH).parent / "backups")


def run() -> Path | None:
    src_path = Path(config.DATABASE_PATH)
    if not src_path.exists():
        return None
    folder = backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"app-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(src_path)
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    for old in sorted(folder.glob("app-*.db"))[:-KEEP]:
        old.unlink(missing_ok=True)
    log.info("Database backed up to %s", dest)
    return dest


def latest() -> list[dict]:
    folder = backup_dir()
    if not folder.exists():
        return []
    return [
        {"name": p.name, "size_kb": p.stat().st_size // 1024}
        for p in sorted(folder.glob("app-*.db"), reverse=True)
    ]
