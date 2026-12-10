"""Tests for services/achievement_service.py and views/achievements.py."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import Achievement, Admin, StudentAchievement, create_db_engine, get_session, get_session_factory, init_db
from services.achievement_service import (
    AchievementValidationError,
    create_achievement,
    delete_achievement,
    list_achievements,
    list_student_achievement_progress,
    list_unlock_history,
    update_achievement,
)
from services.auth_service import MissingActingAdminError
from services.points_service import award, get_balance, list_transactions, reconcile, reverse
from services.settings_service import update_settings
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "achievements_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return engine, factory, admin_id


def test_crossing_50_unlocks_rising_star_once_and_kept_on_reversal(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            stu = create_student(session, acting_admin_id=admin_id, full_name="Badge Learner")

            # Set bonus_points=10 on Rising Star, while bonus_on_achievement setting is OFF (default)
            rising_star = session.scalar(select(Achievement).where(Achievement.name == "Rising Star"))
            assert rising_star is not None
            update_achievement(
                session,
                acting_admin_id=admin_id,
                achievement_id=rising_star.id,
                bonus_points=10,
            )

            # Award +30 (below 50) -> no unlock
            res1 = award(session, student_id=stu.id, points=30, reason="Step 1", admin_id=admin_id)
            assert res1.unlocked_achievements == ()
            assert list_unlock_history(session, student_id=stu.id) == []

            # Award +25 (total 55 >= 50) -> unlocks Rising Star once, NO bonus since setting is Off
            res2 = award(session, student_id=stu.id, points=25, reason="Step 2", admin_id=admin_id)
            assert res2.unlocked_achievements == ("Rising Star",)
            assert get_balance(session, stu.id) == 55
            history = list_unlock_history(session, student_id=stu.id)
            assert len(history) == 1
            assert history[0].achievement_name == "Rising Star"
            assert history[0].unlocked_at is not None

            # Award +10 (total 65) -> never double-unlocks Rising Star
            res3 = award(session, student_id=stu.id, points=10, reason="Step 3", admin_id=admin_id)
            assert res3.unlocked_achievements == ()
            assert len(list_unlock_history(session, student_id=stu.id)) == 1

            # Reversing Step 2 drops balance below 50 (40 XP), but badge stays unlocked
            assert res2.transaction is not None
            reverse(
                session,
                transaction_id=res2.transaction.id,
                admin_id=admin_id,
                reason="Undo Step 2",
            )
            assert get_balance(session, stu.id) == 40
            assert len(list_unlock_history(session, student_id=stu.id)) == 1

            # Re-crossing 50 does not double-unlock Rising Star
            res4 = award(session, student_id=stu.id, points=15, reason="Re-cross", admin_id=admin_id)
            assert res4.unlocked_achievements == ()
            assert len(list_unlock_history(session, student_id=stu.id)) == 1
            assert reconcile(session) == []
    finally:
        engine.dispose()


def test_bonus_on_achievement_enabled_grants_ledger_transaction(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            update_settings(session, acting_admin_id=admin_id, bonus_on_achievement=True)
            rising_star = session.scalar(select(Achievement).where(Achievement.name == "Rising Star"))
            assert rising_star is not None
            update_achievement(
                session,
                acting_admin_id=admin_id,
                achievement_id=rising_star.id,
                bonus_points=15,
            )

            stu = create_student(session, acting_admin_id=admin_id, full_name="Bonus Earner")
            res = award(session, student_id=stu.id, points=50, reason="Milestone push", admin_id=admin_id)
            assert res.unlocked_achievements == ("Rising Star",)

            # Balance is 50 + 15 bonus = 65 XP
            assert get_balance(session, stu.id) == 65
            txns = list_transactions(session, student_id=stu.id)
            assert len(txns) == 2
            bonus_tx = next(t for t in txns if t.reason == "Achievement bonus")
            assert bonus_tx.points == 15
            assert bonus_tx.balance_before == 50
            assert bonus_tx.balance_after == 65
            assert reconcile(session) == []
    finally:
        engine.dispose()


def test_achievement_crud_progress_and_view_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, admin_id = _setup_db(tmp_path, "ach_ui.db")
    try:
        with get_session(session_factory=factory) as session:
            with pytest.raises(MissingActingAdminError):
                create_achievement(session, acting_admin_id=None, name="No Admin", threshold_points=10)
            with pytest.raises(AchievementValidationError):
                create_achievement(session, acting_admin_id=admin_id, name="Rising Star", threshold_points=50)
            with pytest.raises(AchievementValidationError):
                create_achievement(session, acting_admin_id=admin_id, name="Zero", threshold_points=0)

            unused = create_achievement(
                session,
                acting_admin_id=admin_id,
                name="Temp Badge",
                threshold_points=10,
                icon="🎯",
            )
            assert delete_achievement(session, acting_admin_id=admin_id, achievement_id=unused.id) == "deleted"

            stu = create_student(session, acting_admin_id=admin_id, full_name="Progress Tester")
            award(session, student_id=stu.id, points=60, reason="Unlock Rising Star", admin_id=admin_id)

            rising_star = session.scalar(select(Achievement).where(Achievement.name == "Rising Star"))
            assert rising_star is not None
            # Unlocked achievement is soft-deactivated instead of hard-deleted
            assert delete_achievement(session, acting_admin_id=admin_id, achievement_id=rising_star.id) == "deactivated"
            # Re-activate for UI check
            update_achievement(session, acting_admin_id=admin_id, achievement_id=rising_star.id, is_active=True)

            prog = list_student_achievement_progress(session)
            assert len(prog) == 1
            assert prog[0].unlocked_count == 1
            assert prog[0].next_badge_name == "Active Learner"
            assert prog[0].points_remaining == 40
            assert len(list_achievements(session)) == 5

        monkeypatch.setattr(db_module, "_default_engine", engine)
        monkeypatch.setattr(db_module, "_default_session_factory", None)

        def _run_ach():
            import streamlit as st
            from views.achievements import render

            st.session_state["admin_id"] = 1
            render()

        at = AppTest.from_function(_run_ach).run(timeout=15)
        assert not at.exception
        assert [t.value for t in at.title] == ["🎖️ Achievements"]
        assert len(at.dataframe) == 2  # Progress table + Unlock History table
    finally:
        engine.dispose()
