"""SQLAlchemy 2.x ORM models for ClassXP."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from sqlalchemy.types import DateTime, TypeDecorator

from utils.timezone import to_local, utc_now


class UTCDateTime(TypeDecorator):
    """Store datetimes in UTC and always return timezone-aware UTC datetimes."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all ClassXP ORM models."""


class TimestampMixin:
    """Standard UTC audit timestamps on every table."""

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class SchemaVersion(Base):
    """Tracks applied schema migrations."""

    __tablename__ = "schema_version"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        default=utc_now,
        nullable=False,
    )


class Admin(TimestampMixin, Base):
    """Teacher and administrator user accounts."""

    __tablename__ = "admins"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'teacher')", name="ck_admins_role"),
        CheckConstraint("failed_attempts >= 0", name="ck_admins_failed_attempts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="teacher")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    transactions: Mapped[list["PointTransaction"]] = relationship(back_populates="admin")


class Student(TimestampMixin, Base):
    """Enrolled student profiles and cached XP balances."""

    __tablename__ = "students"
    __table_args__ = (
        CheckConstraint(
            "learning_mode IN ('Online', 'Offline')",
            name="ck_students_learning_mode",
        ),
        CheckConstraint(
            "status IN ('Active', 'Inactive', 'Archived')",
            name="ck_students_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    photo_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    learning_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="Offline")
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    enrollment_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=lambda: to_local(utc_now()).date(),
    )
    current_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="Active")
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    transactions: Mapped[list["PointTransaction"]] = relationship(back_populates="student")
    student_achievements: Mapped[list["StudentAchievement"]] = relationship(
        back_populates="student",
        cascade="all, delete-orphan",
    )


class ActivityCategory(TimestampMixin, Base):
    """Point award/deduction activity categories."""

    __tablename__ = "activity_categories"
    __table_args__ = (
        CheckConstraint("default_points > 0", name="ck_activity_categories_default_points"),
        CheckConstraint(
            "classification IN ('Positive', 'Negative')",
            name="ck_activity_categories_classification",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    default_points: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    classification: Mapped[str] = mapped_column(String(20), nullable=False, default="Positive")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    transactions: Mapped[list["PointTransaction"]] = relationship(back_populates="category")


class PointTransaction(TimestampMixin, Base):
    """Immutable ledger of student XP credits, debits, and reversals."""

    __tablename__ = "point_transactions"
    __table_args__ = (
        CheckConstraint("txn_type IN ('Credit', 'Debit')", name="ck_point_transactions_txn_type"),
        CheckConstraint("points > 0", name="ck_point_transactions_points_positive"),
        Index("ix_point_transactions_student_id", "student_id"),
        Index("ix_point_transactions_created_at", "created_at"),
        Index("ix_point_transactions_category_id", "category_id"),
        Index("ix_point_transactions_batch_id", "batch_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="RESTRICT"),
        nullable=False,
    )
    student_name_snapshot: Mapped[str] = mapped_column(String(150), nullable=False)
    txn_type: Mapped[str] = mapped_column(String(20), nullable=False)
    points: Mapped[int] = mapped_column(Integer, nullable=False)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_before: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("activity_categories.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    comments: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    admin_id: Mapped[int] = mapped_column(
        ForeignKey("admins.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reversal_of_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("point_transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    batch_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    student: Mapped["Student"] = relationship(back_populates="transactions")
    category: Mapped[Optional["ActivityCategory"]] = relationship(back_populates="transactions")
    admin: Mapped["Admin"] = relationship(back_populates="transactions")
    reversed_transaction: Mapped[Optional["PointTransaction"]] = relationship(
        remote_side=[id],
        uselist=False,
    )


class Achievement(TimestampMixin, Base):
    """Milestone XP badges students can unlock."""

    __tablename__ = "achievements"
    __table_args__ = (
        CheckConstraint("threshold_points > 0", name="ck_achievements_threshold_points"),
        CheckConstraint("bonus_points >= 0", name="ck_achievements_bonus_points"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    threshold_points: Mapped[int] = mapped_column(Integer, nullable=False)
    icon: Mapped[str] = mapped_column(String(32), nullable=False, default="🏆")
    bonus_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    student_achievements: Mapped[list["StudentAchievement"]] = relationship(
        back_populates="achievement",
    )


class StudentAchievement(TimestampMixin, Base):
    """Join table recording achievements unlocked by students."""

    __tablename__ = "student_achievements"
    __table_args__ = (
        UniqueConstraint(
            "student_id",
            "achievement_id",
            name="uq_student_achievements_student_achievement",
        ),
        Index("ix_student_achievements_student_id", "student_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
    )
    achievement_id: Mapped[int] = mapped_column(
        ForeignKey("achievements.id", ondelete="RESTRICT"),
        nullable=False,
    )
    unlocked_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        default=utc_now,
        nullable=False,
    )

    student: Mapped["Student"] = relationship(back_populates="student_achievements")
    achievement: Mapped["Achievement"] = relationship(back_populates="student_achievements")


class ApplicationSetting(TimestampMixin, Base):
    """Key-value store for persistent application settings."""

    __tablename__ = "application_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


def _next_student_code_number(session: Session) -> int:
    """Compute the next sequential integer suffix for STU-XXXX student codes."""
    existing_codes = session.scalars(select(Student.student_code)).all()
    max_num = 0
    for code in existing_codes:
        if code and code.startswith("STU-"):
            suffix = code[4:]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
    max_id = session.scalar(select(Student.id).order_by(Student.id.desc()).limit(1)) or 0
    return max(max_num, max_id) + 1


@event.listens_for(Session, "before_flush")
def _auto_assign_student_codes(session: Session, flush_context, instances) -> None:
    """Auto-generate STU-XXXX student_code values when omitted on new Student rows."""
    pending = [
        obj for obj in session.new if isinstance(obj, Student) and not obj.student_code
    ]
    if not pending:
        return
    next_num = _next_student_code_number(session)
    for student in pending:
        student.student_code = f"STU-{next_num:04d}"
        next_num += 1
