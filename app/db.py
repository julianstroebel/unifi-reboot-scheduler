"""Tiny SQLite layer. The data set is small, so a single locked connection is plenty."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS consoles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    url        TEXT NOT NULL,
    api_key    TEXT NOT NULL,
    verify_ssl INTEGER NOT NULL DEFAULT 0,
    api_prefix TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    schedule   TEXT NOT NULL,
    steps      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER,
    job_name    TEXT NOT NULL,
    trigger     TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    log         TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at);
"""

SETTING_DEFAULTS: dict[str, Any] = {
    "timezone": config.DEFAULT_TZ,
    "poll_interval": 10,          # seconds between status checks while waiting
    "default_timeout": 600,       # default "wait until online" timeout per step
    "default_update_timeout": 1800,  # default "wait until update finished" timeout per step
    "default_delay": 60,          # default pause after a step
    "offline_window": 180,        # how long to wait for a device to go offline
    "history_days": 60,           # keep run history this many days
    "webhook_url": "",
    "webhook_mode": "failure",    # never | failure | always
}
INT_SETTINGS = {"poll_interval", "default_timeout", "default_update_timeout", "default_delay",
                "offline_window", "history_days"}

# Columns added after v1.0.0: (table, column, definition)
MIGRATIONS = [
    ("jobs", "kind", "TEXT NOT NULL DEFAULT 'reboot'"),   # reboot | update
    ("runs", "kind", "TEXT NOT NULL DEFAULT 'reboot'"),
]

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init() -> None:
    global _conn
    config.ensure_data_dir()
    _conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.executescript(SCHEMA)
    for table, column, definition in MIGRATIONS:
        existing = {r["name"] for r in _conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            _conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def query(sql: str, args: tuple | list = ()) -> list[dict]:
    with _lock:
        assert _conn is not None
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def one(sql: str, args: tuple | list = ()) -> dict | None:
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql: str, args: tuple | list = ()) -> int:
    with _lock:
        assert _conn is not None
        cur = _conn.execute(sql, args)
        return cur.lastrowid or cur.rowcount


# ---------------------------------------------------------------- settings
def get_settings() -> dict[str, Any]:
    values = dict(SETTING_DEFAULTS)
    for row in query("SELECT key, value FROM settings"):
        if row["key"] in values:
            values[row["key"]] = json.loads(row["value"])
    for key in INT_SETTINGS:
        values[key] = int(values[key])
    return values


def save_settings(values: dict[str, Any]) -> None:
    for key, value in values.items():
        if key not in SETTING_DEFAULTS:
            continue
        execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )


# ---------------------------------------------------------------- jobs
def job_from_row(row: dict | None) -> dict | None:
    if row is None:
        return None
    row = dict(row)
    row["enabled"] = bool(row["enabled"])
    row["schedule"] = json.loads(row["schedule"])
    row["steps"] = json.loads(row["steps"])
    return row


def get_job(job_id: int) -> dict | None:
    return job_from_row(one("SELECT * FROM jobs WHERE id = ?", (job_id,)))


def list_jobs() -> list[dict]:
    return [job_from_row(r) for r in query("SELECT * FROM jobs ORDER BY name COLLATE NOCASE")]
