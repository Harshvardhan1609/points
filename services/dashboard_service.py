"""Aggregation service for the Teacher Dashboard KPIs, rankings, and Plotly analytics."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import PointTransaction, Student
from services.leaderboard_service import LeaderboardEntry, get_leaderboard
from services.points_service import list_transactions
from services.settings_service import get_settings
from utils.timezone import local_day_bounds, to_local, week_bounds


@dataclass(frozen=True, slots=True)
class DailyTrendPoint:
    """Daily aggregated awarded, deducted, and net points."""

    day: date
    awarded: int
    deducted: int
    net: int
    txn_count: int


@dataclass(frozen=True, slots=True)
class MostActiveStudent:
    """Student ranked by transaction count."""

    student_id: int
    student_code: str
    full_name: str
    learning_mode: str
    txn_count: int
    current_points: int


@dataclass(frozen=True, slots=True)
class ModeParticipationStats:
    """Online vs Offline comparison metrics."""

    mode: str
    student_count: int
    active_student_count: int
    txn_count: int
    total_points: int
    total_awarded: int
    avg_points_per_student: float


@dataclass(frozen=True, slots=True)
class DashboardSummary:
    """Complete Teacher Dashboard analytics payload computed via services."""

    total_students: int
    online_students: int
    offline_students: int
    active_students: int
    inactive_students: int
    archived_students: int
    total_points_balance: int
    total_awarded: int
    total_deducted: int
    average_points_per_student: float
    points_awarded_today: int
    transactions_this_week: int
    top_student_points: int
    recent_students: list[Student] = field(default_factory=list)
    top_5_students: list[LeaderboardEntry] = field(default_factory=list)
    recent_transactions: list[PointTransaction] = field(default_factory=list)
    most_active_students: list[MostActiveStudent] = field(default_factory=list)
    daily_trend: list[DailyTrendPoint] = field(default_factory=list)
    active_student_balances: list[int] = field(default_factory=list)
    mode_participation: list[ModeParticipationStats] = field(default_factory=list)
    timezone: str = "Asia/Kolkata"


def get_dashboard_summary(
    session: Session,
    *,
    recent_limit: int = 10,
) -> DashboardSummary:
    """Compute all Teacher Dashboard KPIs, leaderboards, and chart datasets."""
    settings = get_settings(session)
    tz_name = settings.timezone

    all_students = list(session.scalars(select(Student)).all())
    total_students = len(all_students)
    online_students = sum(1 for s in all_students if s.learning_mode == "Online")
    offline_students = sum(1 for s in all_students if s.learning_mode == "Offline")
    active_list = [s for s in all_students if s.status == "Active"]
    active_students = len(active_list)
    inactive_students = sum(1 for s in all_students if s.status == "Inactive")
    archived_students = sum(1 for s in all_students if s.status == "Archived")

    total_points_balance = sum(int(s.current_points) for s in all_students)
    active_balances = [int(s.current_points) for s in active_list]
    average_points_per_student = (
        round(sum(active_balances) / active_students, 2) if active_students > 0 else 0.0
    )
    top_student_points = max(active_balances) if active_balances else 0

    total_awarded = int(
        session.scalar(
            select(func.coalesce(func.sum(PointTransaction.delta), 0)).where(
                PointTransaction.delta > 0
            )
        )
        or 0
    )
    total_deducted = int(
        session.scalar(
            select(func.coalesce(func.sum(-PointTransaction.delta), 0)).where(
                PointTransaction.delta < 0
            )
        )
        or 0
    )

    day_start, day_end = local_day_bounds(tz_name=tz_name)
    points_awarded_today = int(
        session.scalar(
            select(func.coalesce(func.sum(PointTransaction.delta), 0)).where(
                PointTransaction.created_at >= day_start,
                PointTransaction.created_at < day_end,
            )
        )
        or 0
    )

    week_start, week_end = week_bounds(tz_name=tz_name)
    transactions_this_week = int(
        session.scalar(
            select(func.count(PointTransaction.id)).where(
                PointTransaction.created_at >= week_start,
                PointTransaction.created_at < week_end,
            )
        )
        or 0
    )

    recent_students = sorted(
        all_students,
        key=lambda s: (s.created_at, s.id),
        reverse=True,
    )[:recent_limit]

    top_5_students = get_leaderboard(session, period="all_time")[:5]
    recent_transactions = list_transactions(session, limit=recent_limit)

    # Most active students by transaction count
    txn_counts_rows = session.execute(
        select(
            Student.id,
            Student.student_code,
            Student.full_name,
            Student.learning_mode,
            func.count(PointTransaction.id).label("txn_count"),
            Student.current_points,
        )
        .join(PointTransaction, PointTransaction.student_id == Student.id)
        .group_by(
            Student.id,
            Student.student_code,
            Student.full_name,
            Student.learning_mode,
            Student.current_points,
        )
        .order_by(func.count(PointTransaction.id).desc(), Student.current_points.desc(), Student.full_name.asc())
        .limit(5)
    ).all()
    most_active_students = [
        MostActiveStudent(
            student_id=int(sid),
            student_code=str(code),
            full_name=str(name),
            learning_mode=str(mode),
            txn_count=int(cnt),
            current_points=int(pts),
        )
        for sid, code, name, mode, cnt, pts in txn_counts_rows
    ]

    # Daily performance trend & mode participation computed from ledger
    trend_buckets: dict[date, list[int]] = defaultdict(lambda: [0, 0, 0])  # awarded, deducted, count
    mode_txn_counts = {"Online": 0, "Offline": 0}
    mode_awarded = {"Online": 0, "Offline": 0}

    ledger_rows = session.execute(
        select(
            PointTransaction.created_at,
            PointTransaction.delta,
            Student.learning_mode,
        ).join(Student, PointTransaction.student_id == Student.id)
    ).all()

    for created_at, delta, mode in ledger_rows:
        local_day = to_local(created_at, tz_name=tz_name).date()
        bucket = trend_buckets[local_day]
        d_val = int(delta)
        if d_val > 0:
            bucket[0] += d_val
        else:
            bucket[1] += -d_val
        bucket[2] += 1

        if mode in mode_txn_counts:
            mode_txn_counts[mode] += 1
            if d_val > 0:
                mode_awarded[mode] += d_val

    daily_trend = [
        DailyTrendPoint(
            day=d,
            awarded=vals[0],
            deducted=vals[1],
            net=vals[0] - vals[1],
            txn_count=vals[2],
        )
        for d, vals in sorted(trend_buckets.items())
    ]

    mode_participation: list[ModeParticipationStats] = []
    for mode in ("Online", "Offline"):
        mode_all = [s for s in all_students if s.learning_mode == mode]
        mode_active = [s for s in active_list if s.learning_mode == mode]
        mode_pts_sum = sum(int(s.current_points) for s in mode_active)
        avg_pts = round(mode_pts_sum / len(mode_active), 2) if mode_active else 0.0
        mode_participation.append(
            ModeParticipationStats(
                mode=mode,
                student_count=len(mode_all),
                active_student_count=len(mode_active),
                txn_count=mode_txn_counts[mode],
                total_points=sum(int(s.current_points) for s in mode_all),
                total_awarded=mode_awarded[mode],
                avg_points_per_student=avg_pts,
            )
        )

    return DashboardSummary(
        total_students=total_students,
        online_students=online_students,
        offline_students=offline_students,
        active_students=active_students,
        inactive_students=inactive_students,
        archived_students=archived_students,
        total_points_balance=total_points_balance,
        total_awarded=total_awarded,
        total_deducted=total_deducted,
        average_points_per_student=average_points_per_student,
        points_awarded_today=points_awarded_today,
        transactions_this_week=transactions_this_week,
        top_student_points=top_student_points,
        recent_students=recent_students,
        top_5_students=top_5_students,
        recent_transactions=recent_transactions,
        most_active_students=most_active_students,
        daily_trend=daily_trend,
        active_student_balances=active_balances,
        mode_participation=mode_participation,
        timezone=tz_name,
    )
