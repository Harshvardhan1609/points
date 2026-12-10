"""Achievement badge CRUD, auto-unlock engine, progress tracking, and history service.

Reversal policy:
    Badges already unlocked are kept when a points transaction is reversed.
    Unlock history (student_achievements) and any previously issued 'Achievement bonus'
    ledger entries are preserved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from db.models import Achievement, PointTransaction, Student, StudentAchievement
from services.auth_service import require_acting_admin
from services.settings_service import get_settings
from utils.logging_config import get_logger
from utils.timezone import utc_now

logger = get_logger("services.achievements")

_UNSET: Any = object()


class AchievementServiceError(ValueError):
    """Base error for achievement operations."""


class AchievementValidationError(AchievementServiceError):
    """Raised when achievement fields fail validation."""


class AchievementNotFoundError(AchievementServiceError):
    """Raised when a target achievement does not exist."""


@dataclass(frozen=True, slots=True)
class StudentAchievementProgress:
    """Per-student progress summary across all active achievements."""

    student_id: int
    student_code: str
    full_name: str
    learning_mode: str
    current_points: int
    unlocked_count: int
    total_active_count: int
    next_badge_name: str | None
    next_badge_threshold: int | None
    points_remaining: int | None


@dataclass(frozen=True, slots=True)
class UnlockHistoryItem:
    """Single achievement unlock feed item."""

    unlock_id: int
    student_id: int
    student_code: str
    student_name: str
    learning_mode: str
    achievement_id: int
    achievement_name: str
    icon: str
    threshold_points: int
    bonus_points: int
    unlocked_at: datetime


def _normalize_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_name(name: str | None) -> str:
    if not isinstance(name, str):
        raise AchievementValidationError("Achievement name is required.")
    cleaned = " ".join(name.strip().split())
    if not cleaned:
        raise AchievementValidationError("Achievement name is required.")
    if len(cleaned) > 100:
        raise AchievementValidationError("Achievement name must be 100 characters or fewer.")
    return cleaned


def _validate_threshold(threshold: int) -> int:
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold <= 0:
        raise AchievementValidationError("Threshold points must be a positive integer greater than 0.")
    return threshold


def _validate_bonus(bonus_points: int) -> int:
    if isinstance(bonus_points, bool) or not isinstance(bonus_points, int) or bonus_points < 0:
        raise AchievementValidationError("Bonus points must be a non-negative integer.")
    return bonus_points


def _validate_icon(icon: str | None) -> str:
    cleaned = (icon or "").strip() or "🏆"
    if len(cleaned) > 32:
        raise AchievementValidationError("Icon must be 32 characters or fewer.")
    return cleaned


def _clean_description(description: str | None) -> str | None:
    if description is None:
        return None
    cleaned = str(description).strip()
    return cleaned or None


def list_achievements(
    session: Session,
    *,
    include_inactive: bool = True,
) -> list[Achievement]:
    """List achievements ordered by threshold_points ASC."""
    stmt = select(Achievement)
    if not include_inactive:
        stmt = stmt.where(Achievement.is_active.is_(True))
    stmt = stmt.order_by(Achievement.threshold_points.asc(), Achievement.id.asc())
    return list(session.scalars(stmt).all())


def get_achievement(session: Session, achievement_id: int) -> Achievement | None:
    """Fetch an achievement by primary key."""
    return session.get(Achievement, achievement_id)


def achievement_unlock_counts(session: Session) -> dict[int, int]:
    """Return mapping of achievement_id -> number of students who unlocked it."""
    rows = session.execute(
        select(StudentAchievement.achievement_id, func.count(StudentAchievement.id)).group_by(
            StudentAchievement.achievement_id
        )
    ).all()
    return {int(aid): int(cnt) for aid, cnt in rows}


def create_achievement(
    session: Session,
    *,
    acting_admin_id: int | None,
    name: str,
    description: str | None = None,
    threshold_points: int,
    icon: str = "🏆",
    bonus_points: int = 0,
    is_active: bool = True,
) -> Achievement:
    """Create a new achievement badge."""
    require_acting_admin(session, acting_admin_id)
    clean_name = _validate_name(name)
    valid_threshold = _validate_threshold(threshold_points)
    valid_bonus = _validate_bonus(bonus_points)
    valid_icon = _validate_icon(icon)

    dup = session.scalar(
        select(Achievement).where(func.lower(Achievement.name) == clean_name.lower())
    )
    if dup is not None:
        raise AchievementValidationError(f"Achievement '{clean_name}' already exists.")

    ach = Achievement(
        name=clean_name,
        description=_clean_description(description),
        threshold_points=valid_threshold,
        icon=valid_icon,
        bonus_points=valid_bonus,
        is_active=bool(is_active),
    )
    session.add(ach)
    session.flush()
    logger.info(
        "Created achievement '%s' (threshold=%d, bonus=%d) by admin_id=%s.",
        ach.name,
        ach.threshold_points,
        ach.bonus_points,
        acting_admin_id,
    )
    return ach


def update_achievement(
    session: Session,
    *,
    acting_admin_id: int | None,
    achievement_id: int,
    name: Any = _UNSET,
    description: Any = _UNSET,
    threshold_points: Any = _UNSET,
    icon: Any = _UNSET,
    bonus_points: Any = _UNSET,
    is_active: Any = _UNSET,
) -> Achievement:
    """Update an existing achievement."""
    require_acting_admin(session, acting_admin_id)
    ach = session.get(Achievement, achievement_id)
    if ach is None:
        raise AchievementNotFoundError(f"Achievement id={achievement_id} not found.")

    if name is not _UNSET:
        clean_name = _validate_name(name)
        dup = session.scalar(
            select(Achievement).where(
                func.lower(Achievement.name) == clean_name.lower(),
                Achievement.id != achievement_id,
            )
        )
        if dup is not None:
            raise AchievementValidationError(f"Another achievement named '{clean_name}' already exists.")
        ach.name = clean_name

    if description is not _UNSET:
        ach.description = _clean_description(description)
    if threshold_points is not _UNSET:
        ach.threshold_points = _validate_threshold(threshold_points)
    if icon is not _UNSET:
        ach.icon = _validate_icon(icon)
    if bonus_points is not _UNSET:
        ach.bonus_points = _validate_bonus(bonus_points)
    if is_active is not _UNSET:
        ach.is_active = bool(is_active)

    session.flush()
    logger.info("Updated achievement id=%d ('%s') by admin_id=%s.", ach.id, ach.name, acting_admin_id)
    return ach


def delete_achievement(
    session: Session,
    *,
    acting_admin_id: int | None,
    achievement_id: int,
) -> str:
    """Delete an achievement if never unlocked, or soft-deactivate it to preserve history."""
    require_acting_admin(session, acting_admin_id)
    ach = session.get(Achievement, achievement_id)
    if ach is None:
        raise AchievementNotFoundError(f"Achievement id={achievement_id} not found.")

    unlock_count = int(
        session.scalar(
            select(func.count(StudentAchievement.id)).where(
                StudentAchievement.achievement_id == achievement_id
            )
        )
        or 0
    )
    if unlock_count > 0:
        ach.is_active = False
        session.flush()
        logger.info("Soft-deactivated achievement id=%d ('%s').", ach.id, ach.name)
        return "deactivated"

    name = ach.name
    session.delete(ach)
    session.flush()
    logger.info("Deleted unused achievement id=%d ('%s') by admin_id=%s.", achievement_id, name, acting_admin_id)
    return "deleted"


def evaluate_and_unlock_achievements(
    session: Session,
    *,
    student: Student,
    admin_id: int,
    now: datetime | None = None,
) -> list[Achievement]:
    """Unlock any active achievements whose threshold <= student.current_points.

    Called inside the same database transaction right after a points change.
    Never double-unlocks. Grants 'Achievement bonus' ledger transactions ONLY
    when the 'bonus_on_achievement' setting is True and bonus_points > 0.
    """
    current_time = _normalize_utc(now)
    bonus_enabled = get_settings(session).bonus_on_achievement

    active_achievements = list(
        session.scalars(
            select(Achievement)
            .where(Achievement.is_active.is_(True))
            .order_by(Achievement.threshold_points.asc(), Achievement.id.asc())
        ).all()
    )
    if not active_achievements:
        return []

    already_unlocked_ids = set(
        session.scalars(
            select(StudentAchievement.achievement_id).where(
                StudentAchievement.student_id == student.id
            )
        ).all()
    )

    newly_unlocked: list[Achievement] = []

    while True:
        unlocked_this_pass = False
        for ach in active_achievements:
            if ach.id in already_unlocked_ids:
                continue
            if int(student.current_points) < int(ach.threshold_points):
                continue

            session.add(
                StudentAchievement(
                    student_id=student.id,
                    achievement_id=ach.id,
                    unlocked_at=current_time,
                    created_at=current_time,
                    updated_at=current_time,
                )
            )
            already_unlocked_ids.add(ach.id)
            newly_unlocked.append(ach)
            unlocked_this_pass = True

            if bonus_enabled and int(ach.bonus_points) > 0:
                bonus = int(ach.bonus_points)
                before = int(student.current_points)
                after = before + bonus
                bonus_tx = PointTransaction(
                    student_id=student.id,
                    student_name_snapshot=student.full_name,
                    txn_type="Credit",
                    points=bonus,
                    delta=bonus,
                    balance_before=before,
                    balance_after=after,
                    category_id=None,
                    reason="Achievement bonus",
                    comments=f"Unlocked achievement: {ach.name}",
                    admin_id=admin_id,
                    reversal_of_id=None,
                    idempotency_key=f"ach_bonus:{student.id}:{ach.id}",
                    batch_id=None,
                    created_at=current_time,
                    updated_at=current_time,
                )
                session.add(bonus_tx)
                student.current_points = after
                session.flush()
                logger.info(
                    "Granted +%d Achievement bonus to %s for unlocking '%s'.",
                    bonus,
                    student.student_code,
                    ach.name,
                )

        if not unlocked_this_pass or not bonus_enabled:
            break

    if newly_unlocked:
        session.flush()
        logger.info(
            "Unlocked %d achievement(s) for student %s: %s",
            len(newly_unlocked),
            student.student_code,
            [a.name for a in newly_unlocked],
        )

    return newly_unlocked


def list_unlock_history(
    session: Session,
    *,
    student_id: int | None = None,
    limit: int = 50,
) -> list[UnlockHistoryItem]:
    """Return recent achievement unlock events ordered newest first."""
    stmt = (
        select(StudentAchievement)
        .options(
            joinedload(StudentAchievement.student),
            joinedload(StudentAchievement.achievement),
        )
        .order_by(StudentAchievement.unlocked_at.desc(), StudentAchievement.id.desc())
        .limit(limit)
    )
    if student_id is not None:
        stmt = stmt.where(StudentAchievement.student_id == student_id)

    items: list[UnlockHistoryItem] = []
    for row in session.scalars(stmt).all():
        if row.student is None or row.achievement is None:
            continue
        items.append(
            UnlockHistoryItem(
                unlock_id=row.id,
                student_id=row.student_id,
                student_code=row.student.student_code,
                student_name=row.student.full_name,
                learning_mode=row.student.learning_mode,
                achievement_id=row.achievement_id,
                achievement_name=row.achievement.name,
                icon=row.achievement.icon,
                threshold_points=int(row.achievement.threshold_points),
                bonus_points=int(row.achievement.bonus_points),
                unlocked_at=row.unlocked_at,
            )
        )
    return items


def list_student_achievement_progress(
    session: Session,
    *,
    only_active_students: bool = True,
) -> list[StudentAchievementProgress]:
    """Return each student's unlocked badge count and distance to next milestone."""
    active_badges = list_achievements(session, include_inactive=False)
    stu_stmt = select(Student)
    if only_active_students:
        stu_stmt = stu_stmt.where(Student.status == "Active")
    students = list(session.scalars(stu_stmt.order_by(Student.current_points.desc(), Student.full_name.asc())).all())

    unlocked_map: dict[int, set[int]] = {}
    for sid, aid in session.execute(
        select(StudentAchievement.student_id, StudentAchievement.achievement_id)
    ).all():
        unlocked_map.setdefault(int(sid), set()).add(int(aid))

    progress_list: list[StudentAchievementProgress] = []
    for stu in students:
        unlocked_ids = unlocked_map.get(stu.id, set())
        active_unlocked = sum(1 for b in active_badges if b.id in unlocked_ids)

        next_badge = next(
            (b for b in active_badges if b.id not in unlocked_ids),
            None,
        )
        progress_list.append(
            StudentAchievementProgress(
                student_id=stu.id,
                student_code=stu.student_code,
                full_name=stu.full_name,
                learning_mode=stu.learning_mode,
                current_points=int(stu.current_points),
                unlocked_count=active_unlocked,
                total_active_count=len(active_badges),
                next_badge_name=next_badge.name if next_badge else None,
                next_badge_threshold=int(next_badge.threshold_points) if next_badge else None,
                points_remaining=(
                    max(0, int(next_badge.threshold_points) - int(stu.current_points))
                    if next_badge
                    else None
                ),
            )
        )
    return progress_list
