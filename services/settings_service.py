"""Typed application settings read/write service backed by application_settings."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from config import APP_NAME, DEFAULT_SETTINGS, DEFAULT_TIMEZONE
from db.models import ApplicationSetting
from services.auth_service import require_acting_admin
from utils.logging_config import get_logger

logger = get_logger("services.settings")

_UNSET: Any = object()

TIE_BREAK_OPTIONS: dict[str, str] = {
    "strict": "Strict ordering (points DESC, earliest credit ASC, name ASC)",
    "shared_rank": "Shared rank on equal points (same points share rank)",
}

COMMON_TIMEZONES: tuple[str, ...] = (
    "Asia/Kolkata",
    "UTC",
    "Asia/Dubai",
    "Asia/Singapore",
    "Europe/London",
    "America/New_York",
    "America/Los_Angeles",
    "Australia/Sydney",
)


class SettingsValidationError(ValueError):
    """Raised when an application setting fails validation."""


@dataclass(frozen=True, slots=True)
class AppSettings:
    """Strongly-typed application configuration loaded from application_settings."""

    allow_negative_balance: bool
    bonus_on_achievement: bool
    duplicate_window_seconds: int
    timezone: str
    leaderboard_tie_break: str
    app_name: str
    auto_backup_days: int = 0


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    cleaned = raw.strip().lower()
    if cleaned in ("true", "1", "yes", "on"):
        return True
    if cleaned in ("false", "0", "no", "off"):
        return False
    try:
        return bool(json.loads(raw))
    except (ValueError, TypeError):
        return default


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None:
        return default
    try:
        return int(json.loads(raw))
    except (ValueError, TypeError):
        try:
            return int(raw.strip())
        except ValueError:
            return default


def _validate_timezone(tz_name: str) -> str:
    cleaned = (tz_name or "").strip()
    if not cleaned:
        raise SettingsValidationError("Timezone cannot be empty.")
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise SettingsValidationError(f"Invalid IANA timezone: '{tz_name}'.") from exc
    return cleaned


def _validate_tie_break(mode: str) -> str:
    cleaned = (mode or "").strip()
    if cleaned not in TIE_BREAK_OPTIONS:
        raise SettingsValidationError(
            f"Invalid tie-break mode '{mode}'. Choose one of {list(TIE_BREAK_OPTIONS.keys())}."
        )
    return cleaned


def _validate_app_name(name: str) -> str:
    cleaned = " ".join((name or "").strip().split())
    if not cleaned:
        raise SettingsValidationError("App / Classroom name cannot be empty.")
    if len(cleaned) > 80:
        raise SettingsValidationError("App / Classroom name must be 80 characters or fewer.")
    return cleaned


def _validate_duplicate_window(seconds: int) -> int:
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0 or seconds > 3600:
        raise SettingsValidationError(
            "Duplicate window seconds must be an integer between 0 and 3600."
        )
    return seconds


def _validate_auto_backup_days(days: int) -> int:
    if isinstance(days, bool) or not isinstance(days, int) or days < 0 or days > 365:
        raise SettingsValidationError(
            "Auto-backup interval days must be an integer between 0 and 365."
        )
    return days


def get_settings(session: Session) -> AppSettings:
    """Load all persistent application settings with typed defaults."""
    rows = {
        row.key: row.value
        for row in session.scalars(select(ApplicationSetting)).all()
    }
    tie_break_raw = rows.get("leaderboard_tie_break", "strict").strip()
    if tie_break_raw not in TIE_BREAK_OPTIONS:
        tie_break_raw = "strict"

    tz_raw = rows.get("timezone", DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    app_name_raw = rows.get("app_name", APP_NAME).strip() or APP_NAME

    return AppSettings(
        allow_negative_balance=_parse_bool(
            rows.get("allow_negative_balance"),
            bool(DEFAULT_SETTINGS["allow_negative_balance"]),
        ),
        bonus_on_achievement=_parse_bool(
            rows.get("bonus_on_achievement"),
            bool(DEFAULT_SETTINGS["bonus_on_achievement"]),
        ),
        duplicate_window_seconds=_parse_int(
            rows.get("duplicate_window_seconds"),
            int(DEFAULT_SETTINGS["duplicate_window_seconds"]),  # type: ignore[arg-type]
        ),
        timezone=tz_raw,
        leaderboard_tie_break=tie_break_raw,
        app_name=app_name_raw,
        auto_backup_days=_parse_int(
            rows.get("auto_backup_days"),
            int(DEFAULT_SETTINGS.get("auto_backup_days", 0)),  # type: ignore[arg-type]
        ),
    )


def _upsert_setting(session: Session, key: str, serialized_value: str) -> None:
    row = session.get(ApplicationSetting, key)
    if row is None:
        session.add(ApplicationSetting(key=key, value=serialized_value))
    else:
        row.value = serialized_value


def update_settings(
    session: Session,
    *,
    acting_admin_id: int | None,
    allow_negative_balance: Any = _UNSET,
    bonus_on_achievement: Any = _UNSET,
    duplicate_window_seconds: Any = _UNSET,
    timezone: Any = _UNSET,
    leaderboard_tie_break: Any = _UNSET,
    app_name: Any = _UNSET,
    auto_backup_days: Any = _UNSET,
) -> AppSettings:
    """Validate and persist updated application settings."""
    require_acting_admin(session, acting_admin_id)

    if allow_negative_balance is not _UNSET:
        _upsert_setting(session, "allow_negative_balance", json.dumps(bool(allow_negative_balance)))
    if bonus_on_achievement is not _UNSET:
        _upsert_setting(session, "bonus_on_achievement", json.dumps(bool(bonus_on_achievement)))
    if duplicate_window_seconds is not _UNSET:
        valid_secs = _validate_duplicate_window(duplicate_window_seconds)
        _upsert_setting(session, "duplicate_window_seconds", json.dumps(valid_secs))
    if timezone is not _UNSET:
        valid_tz = _validate_timezone(timezone)
        _upsert_setting(session, "timezone", valid_tz)
    if leaderboard_tie_break is not _UNSET:
        valid_tb = _validate_tie_break(leaderboard_tie_break)
        _upsert_setting(session, "leaderboard_tie_break", valid_tb)
    if app_name is not _UNSET:
        valid_name = _validate_app_name(app_name)
        _upsert_setting(session, "app_name", valid_name)
    if auto_backup_days is not _UNSET:
        valid_days = _validate_auto_backup_days(auto_backup_days)
        _upsert_setting(session, "auto_backup_days", json.dumps(valid_days))

    session.flush()
    logger.info("Updated application settings by admin_id=%s.", acting_admin_id)
    return get_settings(session)
