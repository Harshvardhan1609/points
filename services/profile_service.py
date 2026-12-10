"""Individual student profile aggregation service (stats, chart series, badges)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from db.models import Achievement, PointTransaction, Student, StudentAchievement
from services.leaderboard_service import get_leaderboard
from services.settings_service import get_settings
from services.student_service import StudentNotFoundError
from utils.timezone import local_day_bounds, to_local


@dataclass(frozen=True, slots=True)
class ProgressionPoint:
    """Single chronological point for the cumulative balance line chart."""

    timestamp_local: datetime
    balance_after: int
    delta: int
    reason: str
    txn_id: int


@dataclass(frozen=True, slots=True)
class AchievementBadgeStatus:
    """Achievement badge status (unlocked or locked) for a student."""

    achievement_id: int
    name: str
    description: str
    threshold_points: int
    icon: str
    bonus_points: int
    unlocked: bool
    unlocked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class StudentProfileData:
    """Complete profile summary for an individual student within an optional date range."""

    student: Student
    current_points: int
    unified_rank: int | None
    total_earned: int
    total_deducted: int
    net_change: int
    positive_count: int
    negative_count: int
    recent_transactions: list[PointTransaction] = field(default_factory=list)
    progression: list[ProgressionPoint] = field(default_factory=list)
    badges: list[AchievementBadgeStatus] = field(default_factory=list)
    timezone: str = "Asia/Kolkata"


def get_student_profile(
    session: Session,
    student_id: int,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    recent_limit: int = 25,
) -> StudentProfileData:
    """Compute ledger-verified profile stats, progression chart series, and badges."""
    student = session.get(Student, student_id)
    if student is None:
        raise StudentNotFoundError(f"Student id={student_id} not found.")

    settings = get_settings(session)
    tz_name = settings.timezone

    if start_date is not None and end_date is not None and start_date > end_date:
        start_date, end_date = end_date, start_date

    start_utc = (
        local_day_bounds(start_date, tz_name=tz_name)[0]
        if start_date is not None
        else None
    )
    end_utc = (
        local_day_bounds(end_date, tz_name=tz_name)[1]
        if end_date is not None
        else None
    )

    # Unified rank among active students
    unified_rank: int | None = None
    if student.status == "Active":
        board = get_leaderboard(session, period="all_time")
        for entry in board:
            if entry.student_id == student.id:
                unified_rank = entry.rank
                break

    # Chronological ledger transactions within the selected date range
    stmt = (
        select(PointTransaction)
        .options(joinedload(PointTransaction.category), joinedload(PointTransaction.admin))
        .where(PointTransaction.student_id == student.id)
    )
    if start_utc is not None:
        stmt = stmt.where(PointTransaction.created_at >= start_utc)
    if end_utc is not None:
        stmt = stmt.where(PointTransaction.created_at < end_utc)

    chronological = list(
        session.scalars(
            stmt.order_by(PointTransaction.created_at.asc(), PointTransaction.id.asc())
        ).all()
    )

    total_earned = 0
    total_deducted = 0
    positive_count = 0
    negative_count = 0
    progression: list[ProgressionPoint] = []

    for tx in chronological:
        if tx.delta > 0:
            total_earned += int(tx.delta)
            positive_count += 1
        elif tx.delta < 0:
            total_deducted += int(-tx.delta)
            negative_count += 1

        progression.append(
            ProgressionPoint(
                timestamp_local=to_local(tx.created_at, tz_name=tz_name),
                balance_after=int(tx.balance_after),
                delta=int(tx.delta),
                reason=tx.reason,
                txn_id=tx.id,
            )
        )

    recent_transactions = list(reversed(chronological))[:recent_limit]

    # Achievements (locked / unlocked)
    achievements = list(
        session.scalars(
            select(Achievement)
            .where(Achievement.is_active.is_(True))
            .order_by(Achievement.threshold_points.asc(), Achievement.id.asc())
        ).all()
    )
    unlocked_rows = {
        sa.achievement_id: sa.unlocked_at
        for sa in session.scalars(
            select(StudentAchievement).where(StudentAchievement.student_id == student.id)
        ).all()
    }
    badges = [
        AchievementBadgeStatus(
            achievement_id=ach.id,
            name=ach.name,
            description=ach.description or "",
            threshold_points=int(ach.threshold_points),
            icon=ach.icon,
            bonus_points=int(ach.bonus_points),
            unlocked=ach.id in unlocked_rows,
            unlocked_at=unlocked_rows.get(ach.id),
        )
        for ach in achievements
    ]

    return StudentProfileData(
        student=student,
        current_points=int(student.current_points),
        unified_rank=unified_rank,
        total_earned=total_earned,
        total_deducted=total_deducted,
        net_change=total_earned - total_deducted,
        positive_count=positive_count,
        negative_count=negative_count,
        recent_transactions=recent_transactions,
        progression=progression,
        badges=badges,
        timezone=tz_name,
    )
