"""Application-wide configuration for ClassXP."""

from pathlib import Path

APP_NAME = "ClassXP"
APP_VERSION = "0.1.0"
DEFAULT_TIMEZONE = "Asia/Kolkata"

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
BACKUPS_DIR = BASE_DIR / "backups"
LOGS_DIR = BASE_DIR / "logs"
ASSETS_DIR = BASE_DIR / "assets"
AVATARS_DIR = ASSETS_DIR / "avatars"

MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB
ALLOWED_AVATAR_EXTENSIONS = ("png", "jpg", "jpeg")
MAX_IMPORT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_BACKUP_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB

DB_PATH = DATA_DIR / "classxp.db"
DATABASE_URL = f"sqlite:///{DB_PATH.as_posix()}"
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
