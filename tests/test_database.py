"""Tests for ClassXP database layer, timezone utilities, logging, and app imports."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

import config
from db import (
    Achievement,
    ActivityCategory,
    Admin,
    ApplicationSetting,
    PointTransaction,
    SchemaVersion,
    Student,
    StudentAchievement,
    create_db_engine,
    get_session,
    get_session_factory,
    init_db,
)
from utils.logging_config import setup_logging
from utils.timezone import (
    local_day_bounds,
    month_bounds,
    to_local,
    utc_now,
    week_bounds,
)


def _temp_db_url(tmp_path: Path, name: str = "test_classxp.db") -> str:
    return f"sqlite:///{(tmp_path / name).as_posix()}"


def test_init_db_idempotent_and_pragmas(tmp_path: Path) -> None:
    db_url = _temp_db_url(tmp_path)
    engine = create_db_engine(db_url)
    try:
        init_db(engine=engine)
        init_db(engine=engine)  # Must be idempotent on second run

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        expected_tables = {
            "admins",
            "students",
            "point_transactions",
            "activity_categories",
            "achievements",
            "student_achievements",
            "application_settings",
            "schema_version",
        }
        assert expected_tables.issubset(tables)

        tx_indexes = {idx["name"] for idx in inspector.get_indexes("point_transactions")}
        assert "ix_point_transactions_student_id" in tx_indexes
        assert "ix_point_transactions_created_at" in tx_indexes
        assert "ix_point_transactions_category_id" in tx_indexes
        assert "ix_point_transactions_batch_id" in tx_indexes

        with engine.connect() as conn:
            fk_enabled = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
            journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
            assert fk_enabled == 1
            assert str(journal_mode).lower() == "wal"

        factory = get_session_factory(engine=engine)
        with get_session(session_factory=factory) as session:
            versions = session.scalars(select(SchemaVersion)).all()
            assert len(versions) == 1
            assert versions[0].version == 1

            settings = {
                s.key: s.value
                for s in session.scalars(select(ApplicationSetting)).all()
            }
            assert settings == {
                "allow_negative_balance": "false",
                "bonus_on_achievement": "false",
                "duplicate_window_seconds": "60",
                "auto_backup_days": "0",
            }

            categories = session.scalars(select(ActivityCategory)).all()
            assert len(categories) == 8
            assert {c.name for c in categories} == {
                "Participation",
                "Discipline",
                "Assignments",
                "Creativity",
                "Teamwork",
                "Leadership",
                "Attendance",
                "Special Challenges",
            }

            achievements = session.scalars(
                select(Achievement).order_by(Achievement.threshold_points)
            ).all()
            assert [(a.threshold_points, a.name) for a in achievements] == [
                (50, "Rising Star"),
                (100, "Active Learner"),
                (250, "Knowledge Champion"),
                (500, "Classroom Legend"),
                (1000, "XP Master"),
            ]
    finally:
        engine.dispose()


def test_foreign_key_violations_raise(tmp_path: Path) -> None:
    engine = create_db_engine(_temp_db_url(tmp_path))
    try:
        init_db(engine=engine)
        factory = get_session_factory(engine=engine)

        with pytest.raises(IntegrityError):
            with get_session(session_factory=factory) as session:
                session.add(
                    PointTransaction(
                        student_id=9999,
                        student_name_snapshot="Ghost Student",
                        txn_type="Credit",
                        points=10,
                        delta=10,
                        balance_before=0,
                        balance_after=10,
                        category_id=None,
                        reason="Invalid FK test",
                        admin_id=9999,
                        idempotency_key="fk-violation-1",
                    )
                )

        with pytest.raises(IntegrityError):
            with get_session(session_factory=factory) as session:
                session.add(
                    StudentAchievement(
                        student_id=9999,
                        achievement_id=9999,
                    )
                )
    finally:
        engine.dispose()


def test_check_and_unique_constraints(tmp_path: Path) -> None:
    engine = create_db_engine(_temp_db_url(tmp_path))
    try:
        init_db(engine=engine)
        factory = get_session_factory(engine=engine)

        with get_session(session_factory=factory) as session:
            admin = Admin(
                username="teacher1",
                password_hash="hashed",
                display_name="Teacher One",
                role="teacher",
            )
            student = Student(
                full_name="Aarav Sharma",
                learning_mode="Online",
                status="Active",
            )
            session.add_all([admin, student])
            session.flush()
            admin_id = admin.id
            student_id = student.id
            assert student.student_code == "STU-0001"

        # Invalid learning_mode
        with pytest.raises(IntegrityError):
            with get_session(session_factory=factory) as session:
                session.add(Student(full_name="Bad Mode", learning_mode="Hybrid"))

        # Invalid status
        with pytest.raises(IntegrityError):
            with get_session(session_factory=factory) as session:
                session.add(Student(full_name="Bad Status", status="Suspended"))

        # Non-positive points in PointTransaction
        with pytest.raises(IntegrityError):
            with get_session(session_factory=factory) as session:
                session.add(
                    PointTransaction(
                        student_id=student_id,
                        student_name_snapshot="Aarav Sharma",
                        txn_type="Credit",
                        points=0,
                        delta=0,
                        balance_before=0,
                        balance_after=0,
                        reason="Zero points",
                        admin_id=admin_id,
                        idempotency_key="zero-pts",
                    )
                )

        # Single reversal constraint (reversal_of_id is unique)
        with get_session(session_factory=factory) as session:
            original = PointTransaction(
                student_id=student_id,
                student_name_snapshot="Aarav Sharma",
                txn_type="Credit",
                points=20,
                delta=20,
                balance_before=0,
                balance_after=20,
                reason="Quiz win",
                admin_id=admin_id,
                idempotency_key="orig-1",
            )
            session.add(original)
            session.flush()
            original_id = original.id

            session.add(
                PointTransaction(
                    student_id=student_id,
                    student_name_snapshot="Aarav Sharma",
                    txn_type="Debit",
                    points=20,
                    delta=-20,
                    balance_before=20,
                    balance_after=0,
                    reason="Reversal",
                    admin_id=admin_id,
                    reversal_of_id=original_id,
                    idempotency_key="rev-1",
                )
            )

        with pytest.raises(IntegrityError):
            with get_session(session_factory=factory) as session:
                session.add(
                    PointTransaction(
                        student_id=student_id,
                        student_name_snapshot="Aarav Sharma",
                        txn_type="Debit",
                        points=20,
                        delta=-20,
                        balance_before=0,
                        balance_after=-20,
                        reason="Duplicate reversal",
                        admin_id=admin_id,
                        reversal_of_id=original_id,
                        idempotency_key="rev-2",
                    )
                )
    finally:
        engine.dispose()


def test_restart_preserves_data_and_rollback(tmp_path: Path) -> None:
    db_url = _temp_db_url(tmp_path, "persist.db")

    engine1 = create_db_engine(db_url)
    try:
        init_db(engine=engine1)
        factory1 = get_session_factory(engine=engine1)

        with get_session(session_factory=factory1) as session:
            session.add(Student(full_name="Priya Patel", current_points=45))

        # Trigger rollback on error
        with pytest.raises(RuntimeError):
            with get_session(session_factory=factory1) as session:
                session.add(Student(full_name="Rolled Back Student"))
                raise RuntimeError("Force rollback")
    finally:
        engine1.dispose()

    # Simulate app restart with a fresh engine and init_db()
    engine2 = create_db_engine(db_url)
    try:
        init_db(engine=engine2)
        factory2 = get_session_factory(engine=engine2)
        with get_session(session_factory=factory2) as session:
            students = session.scalars(select(Student)).all()
            assert len(students) == 1
            assert students[0].full_name == "Priya Patel"
            assert students[0].current_points == 45
            assert students[0].student_code == "STU-0001"
            assert students[0].created_at.tzinfo is not None
    finally:
        engine2.dispose()


def test_timezone_and_logging_and_app_imports(tmp_path: Path) -> None:
    now = utc_now()
    assert now.tzinfo == timezone.utc

    local_dt = to_local(datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc))
    assert local_dt.hour == 5 and local_dt.minute == 30
    assert str(local_dt.tzinfo) == config.DEFAULT_TIMEZONE

    day_start, day_end = local_day_bounds(date(2026, 12, 9))
    assert day_start == datetime(2026, 12, 8, 18, 30, tzinfo=timezone.utc)
    assert day_end == datetime(2026, 12, 9, 18, 30, tzinfo=timezone.utc)

    wk_start, wk_end = week_bounds(date(2026, 12, 9))  # Wednesday -> Monday Dec 7
    assert wk_start == datetime(2026, 12, 6, 18, 30, tzinfo=timezone.utc)
    assert (wk_end - wk_start).days == 7

    mo_start, mo_end = month_bounds(date(2026, 12, 9))
    assert mo_start == datetime(2026, 11, 30, 18, 30, tzinfo=timezone.utc)
    assert mo_end == datetime(2026, 12, 31, 18, 30, tzinfo=timezone.utc)

    log_path = tmp_path / "test.log"
    logger = setup_logging(log_file=log_path)
    logger.info("Test log entry")
    assert log_path.exists()
    assert "Test log entry" in log_path.read_text(encoding="utf-8")

    # Verify app and all 9 view modules import cleanly
    import app  # noqa: F401
    import views

    assert len(views.__all__) == 9
