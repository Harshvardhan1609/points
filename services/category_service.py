"""Activity category management service (CRUD and soft-deactivation when referenced)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import ActivityCategory, PointTransaction
from services.auth_service import require_acting_admin
from utils.logging_config import get_logger

logger = get_logger("services.categories")

_UNSET: Any = object()


class CategoryServiceError(ValueError):
    """Base error for activity category operations."""


class CategoryValidationError(CategoryServiceError):
    """Raised when activity category fields fail validation."""


class CategoryNotFoundError(CategoryServiceError):
    """Raised when a target activity category does not exist."""


def validate_category_name(name: str | None) -> str:
    """Validate and normalize a category name."""
    if not isinstance(name, str):
        raise CategoryValidationError("Category name is required.")
    cleaned = " ".join(name.strip().split())
    if not cleaned:
        raise CategoryValidationError("Category name is required.")
    if len(cleaned) > 100:
        raise CategoryValidationError("Category name must be 100 characters or fewer.")
    return cleaned


def validate_default_points(points: int) -> int:
    """Validate positive integer default points."""
    if isinstance(points, bool) or not isinstance(points, int) or points <= 0:
        raise CategoryValidationError("Default points must be a positive integer greater than 0.")
    return points


def validate_classification(classification: str | None) -> str:
    """Validate and normalize category classification ('Positive' or 'Negative')."""
    if not isinstance(classification, str) or not classification.strip():
        raise CategoryValidationError("Classification must be 'Positive' or 'Negative'.")
    normalized = classification.strip().lower()
    if normalized == "positive":
        return "Positive"
    if normalized == "negative":
        return "Negative"
    raise CategoryValidationError(
        f"Invalid classification '{classification}'. Must be 'Positive' or 'Negative'."
    )


def _clean_description(description: str | None) -> str | None:
    if description is None:
        return None
    cleaned = str(description).strip()
    return cleaned or None


def list_categories(
    session: Session,
    *,
    include_inactive: bool = True,
    classification: str | None = None,
) -> list[ActivityCategory]:
    """List activity categories ordered by classification and name."""
    stmt = select(ActivityCategory)
    if not include_inactive:
        stmt = stmt.where(ActivityCategory.is_active.is_(True))
    if classification and classification.strip().lower() != "all":
        stmt = stmt.where(ActivityCategory.classification == validate_classification(classification))
    stmt = stmt.order_by(ActivityCategory.classification.desc(), ActivityCategory.name.asc())
    return list(session.scalars(stmt).all())


def get_category(session: Session, category_id: int) -> ActivityCategory | None:
    """Fetch a category by primary key."""
    return session.get(ActivityCategory, category_id)


def category_transaction_count(session: Session, category_id: int) -> int:
    """Return number of point_transactions referencing category_id."""
    return int(
        session.scalar(
            select(func.count(PointTransaction.id)).where(
                PointTransaction.category_id == category_id
            )
        )
        or 0
    )


def create_category(
    session: Session,
    *,
    acting_admin_id: int | None,
    name: str,
    description: str | None = None,
    default_points: int = 10,
    classification: str = "Positive",
    is_active: bool = True,
) -> ActivityCategory:
    """Create a new activity category after uniqueness and field validation."""
    require_acting_admin(session, acting_admin_id)
    clean_name = validate_category_name(name)
    valid_points = validate_default_points(default_points)
    valid_class = validate_classification(classification)

    existing = session.scalar(
        select(ActivityCategory).where(func.lower(ActivityCategory.name) == clean_name.lower())
    )
    if existing is not None:
        raise CategoryValidationError(f"Category '{clean_name}' already exists.")

    category = ActivityCategory(
        name=clean_name,
        description=_clean_description(description),
        default_points=valid_points,
        classification=valid_class,
        is_active=bool(is_active),
    )
    session.add(category)
    session.flush()
    logger.info(
        "Created category '%s' (%s, %d pts) by admin_id=%s.",
        category.name,
        category.classification,
        category.default_points,
        acting_admin_id,
    )
    return category


def update_category(
    session: Session,
    *,
    acting_admin_id: int | None,
    category_id: int,
    name: Any = _UNSET,
    description: Any = _UNSET,
    default_points: Any = _UNSET,
    classification: Any = _UNSET,
    is_active: Any = _UNSET,
) -> ActivityCategory:
    """Update an existing activity category."""
    require_acting_admin(session, acting_admin_id)
    category = session.get(ActivityCategory, category_id)
    if category is None:
        raise CategoryNotFoundError(f"Category id={category_id} not found.")

    if name is not _UNSET:
        clean_name = validate_category_name(name)
        dup = session.scalar(
            select(ActivityCategory).where(
                func.lower(ActivityCategory.name) == clean_name.lower(),
                ActivityCategory.id != category_id,
            )
        )
        if dup is not None:
            raise CategoryValidationError(f"Another category named '{clean_name}' already exists.")
        category.name = clean_name

    if description is not _UNSET:
        category.description = _clean_description(description)
    if default_points is not _UNSET:
        category.default_points = validate_default_points(default_points)
    if classification is not _UNSET:
        category.classification = validate_classification(classification)
    if is_active is not _UNSET:
        category.is_active = bool(is_active)

    session.flush()
    logger.info("Updated category id=%d ('%s') by admin_id=%s.", category.id, category.name, acting_admin_id)
    return category


def delete_category(
    session: Session,
    *,
    acting_admin_id: int | None,
    category_id: int,
) -> str:
    """Delete an unused category, or soft-deactivate it if referenced by transactions."""
    require_acting_admin(session, acting_admin_id)
    category = session.get(ActivityCategory, category_id)
    if category is None:
        raise CategoryNotFoundError(f"Category id={category_id} not found.")

    if category_transaction_count(session, category_id) > 0:
        category.is_active = False
        session.flush()
        logger.info(
            "Soft-deactivated category id=%d ('%s') because transactions reference it.",
            category.id,
            category.name,
        )
        return "deactivated"

    name = category.name
    session.delete(category)
    session.flush()
    logger.info("Deleted unused category id=%d ('%s') by admin_id=%s.", category_id, name, acting_admin_id)
    return "deleted"
