"""Final reliability tests: TEST 6 restart persistence, security guards, demo seed, and error wrappers."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import app as app_module
from db import (
    Achievement,
    ActivityCategory,
    Admin,
    PointTransaction,
    Student,
    StudentAchievement,
    create_db_engine,
    get_session,
    get_session_factory,
    init_db,
)
from scripts.seed_demo import seed_demo_data
from services.achievement_service import create_achievement, delete_achievement, update_achievement
from services.auth_service import MissingActingAdminError, change_password
from services.backup_service import (
    BackupValidationError,
    create_backup,
    read_backup_bytes,
    restore_backup,
)
from services.category_service import create_category, delete_category, update_category
from services.points_service import award, bulk_award, bulk_deduct, deduct, get_balance, list_transactions, reconcile, reverse
from services.settings_service import get_settings, update_settings
from services.student_service import (
    StudentValidationError,
    archive_student,
    commit_student_import,
    create_student,
    delete_student,
    list_students,
    preview_student_import,
    restore_student,
    update_student,
)


def test_test6_restart_persistence_full_state(tmp_path: Path) -> None:
    """TEST 6: Restarting with a new engine on the same DB file preserves identical data."""
    db_path = tmp_path / "restart_persist.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    engine1 = create_db_engine(db_url)
    init_db(engine=engine1)
    factory1 = get_session_factory(engine=engine1)

    with get_session(session_factory=factory1) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id

        change_password(
            session,
            acting_admin_id=admin_id,
            current_password="ClassXP@2026",
            new_password="RestartSecure!99",
            confirm_password="RestartSecure!99",
        )
        update_settings(
            session,
            acting_admin_id=admin_id,
            app_name="Restart Academy",
            allow_negative_balance=True,
            duplicate_window_seconds=45,
        )
        cat = create_category(
            session,
            acting_admin_id=admin_id,
            name="Peer Review",
            default_points=15,
            classification="Positive",
        )
        s1 = create_student(session, acting_admin_id=admin_id, full_name="Persist Online", learning_mode="Online")
        s2 = create_student(session, acting_admin_id=admin_id, full_name="Persist Offline", learning_mode="Offline")

        r1 = award(session, student_id=s1.id, points=55, reason="Milestone", category_id=cat.id, admin_id=admin_id)
        deduct(session, student_id=s2.id, points=5, reason="Late", admin_id=admin_id)
        assert r1.transaction is not None
        tx_count_before = len(list_transactions(session))
        s1_bal_before = get_balance(session, s1.id)
        s2_bal_before = get_balance(session, s2.id)
        s1_id, s2_id = s1.id, s2.id

    engine1.dispose()

    # Simulate restart + upgrade check (init_db again on existing populated DB)
    engine2 = create_db_engine(db_url)
    try:
        init_db(engine=engine2)
        factory2 = get_session_factory(engine=engine2)
        with get_session(session_factory=factory2) as session:
            settings_after = get_settings(session)
            assert settings_after.app_name == "Restart Academy"
            assert settings_after.allow_negative_balance is True
            assert settings_after.duplicate_window_seconds == 45

            students_after = list_students(session, status="All")
            assert len(students_after) == 2
            assert get_balance(session, s1_id) == s1_bal_before == 55
            assert get_balance(session, s2_id) == s2_bal_before == -5
            assert len(list_transactions(session)) == tx_count_before
            assert reconcile(session) == []

            unlocks = session.scalars(
                select(StudentAchievement).where(StudentAchievement.student_id == s1_id)
            ).all()
            assert len(unlocks) == 1
            assert session.scalar(select(ActivityCategory).where(ActivityCategory.name == "Peer Review")) is not None
    finally:
        engine2.dispose()


def test_security_acting_admin_and_upload_sanitization(tmp_path: Path) -> None:
    db_path = tmp_path / "sec.db"
    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    try:
        with get_session(session_factory=factory) as session:
            with pytest.raises(MissingActingAdminError):
                change_password(session, acting_admin_id=None, current_password="a", new_password="b"*8, confirm_password="b"*8)
            with pytest.raises(MissingActingAdminError):
                create_student(session, acting_admin_id=None, full_name="X")
            with pytest.raises(MissingActingAdminError):
                update_student(session, acting_admin_id=None, student_id=1, full_name="X")
            with pytest.raises(MissingActingAdminError):
                archive_student(session, acting_admin_id=None, student_id=1)
            with pytest.raises(MissingActingAdminError):
                restore_student(session, acting_admin_id=None, student_id=1)
            with pytest.raises(MissingActingAdminError):
                delete_student(session, acting_admin_id=None, student_id=1)

            sample_csv = Path("d:/points/sample_students.csv").read_bytes()
            prev = preview_student_import(session, sample_csv, "sample_students.csv")
            with pytest.raises(MissingActingAdminError):
                commit_student_import(session, acting_admin_id=None, preview=prev)

            with pytest.raises(MissingActingAdminError):
                award(session, student_id=1, points=5, reason="R", admin_id=None)
            with pytest.raises(MissingActingAdminError):
                deduct(session, student_id=1, points=5, reason="R", admin_id=None)
            with pytest.raises(MissingActingAdminError):
                bulk_award(session, student_ids=[1], points=5, reason="R", admin_id=None)
            with pytest.raises(MissingActingAdminError):
                bulk_deduct(session, student_ids=[1], points=5, reason="R", admin_id=None)
            with pytest.raises(MissingActingAdminError):
                reverse(session, transaction_id=1, admin_id=None, reason="R")

            with pytest.raises(MissingActingAdminError):
                create_category(session, acting_admin_id=None, name="C", default_points=5)
            with pytest.raises(MissingActingAdminError):
                update_category(session, acting_admin_id=None, category_id=1, name="C")
            with pytest.raises(MissingActingAdminError):
                delete_category(session, acting_admin_id=None, category_id=1)

            with pytest.raises(MissingActingAdminError):
                update_settings(session, acting_admin_id=None, app_name="X")

            with pytest.raises(MissingActingAdminError):
                create_achievement(session, acting_admin_id=None, name="A", threshold_points=10)
            with pytest.raises(MissingActingAdminError):
                update_achievement(session, acting_admin_id=None, achievement_id=1, name="A")
            with pytest.raises(MissingActingAdminError):
                delete_achievement(session, acting_admin_id=None, achievement_id=1)

            with pytest.raises(MissingActingAdminError):
                create_backup(session, acting_admin_id=None, db_path=db_path, backups_dir=tmp_path)
            with pytest.raises(MissingActingAdminError):
                restore_backup(session, acting_admin_id=None, backup_filename="x.zip", db_path=db_path, backups_dir=tmp_path)

            # Path traversal filename rejected
            with pytest.raises(BackupValidationError):
                read_backup_bytes("../secret.db", backups_dir=tmp_path)

            # Oversized CSV import rejected
            with pytest.raises(StudentValidationError):
                preview_student_import(session, b"a" * (10 * 1024 * 1024 + 1), "huge.csv")
    finally:
        engine.dispose()


def test_seed_demo_idempotent_and_safe_page_runner(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'demo.db').as_posix()}")
    try:
        res1 = seed_demo_data(engine=engine)
        assert res1["students_created"] == 10
        assert res1["transactions_created"] > 10

        res2 = seed_demo_data(engine=engine)
        assert res2["students_created"] == 0
        assert res2["transactions_created"] == 0

        factory = get_session_factory(engine=engine)
        with get_session(session_factory=factory) as session:
            assert reconcile(session) == []
    finally:
        engine.dispose()

    # Global safe_page_runner catches unexpected errors without showing stack trace
    def _broken_view():
        from app import safe_page_runner

        def broken():
            raise RuntimeError("secret internal stack detail")

        wrapped = safe_page_runner(broken, "broken_test")
        wrapped()

    at = AppTest.from_function(_broken_view).run(timeout=15)
    assert not at.exception
    assert any("An unexpected error occurred" in e.value for e in at.error)
    assert not any("secret internal stack detail" in e.value for e in at.error)
