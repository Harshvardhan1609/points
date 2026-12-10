"""Tests for services/profile_service.py and views/student_profile.py."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import Achievement, Admin, StudentAchievement, create_db_engine, get_session, get_session_factory, init_db
from services.points_service import award, deduct
from services.profile_service import get_student_profile
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "profile_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return engine, factory, admin_id


def test_profile_ledger_sums_date_filter_and_zero_transactions(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            stu_zero = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Zero Txn Student",
                learning_mode="Offline",
            )
            stu_active = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Active Chart Student",
                learning_mode="Online",
            )

            # Student with zero transactions
            zero_profile = get_student_profile(session, stu_zero.id)
            assert zero_profile.current_points == 0
            assert zero_profile.total_earned == 0
            assert zero_profile.total_deducted == 0
            assert zero_profile.positive_count == 0
            assert zero_profile.negative_count == 0
            assert zero_profile.progression == []
            assert zero_profile.recent_transactions == []
            assert len(zero_profile.badges) == 5
            assert all(not b.unlocked for b in zero_profile.badges)

            # Record transactions across two distinct IST dates:
            # Dec 1, 2026 IST: +40, +20
            # Dec 8, 2026 IST: -15, +30
            award(
                session,
                student_id=stu_active.id,
                points=40,
                reason="Dec 1 award A",
                admin_id=admin_id,
                now=datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc),
            )
            award(
                session,
                student_id=stu_active.id,
                points=20,
                reason="Dec 1 award B",
                admin_id=admin_id,
                now=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
            )
            deduct(
                session,
                student_id=stu_active.id,
                points=15,
                reason="Dec 8 deduction",
                admin_id=admin_id,
                now=datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc),
            )
            award(
                session,
                student_id=stu_active.id,
                points=30,
                reason="Dec 8 award C",
                admin_id=admin_id,
                now=datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
            )

            # All-time totals match ledger sums (40 + 20 + 30 = 90 earned, 15 deducted, net = 75)
            full_profile = get_student_profile(session, stu_active.id)
            assert full_profile.current_points == 75
            assert full_profile.unified_rank == 1
            assert full_profile.total_earned == 90
            assert full_profile.total_deducted == 15
            assert full_profile.net_change == 75
            assert full_profile.positive_count == 3
            assert full_profile.negative_count == 1
            assert [p.balance_after for p in full_profile.progression] == [40, 60, 45, 75]
            assert full_profile.badges[0].unlocked is True

            # Date-range filter for Dec 8 only recalculates sums and counts
            dec8_profile = get_student_profile(
                session,
                stu_active.id,
                start_date=date(2026, 12, 8),
                end_date=date(2026, 12, 8),
            )
            assert dec8_profile.current_points == 75
            assert dec8_profile.total_earned == 30
            assert dec8_profile.total_deducted == 15
            assert dec8_profile.net_change == 15
            assert dec8_profile.positive_count == 1
            assert dec8_profile.negative_count == 1
            assert len(dec8_profile.progression) == 2
    finally:
        engine.dispose()


def test_open_profile_from_students_and_leaderboard_ui(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, admin_id = _setup_db(tmp_path, "profile_ui.db")
    with get_session(session_factory=factory) as session:
        s1 = create_student(session, acting_admin_id=admin_id, full_name="Zero UI Student", learning_mode="Offline")
        s2 = create_student(session, acting_admin_id=admin_id, full_name="Chart UI Student", learning_mode="Online")
        award(session, student_id=s2.id, points=25, reason="Initial XP", admin_id=admin_id)
        s1_id, s2_id = s1.id, s2.id

    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        # 1. Open Zero-transaction student profile from Students page
        def _run_students():
            import streamlit as st
            from views.students import render

            st.session_state["admin_id"] = 1
            render()

        at_stu = AppTest.from_function(_run_students).run(timeout=15)
        open_btn = next(b for b in at_stu.button if "Open Student Profile" in b.label)
        open_btn.click().run(timeout=15)
        assert not at_stu.exception
        assert [t.value for t in at_stu.title] == ["Zero UI Student"]
        assert any("No transactions found" in i.value for i in at_stu.info)

        # Back to Students returns cleanly
        back_btn = next(b for b in at_stu.button if "Back to Students" in b.label)
        back_btn.click().run(timeout=15)
        assert [t.value for t in at_stu.title] == ["🎓 Students"]

        # 2. Open Chart student profile from Leaderboard page
        def _run_lb():
            import streamlit as st
            from views.leaderboard import render

            st.session_state["admin_id"] = 1
            render()

        at_lb = AppTest.from_function(_run_lb).run(timeout=15)
        prof_btn = next(b for b in at_lb.button if "Profile" in b.label)
        prof_btn.click().run(timeout=15)
        assert not at_lb.exception
        assert [t.value for t in at_lb.title] == ["Chart UI Student"]
        assert len(at_lb.dataframe) == 1
        assert s1_id != s2_id
    finally:
        engine.dispose()
