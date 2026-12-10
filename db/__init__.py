"""Database package exports for ClassXP."""

from db.database import (
    apply_migrations,
    create_db_engine,
    get_engine,
    get_session,
    get_session_factory,
    init_db,
)
from db.models import (
    Achievement,
    ActivityCategory,
    Admin,
    ApplicationSetting,
    Base,
    PointTransaction,
    SchemaVersion,
    Student,
    StudentAchievement,
)

__all__ = [
    "Base",
    "SchemaVersion",
    "Admin",
    "Student",
    "ActivityCategory",
    "PointTransaction",
    "Achievement",
    "StudentAchievement",
    "ApplicationSetting",
    "create_db_engine",
    "get_engine",
    "get_session",
    "get_session_factory",
    "apply_migrations",
    "init_db",
]
