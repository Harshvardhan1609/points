"""Unified leaderboard ranking service across Online and Offline active students."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import PointTransaction, Student
from services.settings_service import get_settings
from utils.timezone import month_bounds, week_bounds

_MAX_UTC = datetime.max.replace(tzinfo=timezone.utc)
VALID_PERIODS = ("all_time", "weekly", "monthly")


class LeaderboardValidationError(ValueError):
    """Raised when an invalid leaderboard period or filter is requested."""


@dataclass(frozen=True, slots=True)
class LeaderboardEntry:
    """Single ranked student row with unified rank and latest activity snapshot."""

    rank: int
    student_id: int
    student_code: str
    full_name: str
    learning_mode: str
    photo_path: str | None
    points: int
    last_credit_at: datetime | None
    last_activity_reason: str | None
    last_activity_delta: int | None
    last_activity_at: datetime | None


def _normalize_period(period: str | None) -> str:
    cleaned = (period or "all_time").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "all": "all_time",
        "all_time": "all_time",
        "alltime": "all_time",
        "weekly": "weekly",
        "week": "weekly",
        "monthly": "monthly",
        "month": "monthly",
    }
    resolved = aliases.get(cleaned)
    if resolved is None:
        raise LeaderboardValidationError(
            f"Invalid leaderboard period '{period}'. Must be All-time, Weekly, or Monthly."
        )
    return resolved


def _period_bounds(period: str, tz_name: str, reference_time: datetime | None) -> tuple[datetime | None, datetime | None]:
    if period == "all_time":
        return None, None
    if period == "weekly":
        return week_bounds(reference_time, tz_name=tz_name)
    return month_bounds(reference_time, tz_name=tz_name)


def get_leaderboard(
    session: Session,
    *,
    period: str = "all_time",
    learning_mode: str | None = None,
    search: str | None = None,
    now: datetime | None = None,
) -> list[LeaderboardEntry]:
    """Rank ALL active students together first, then optionally filter by mode/search.

    Tie-break order (fixed):
      1. points DESC
      2. earliest time the student reached current score (last credit time) ASC
      3. full_name ASC (case-insensitive)
    """
    normalized_period = _normalize_period(period)
    settings = get_settings(session)
    start_utc, end_utc = _period_bounds(normalized_period, settings.timezone, now)

    active_students = list(
        session.scalars(select(Student).where(Student.status == "Active")).all()
    )
    if not active_students:
        return []

    student_ids = [s.id for s in active_students]

    # Period points & last credit time
    points_by_student: dict[int, int] = {}
    last_credit_by_student: dict[int, datetime] = {}

    if normalized_period == "all_time":
        for s in active_students:
            points_by_student[s.id] = int(s.current_points)
        credit_stmt = (
            select(
                PointTransaction.student_id,
                func.max(PointTransaction.created_at),
            )
            .where(
                PointTransaction.student_id.in_(student_ids),
                PointTransaction.delta > 0,
            )
            .group_by(PointTransaction.student_id)
        )
        for sid, max_dt in session.execute(credit_stmt).all():
            if max_dt is not None:
                last_credit_by_student[int(sid)] = max_dt
    else:
        for s in active_students:
            points_by_student[s.id] = 0
        period_stmt = (
            select(
                PointTransaction.student_id,
                func.coalesce(func.sum(PointTransaction.delta), 0),
            )
            .where(
                PointTransaction.student_id.in_(student_ids),
                PointTransaction.created_at >= start_utc,
                PointTransaction.created_at < end_utc,
            )
            .group_by(PointTransaction.student_id)
        )
        for sid, pts in session.execute(period_stmt).all():
            points_by_student[int(sid)] = int(pts or 0)

        credit_stmt = (
            select(
                PointTransaction.student_id,
                func.max(PointTransaction.created_at),
            )
            .where(
                PointTransaction.student_id.in_(student_ids),
                PointTransaction.delta > 0,
                PointTransaction.created_at >= start_utc,
                PointTransaction.created_at < end_utc,
            )
            .group_by(PointTransaction.student_id)
        )
        for sid, max_dt in session.execute(credit_stmt).all():
            if max_dt is not None:
                last_credit_by_student[int(sid)] = max_dt

    # Latest transaction (recent activity) per active student
    latest_tx_by_student: dict[int, PointTransaction] = {}
    tx_stmt = select(PointTransaction).where(PointTransaction.student_id.in_(student_ids))
    if start_utc is not None and end_utc is not None:
        tx_stmt = tx_stmt.where(
            PointTransaction.created_at >= start_utc,
            PointTransaction.created_at < end_utc,
        )
    tx_stmt = tx_stmt.order_by(PointTransaction.created_at.desc(), PointTransaction.id.desc())
    for tx in session.scalars(tx_stmt).all():
        latest_tx_by_student.setdefault(tx.student_id, tx)

    # Sort ALL active students together using the fixed tie-break rule
    def _sort_key(stu: Student) -> tuple[int, int, datetime, str, int]:
        pts = points_by_student.get(stu.id, 0)
        lct = last_credit_by_student.get(stu.id)
        return (
            -pts,
            0 if lct is not None else 1,
            lct if lct is not None else _MAX_UTC,
            stu.full_name.lower(),
            stu.id,
        )

    sorted_students = sorted(active_students, key=_sort_key)

    # Assign unified ranks BEFORE any Online/Offline or search filtering
    use_shared_rank = settings.leaderboard_tie_break == "shared_rank"
    ranked_all: list[LeaderboardEntry] = []
    prev_points: int | None = None
    prev_rank = 0

    for idx, stu in enumerate(sorted_students, start=1):
        pts = points_by_student.get(stu.id, 0)
        if use_shared_rank and prev_points is not None and pts == prev_points:
            assigned_rank = prev_rank
        else:
            assigned_rank = idx
            prev_rank = assigned_rank
            prev_points = pts

        last_tx = latest_tx_by_student.get(stu.id)
        ranked_all.append(
            LeaderboardEntry(
                rank=assigned_rank,
                student_id=stu.id,
                student_code=stu.student_code,
                full_name=stu.full_name,
                learning_mode=stu.learning_mode,
                photo_path=stu.photo_path,
                points=pts,
                last_credit_at=last_credit_by_student.get(stu.id),
                last_activity_reason=last_tx.reason if last_tx is not None else None,
                last_activity_delta=last_tx.delta if last_tx is not None else None,
                last_activity_at=last_tx.created_at if last_tx is not None else None,
            )
        )

    # Apply visibility filters AFTER unified ranking so original rank numbers never change
    filtered = ranked_all
    if learning_mode and learning_mode.strip().lower() != "all":
        target_mode = learning_mode.strip().lower()
        if target_mode not in ("online", "offline"):
            raise LeaderboardValidationError(
                f"Invalid learning mode filter '{learning_mode}'."
            )
        normalized_mode = "Online" if target_mode == "online" else "Offline"
        filtered = [entry for entry in filtered if entry.learning_mode == normalized_mode]

    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            entry
            for entry in filtered
            if q in entry.full_name.lower() or q in entry.student_code.lower()
        ]

    return filtered
