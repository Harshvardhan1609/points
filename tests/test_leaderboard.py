"""Tests for services/leaderboard_service.py and views/leaderboard.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import Admin, create_db_engine, get_session, get_session_factory, init_db
from services.leaderboard_service import LeaderboardValidationError, get_leaderboard
from services.points_service import award
from services.settings_service import update_settings
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "leaderboard_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return engine, factory, admin_id


def test_test5_mixed_online_offline_ranking_and_mode_filter_preserves_ranks(tmp_path: Path) -> None:
    """TEST 5: Online and Offline rank together; filtering to Online keeps original ranks."""
    engine, factory, admin_id = _setup_db(tmp_path)
    t0 = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)
    try:
        with get_session(session_factory=factory) as session:
            on1 = create_student(session, acting_admin_id=admin_id, full_name="Aarav On", learning_mode="Online")
            off1 = create_student(session, acting_admin_id=admin_id, full_name="Diya Off", learning_mode="Offline")
            on2 = create_student(session, acting_admin_id=admin_id, full_name="Kabir On", learning_mode="Online")
            off2 = create_student(session, acting_admin_id=admin_id, full_name="Zoya Off", learning_mode="Offline")
            inactive = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Inactive User",
                learning_mode="Online",
                status="Inactive",
            )

            award(session, student_id=on1.id, points=50, reason="Project", admin_id=admin_id, now=t0)
            award(session, student_id=off1.id, points=40, reason="Quiz", admin_id=admin_id, now=t0 + timedelta(minutes=5))
            award(session, student_id=on2.id, points=30, reason="Homework", admin_id=admin_id, now=t0 + timedelta(minutes=10))
            award(session, student_id=off2.id, points=10, reason="Attendance", admin_id=admin_id, now=t0 + timedelta(minutes=15))

            unified = get_leaderboard(session, period="all_time", now=t0)
            assert [(e.rank, e.full_name, e.learning_mode, e.points) for e in unified] == [
                (1, "Aarav On", "Online", 50),
                (2, "Diya Off", "Offline", 40),
                (3, "Kabir On", "Online", 30),
                (4, "Zoya Off", "Offline", 10),
            ]
            assert all(e.student_id != inactive.id for e in unified)

            # Mode filter preserves original ranks (#1 and #3, NOT #1 and #2)
            online_only = get_leaderboard(session, period="all_time", learning_mode="Online", now=t0)
            assert [(e.rank, e.full_name, e.points) for e in online_only] == [
                (1, "Aarav On", 50),
                (3, "Kabir On", 30),
            ]

            offline_only = get_leaderboard(session, period="all_time", learning_mode="Offline", now=t0)
            assert [(e.rank, e.full_name, e.points) for e in offline_only] == [
                (2, "Diya Off", 40),
                (4, "Zoya Off", 10),
            ]

            # Immediate update after an award: Kabir On gets +30 -> 60 XP -> jumps to #1
            award(
                session,
                student_id=on2.id,
                points=30,
                reason="Hackathon win",
                admin_id=admin_id,
                now=t0 + timedelta(minutes=20),
            )
            after_award = get_leaderboard(session, period="all_time", now=t0)
            assert [(e.rank, e.full_name, e.points) for e in after_award] == [
                (1, "Kabir On", 60),
                (2, "Aarav On", 50),
                (3, "Diya Off", 40),
                (4, "Zoya Off", 10),
            ]
    finally:
        engine.dispose()


def test_tie_break_strict_and_shared_rank_setting(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    t0 = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)
    try:
        with get_session(session_factory=factory) as session:
            b_later = create_student(session, acting_admin_id=admin_id, full_name="Alpha Later", learning_mode="Online")
            a_earlier = create_student(session, acting_admin_id=admin_id, full_name="Zeta Earlier", learning_mode="Offline")
            no_tx_b = create_student(session, acting_admin_id=admin_id, full_name="Beta Zero", learning_mode="Online")
            no_tx_a = create_student(session, acting_admin_id=admin_id, full_name="Aman Zero", learning_mode="Offline")

            # Zeta Earlier reaches 20 XP BEFORE Alpha Later -> Zeta wins tie-break despite name!
            award(session, student_id=a_earlier.id, points=20, reason="First", admin_id=admin_id, now=t0)
            award(session, student_id=b_later.id, points=20, reason="Second", admin_id=admin_id, now=t0 + timedelta(minutes=1))

            # Default setting is strict ordering (ranks 1, 2, 3, 4); zero-credit ties sort by name ASC
            strict_board = get_leaderboard(session, now=t0)
            assert [(e.rank, e.full_name, e.points) for e in strict_board] == [
                (1, "Zeta Earlier", 20),
                (2, "Alpha Later", 20),
                (3, "Aman Zero", 0),
                (4, "Beta Zero", 0),
            ]
            assert no_tx_a.id != no_tx_b.id

            # Enable shared_rank in settings -> equal points share displayed rank (1, 1, 3, 3)
            update_settings(session, acting_admin_id=admin_id, leaderboard_tie_break="shared_rank")
            shared_board = get_leaderboard(session, now=t0)
            assert [(e.rank, e.full_name, e.points) for e in shared_board] == [
                (1, "Zeta Earlier", 20),
                (1, "Alpha Later", 20),
                (3, "Aman Zero", 0),
                (3, "Beta Zero", 0),
            ]
    finally:
        engine.dispose()


def test_weekly_and_monthly_period_bounds_and_view_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    # Reference time: Wednesday Dec 9, 2026 12:00 UTC (17:30 IST)
    ref_now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    try:
        with get_session(session_factory=factory) as session:
            s_prev_month = create_student(session, acting_admin_id=admin_id, full_name="November Star")
            s_this_month = create_student(session, acting_admin_id=admin_id, full_name="December Early")
            s_this_week = create_student(session, acting_admin_id=admin_id, full_name="This Week Top")

            # Nov 25 (outside Dec and outside current week)
            award(
                session,
                student_id=s_prev_month.id,
                points=100,
                reason="Nov work",
                admin_id=admin_id,
                now=datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
            )
            # Dec 2 (inside Dec month, outside Mon Dec 7 - Sun Dec 13 week)
            award(
                session,
                student_id=s_this_month.id,
                points=50,
                reason="Dec week 1",
                admin_id=admin_id,
                now=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
            )
            # Dec 8 (inside current week & month)
            award(
                session,
                student_id=s_this_week.id,
                points=25,
                reason="Dec current week",
                admin_id=admin_id,
                now=datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc),
            )

            weekly = get_leaderboard(session, period="weekly", now=ref_now)
            assert [(e.full_name, e.points) for e in weekly] == [
                ("This Week Top", 25),
                ("December Early", 0),
                ("November Star", 0),
            ]

            monthly = get_leaderboard(session, period="monthly", now=ref_now)
            assert [(e.full_name, e.points) for e in monthly] == [
                ("December Early", 50),
                ("This Week Top", 25),
                ("November Star", 0),
            ]

            with pytest.raises(LeaderboardValidationError):
                get_leaderboard(session, period="yearly")

        # Verify views/leaderboard.py renders podium and ranked list cleanly
        monkeypatch.setattr(db_module, "_default_engine", engine)
        monkeypatch.setattr(db_module, "_default_session_factory", None)

        def _run_lb():
            import streamlit as st
            from views.leaderboard import render

            st.session_state["admin_id"] = 1
            render()

        at = AppTest.from_function(_run_lb).run(timeout=15)
        assert not at.exception
        assert [t.value for t in at.title] == ["🏆 Leaderboard"]
    finally:
        engine.dispose()
