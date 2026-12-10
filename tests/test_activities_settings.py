"""Tests for category_service, settings_service, views/activities.py, and views/settings.py."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import ActivityCategory, Admin, create_db_engine, get_session, get_session_factory, init_db
from services.auth_service import MissingActingAdminError
from services.category_service import (
    CategoryValidationError,
    create_category,
    delete_category,
    list_categories,
    update_category,
)
from services.points_service import NegativeBalanceError, award, deduct
from services.settings_service import SettingsValidationError, get_settings, update_settings
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "act_settings.db"):
    db_url = f"sqlite:///{(tmp_path / name).as_posix()}"
    engine = create_db_engine(db_url)
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return db_url, engine, factory, admin_id


def test_category_crud_soft_deactivate_and_points_quick_buttons(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, engine, factory, admin_id = _setup_db(tmp_path)
    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        with get_session(session_factory=factory) as session:
            with pytest.raises(MissingActingAdminError):
                create_category(session, acting_admin_id=None, name="No Admin", default_points=5)

            with pytest.raises(CategoryValidationError):
                create_category(session, acting_admin_id=admin_id, name="Participation", default_points=10)

            with pytest.raises(CategoryValidationError):
                create_category(session, acting_admin_id=admin_id, name="Bad Pts", default_points=0)

            custom_unused = create_category(
                session,
                acting_admin_id=admin_id,
                name="Answering a question",
                description="Quick answer in class",
                default_points=5,
                classification="Positive",
            )
            custom_used = create_category(
                session,
                acting_admin_id=admin_id,
                name="Helping a peer",
                default_points=10,
                classification="Positive",
            )
            stu = create_student(session, acting_admin_id=admin_id, full_name="Category Tester")

            # Use custom_used in a point transaction
            award(
                session,
                student_id=stu.id,
                points=10,
                reason="Helping a peer",
                category_id=custom_used.id,
                admin_id=admin_id,
            )

            # Unused category is hard-deleted; used category is soft-deactivated
            assert delete_category(session, acting_admin_id=admin_id, category_id=custom_unused.id) == "deleted"
            assert delete_category(session, acting_admin_id=admin_id, category_id=custom_used.id) == "deactivated"

            cats_after = {c.name: c for c in list_categories(session, include_inactive=True)}
            assert "Answering a question" not in cats_after
            assert cats_after["Helping a peer"].is_active is False

            # Edit seeded category 'Participation' default points from 10 -> 35
            part = cats_after["Participation"]
            update_category(
                session,
                acting_admin_id=admin_id,
                category_id=part.id,
                default_points=35,
            )

        # Verify views/points.py reflects updated default (+35) and omits deactivated category
        def _run_points():
            import streamlit as st
            from views.points import render

            st.session_state["admin_id"] = 1
            render()

        at_pts = AppTest.from_function(_run_points).run(timeout=15)
        assert not at_pts.exception
        labels = [b.label for b in at_pts.button]
        assert "Participation (+35)" in labels
        assert not any("Helping a peer" in lbl for lbl in labels)
    finally:
        engine.dispose()


def test_settings_persistence_and_negative_balance_toggle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_url, engine1, factory1, admin_id = _setup_db(tmp_path, "settings_persist.db")
    try:
        with get_session(session_factory=factory1) as session:
            defaults = get_settings(session)
            assert defaults.allow_negative_balance is False
            assert defaults.bonus_on_achievement is False
            assert defaults.duplicate_window_seconds == 60
            assert defaults.timezone == "Asia/Kolkata"
            assert defaults.app_name == "ClassXP"

            with pytest.raises(SettingsValidationError):
                update_settings(session, acting_admin_id=admin_id, timezone="Invalid/Zone")
            with pytest.raises(SettingsValidationError):
                update_settings(session, acting_admin_id=admin_id, duplicate_window_seconds=-5)
            with pytest.raises(SettingsValidationError):
                update_settings(session, acting_admin_id=admin_id, app_name="   ")

            stu = create_student(session, acting_admin_id=admin_id, full_name="Balance Toggle Student")
            stu_id = stu.id

            # Negative balance disabled -> deduction from 0 fails
            with pytest.raises(NegativeBalanceError):
                deduct(session, student_id=stu_id, points=10, reason="Test block", admin_id=admin_id)
    finally:
        engine1.dispose()

    # Use views/settings.py UI to update settings and toggle allow_negative_balance
    engine2 = create_db_engine(db_url)
    monkeypatch.setattr(db_module, "_default_engine", engine2)
    monkeypatch.setattr(db_module, "_default_session_factory", None)
    try:
        def _run_settings():
            import streamlit as st
            from views.settings import render

            st.session_state["admin_id"] = 1
            render()

        at_set = AppTest.from_function(_run_settings).run(timeout=15)
        assert not at_set.exception

        at_set.text_input[0].set_value("Room 101 XP")
        at_set.number_input[0].set_value(120)
        at_set.toggle[0].set_value(True)  # allow_negative_balance
        at_set.toggle[1].set_value(True)  # bonus_on_achievement
        save_btn = next(b for b in at_set.button if "Save Settings" in b.label)
        save_btn.click().run(timeout=15)
        assert not at_set.exception
    finally:
        engine2.dispose()

    # Simulate restart with fresh engine3 and verify settings persisted + deduction now succeeds
    engine3 = create_db_engine(db_url)
    try:
        init_db(engine=engine3)
        factory3 = get_session_factory(engine=engine3)
        with get_session(session_factory=factory3) as session:
            loaded = get_settings(session)
            assert loaded.app_name == "Room 101 XP"
            assert loaded.duplicate_window_seconds == 120
            assert loaded.allow_negative_balance is True
            assert loaded.bonus_on_achievement is True

            res = deduct(
                session,
                student_id=stu_id,
                points=15,
                reason="Allowed after toggle",
                admin_id=admin_id,
            )
            assert res.status == "committed"
            assert res.transaction is not None and res.transaction.balance_after == -15
    finally:
        engine3.dispose()


def test_activities_view_renders_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, engine, _, _ = _setup_db(tmp_path, "act_view.db")
    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        def _run_activities():
            import streamlit as st
            from views.activities import render

            st.session_state["admin_id"] = 1
            render()

        at = AppTest.from_function(_run_activities).run(timeout=15)
        assert not at.exception
        assert [t.value for t in at.title] == ["🏷️ Activities & Categories"]
        assert len(at.dataframe) == 1
    finally:
        engine.dispose()
