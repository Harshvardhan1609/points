"""Tests for Level 1 dashboard service, UI components, and Streamlit views."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import Admin, PointTransaction, create_db_engine, get_session, get_session_factory, init_db
from services.dashboard_service import get_dashboard_summary
from services.student_service import archive_student, create_student
from utils.timezone import utc_now


def _setup_db(tmp_path: Path, name: str = "dashboard_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return engine, factory, admin_id


def test_dashboard_summary_counts_and_recent_students(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            empty_summary = get_dashboard_summary(session)
            assert empty_summary.total_students == 0
            assert empty_summary.total_points_balance == 0
            assert empty_summary.points_awarded_today == 0
            assert empty_summary.transactions_this_week == 0
            assert empty_summary.top_student_points == 0
            assert empty_summary.recent_students == []

            s1 = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Online Active",
                learning_mode="Online",
                status="Active",
            )
            s2 = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Offline Inactive",
                learning_mode="Offline",
                status="Inactive",
            )
            s3 = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Offline Archived",
                learning_mode="Offline",
                status="Active",
            )
            archive_student(session, acting_admin_id=admin_id, student_id=s3.id)

            summary = get_dashboard_summary(session, recent_limit=2)
            assert summary.total_students == 3
            assert summary.online_students == 1
            assert summary.offline_students == 2
            assert summary.active_students == 1
            assert summary.inactive_students == 1
            assert summary.archived_students == 1
            assert summary.total_points_balance == 0
            assert summary.points_awarded_today == 0
            assert summary.transactions_this_week == 0
            assert [s.full_name for s in summary.recent_students] == [
                "Offline Archived",
                "Offline Inactive",
            ]

            # Verify XP cards are wired to real DB data when transactions arrive
            s1.current_points = 35
            session.add(
                PointTransaction(
                    student_id=s1.id,
                    student_name_snapshot=s1.full_name,
                    txn_type="Credit",
                    points=35,
                    delta=35,
                    balance_before=0,
                    balance_after=35,
                    reason="Wired XP test",
                    admin_id=admin_id,
                    idempotency_key="dash-wired-1",
                    created_at=utc_now(),
                )
            )
            session.flush()

            wired_summary = get_dashboard_summary(session)
            assert wired_summary.total_points_balance == 35
            assert wired_summary.points_awarded_today == 35
            assert wired_summary.transactions_this_week == 1
            assert wired_summary.top_student_points == 35
    finally:
        engine.dispose()


def test_app_dashboard_and_students_shell_render(tmp_path: Path, monkeypatch) -> None:
    engine, factory, admin_id = _setup_db(tmp_path, "ui_shell.db")
    with get_session(session_factory=factory) as session:
        create_student(
            session,
            acting_admin_id=admin_id,
            full_name="Maya Singh",
            learning_mode="Online",
        )

    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        # Full auth -> Dashboard flow with styles.css and components/sidebar.py
        at = AppTest.from_file("d:/points/app.py").run(timeout=15)
        at.text_input[0].set_value("admin")
        at.text_input[1].set_value("ClassXP@2026")
        at.button[0].click().run(timeout=15)

        at.text_input[0].set_value("ClassXP@2026")
        at.text_input[1].set_value("StrongPass!123")
        at.text_input[2].set_value("StrongPass!123")
        at.button[0].click().run(timeout=15)

        assert not at.exception
        assert [t.value for t in at.title] == ["📊 Dashboard"]
        assert len(at.dataframe) == 1  # Recent Students Added table

        # Direct Students view check with new components
        def _run_students():
            import streamlit as st
            from components import inject_global_styles
            from views.students import render

            inject_global_styles()
            st.session_state["admin_id"] = 1
            render()

        at_stu = AppTest.from_function(_run_students).run(timeout=15)
        assert not at_stu.exception
        assert [t.value for t in at_stu.title] == ["🎓 Students"]
    finally:
        engine.dispose()
