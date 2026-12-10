"""Application-wide configuration for ClassXP (Neon Lakebase Postgres)."""

import os
from pathlib import Path

from dotenv import load_dotenv

APP_NAME = "ClassXP"
APP_VERSION = "0.2.0"
DEFAULT_TIMEZONE = "Asia/Kolkata"

BASE_DIR = Path(__file__).resolve().parent

# Load .env then .env.local (created by `neon init` / `neon deploy`) without overwriting shell env
load_dotenv(BASE_DIR / ".env", override=False)
load_dotenv(BASE_DIR / ".env.local", override=False)

DATA_DIR = BASE_DIR / "data"
BACKUPS_DIR = BASE_DIR / "backups"
LOGS_DIR = BASE_DIR / "logs"
ASSETS_DIR = BASE_DIR / "assets"
AVATARS_DIR = ASSETS_DIR / "avatars"

MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB
ALLOWED_AVATAR_EXTENSIONS = ("png", "jpg", "jpeg")
MAX_IMPORT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_BACKUP_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB

def _read_config_value(key: str, default: str = "") -> str:
    val = ""
    try:
        import sys

        st = sys.modules.get("streamlit")
        if st is not None and key in st.secrets:
            secret_val = st.secrets.get(key, "")
            if secret_val is not None:
                val = str(secret_val)
    except Exception:
        pass
    if not val:
        val = os.environ.get(key, "")
    cleaned = "".join(val.splitlines()).strip()
    return cleaned or default


def get_database_url() -> str:
    """Return the pooled DATABASE_URL from Streamlit secrets or environment."""
    return _read_config_value("DATABASE_URL")


def get_unpooled_database_url() -> str:
    """Return the direct DATABASE_URL_UNPOOLED (falling back to DATABASE_URL)."""
    return _read_config_value("DATABASE_URL_UNPOOLED") or get_database_url()


# Lightweight env defaults at import time (no Streamlit import during module load)
DATABASE_URL = "".join(os.environ.get("DATABASE_URL", "").splitlines()).strip()
DATABASE_URL_UNPOOLED = (
    "".join(os.environ.get("DATABASE_URL_UNPOOLED", "").splitlines()).strip() or DATABASE_URL
)

LOG_FILE = LOGS_DIR / "classxp.log"

LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB per rotating log file
LOG_BACKUP_COUNT = 5

DEFAULT_SETTINGS: dict[str, object] = {
    "allow_negative_balance": False,
    "bonus_on_achievement": False,
    "duplicate_window_seconds": 60,
    "auto_backup_days": 0,
}

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_DISPLAY_NAME = "Administrator"
DEFAULT_ADMIN_TEMP_PASSWORD = "ClassXP@2026"

MIN_PASSWORD_LENGTH = 8
MAX_FAILED_LOGIN_ATTEMPTS = 5
ACCOUNT_LOCKOUT_MINUTES = 5
