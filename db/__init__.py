"""Database package exports for ClassXP (lazy PEP 562 exports to prevent import lock cycles)."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_DATABASE_EXPORTS = frozenset(
    {
        "apply_migrations",
        "create_db_engine",
        "dispose_default_engine",
        "get_engine",
        "get_session",
        "get_session_factory",
        "init_db",
        "reset_db_engine",
    }
)

_MODEL_EXPORTS = frozenset(
    {
        "Achievement",
        "ActivityCategory",
        "Admin",
        "ApplicationSetting",
        "Base",
        "PointTransaction",
        "SchemaVersion",
        "Student",
        "StudentAchievement",
    }
)

__all__ = sorted(_DATABASE_EXPORTS | _MODEL_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _DATABASE_EXPORTS:
        mod = import_module("db.database")
        val = getattr(mod, name)
        globals()[name] = val
        return val
    if name in _MODEL_EXPORTS:
        mod = import_module("db.models")
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
