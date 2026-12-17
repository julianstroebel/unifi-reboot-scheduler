"""Configuration taken from environment variables (set in docker-compose.yml).

Only credentials, the web port and a few low-level knobs live here; everything
else is configured in the web interface and stored in the SQLite database.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "unifi-reboot.db"

WEB_HOST = os.environ.get("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

# Set to true when the UI is served via HTTPS (e.g. behind a reverse proxy).
COOKIE_SECURE = _bool("COOKIE_SECURE", False)
SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "12"))

DEFAULT_TZ = (os.environ.get("TZ") or "UTC").strip() or "UTC"
LOG_LEVEL = os.environ.get("LOG_LEVEL", "info").lower()


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def secret_key() -> str:
    """SECRET_KEY from the environment, otherwise a generated one persisted in /data."""
    key = os.environ.get("SECRET_KEY", "").strip()
    if key:
        return key
    ensure_data_dir()
    path = DATA_DIR / ".secret_key"
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_urlsafe(48)
    path.write_text(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key
