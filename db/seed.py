"""Idempotent seeding of default settings, categories, and achievements."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from config import DEFAULT_SETTINGS
from db.models import Achievement, ActivityCategory, ApplicationSetting
from services.auth_service import ensure_default_admin
from utils.logging_config import get_logger

logger = get_logger("db.seed")

DEFAULT_CATEGORIES: tuple[dict[str, object], ...] = (
    {
        "name": "Participation",
        "description": "Active engagement in class discussions and activities.",
        "default_points": 10,
        "classification": "Positive",
    },
    {
        "name": "Discipline",
        "description": "Classroom conduct and behavioral deductions.",
        "default_points": 10,
        "classification": "Negative",
    },
    {
        "name": "Assignments",
        "description": "Timely and thorough completion of homework and assignments.",
        "default_points": 15,
        "classification": "Positive",
    },
    {
        "name": "Creativity",
        "description": "Original thinking, problem solving, and creative projects.",
        "default_points": 15,
        "classification": "Positive",
    },
    {
        "name": "Teamwork",
        "description": "Helpful collaboration and peer support in group work.",
        "default_points": 10,
        "classification": "Positive",
    },
    {
        "name": "Leadership",
        "description": "Taking initiative and guiding classmates positively.",
        "default_points": 20,
        "classification": "Positive",
    },
    {
        "name": "Attendance",
        "description": "Consistent punctuality and regular attendance.",
        "default_points": 5,
        "classification": "Positive",
    },
    {
        "name": "Special Challenges",
        "description": "Bonus XP for hackathons, quizzes, and extra challenges.",
        "default_points": 25,
        "classification": "Positive",
    },
)

DEFAULT_ACHIEVEMENTS: tuple[dict[str, object], ...] = (
    {
        "name": "Rising Star",
        "description": "Reach 50 XP points.",
        "threshold_points": 50,
        "icon": "⭐",
        "bonus_points": 0,
    },
    {
        "name": "Active Learner",
        "description": "Reach 100 XP points.",
        "threshold_points": 100,
        "icon": "📚",
        "bonus_points": 0,
    },
    {
        "name": "Knowledge Champion",
        "description": "Reach 250 XP points.",
        "threshold_points": 250,
        "icon": "🏅",
        "bonus_points": 0,
    },
    {
        "name": "Classroom Legend",
        "description": "Reach 500 XP points.",
        "threshold_points": 500,
        "icon": "🏆",
        "bonus_points": 0,
    },
    {
        "name": "XP Master",
        "description": "Reach 1000 XP points.",
        "threshold_points": 1000,
        "icon": "👑",
        "bonus_points": 0,
    },
)


def _serialize_setting(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value)


def seed_defaults(session: Session) -> None:
    """Insert default settings, categories, and achievements if not already present."""
    existing_keys = set(session.scalars(select(ApplicationSetting.key)).all())
    for key, raw_value in DEFAULT_SETTINGS.items():
        if key not in existing_keys:
            session.add(ApplicationSetting(key=key, value=_serialize_setting(raw_value)))

    existing_categories = set(session.scalars(select(ActivityCategory.name)).all())
    for cat in DEFAULT_CATEGORIES:
        if cat["name"] not in existing_categories:
            session.add(
                ActivityCategory(
                    name=str(cat["name"]),
                    description=str(cat["description"]),
                    default_points=int(cat["default_points"]),  # type: ignore[arg-type]
                    classification=str(cat["classification"]),
                    is_active=True,
                )
            )

    existing_achievements = set(session.scalars(select(Achievement.name)).all())
    for ach in DEFAULT_ACHIEVEMENTS:
        if ach["name"] not in existing_achievements:
            session.add(
                Achievement(
                    name=str(ach["name"]),
                    description=str(ach["description"]),
                    threshold_points=int(ach["threshold_points"]),  # type: ignore[arg-type]
                    icon=str(ach["icon"]),
                    bonus_points=int(ach["bonus_points"]),  # type: ignore[arg-type]
                    is_active=True,
                )
            )

    ensure_default_admin(session)
    logger.debug("Idempotent database seeding completed.")
