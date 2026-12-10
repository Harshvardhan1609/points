"""Tests for Argon2 authentication, lockout, password changes, and login guard UI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import config
import db.database as db_module
from db import Admin, create_db_engine, get_session, get_session_factory, init_db
from services.auth_service import (
    AuthError,
    MissingActingAdminError,
    PasswordPolicyError,
    authenticate,
    change_password,
    require_acting_admin,
)


def _temp_db_url(tmp_path: Path, name: str = "auth_test.db") -> str:
    return f"sqlite:///{(tmp_path / name).as_posix()}"


def test_default_admin_created_and_wrong_password_rejected(tmp_path: Path) -> None:
    engine = create_db_engine(_temp_db_url(tmp_path))
    try:
        init_db(engine=engine)
        factory = get_session_factory(engine=engine)

        with get_session(session_factory=factory) as session:
            admins = session.scalars(select(Admin)).all()
            assert len(admins) == 1
            admin = admins[0]
            assert admin.username == config.DEFAULT_ADMIN_USERNAME
            assert admin.role == "admin"
            assert admin.must_change_password is True
            assert admin.password_hash.startswith("$argon2")

            bad = authenticate(session, config.DEFAULT_ADMIN_USERNAME, "WrongPass123")
            assert bad.success is False
            assert bad.is_locked is False

            unknown = authenticate(session, "nobody", "WrongPass123")
            assert unknown.success is False

            good = authenticate(
                session,
                config.DEFAULT_ADMIN_USERNAME,
                config.DEFAULT_ADMIN_TEMP_PASSWORD,
            )
            assert good.success is True
            assert good.must_change_password is True
            assert good.username == "admin"
    finally:
        engine.dispose()


def test_account_lockout_and_expiry(tmp_path: Path) -> None:
    engine = create_db_engine(_temp_db_url(tmp_path))
    try:
        init_db(engine=engine)
        factory = get_session_factory(engine=engine)
        t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

        with get_session(session_factory=factory) as session:
            for attempt in range(4):
                res = authenticate(
                    session,
                    "admin",
                    "bad-password",
                    now=t0 + timedelta(seconds=attempt),
                )
                assert res.success is False
                assert res.is_locked is False

            # 5th failed attempt triggers 5-minute lockout
            locked_res = authenticate(
                session,
                "admin",
                "bad-password",
                now=t0 + timedelta(seconds=10),
            )
            assert locked_res.success is False
            assert locked_res.is_locked is True
            assert locked_res.locked_until == t0 + timedelta(seconds=10, minutes=5)

            # Even the correct password is rejected during the 5-minute lockout
            during_lockout = authenticate(
                session,
                "admin",
                config.DEFAULT_ADMIN_TEMP_PASSWORD,
                now=t0 + timedelta(minutes=3),
            )
            assert during_lockout.success is False
            assert during_lockout.is_locked is True

            # After 5 minutes have elapsed, valid login succeeds and resets counters
            after_lockout = authenticate(
                session,
                "admin",
                config.DEFAULT_ADMIN_TEMP_PASSWORD,
                now=t0 + timedelta(minutes=5, seconds=11),
            )
            assert after_lockout.success is True
            assert after_lockout.is_locked is False

            admin = session.scalar(select(Admin).where(Admin.username == "admin"))
            assert admin is not None
            assert admin.failed_attempts == 0
            assert admin.locked_until is None
    finally:
        engine.dispose()


def test_change_password_rules_acting_admin_and_persistence(tmp_path: Path) -> None:
    db_url = _temp_db_url(tmp_path, "pw_persist.db")
    engine1 = create_db_engine(db_url)
    try:
        init_db(engine=engine1)
        factory1 = get_session_factory(engine=engine1)

        with get_session(session_factory=factory1) as session:
            # Reject missing or non-existent acting_admin_id
            with pytest.raises(MissingActingAdminError):
                require_acting_admin(session, None)
            with pytest.raises(MissingActingAdminError):
                require_acting_admin(session, 9999)
            with pytest.raises(MissingActingAdminError):
                change_password(
                    session,
                    acting_admin_id=None,
                    current_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                    new_password="NewSecurePassword!1",
                    confirm_password="NewSecurePassword!1",
                )

            admin = session.scalar(select(Admin).where(Admin.username == "admin"))
            assert admin is not None

            with pytest.raises(AuthError):
                change_password(
                    session,
                    acting_admin_id=admin.id,
                    current_password="incorrect",
                    new_password="NewSecurePassword!1",
                    confirm_password="NewSecurePassword!1",
                )

            with pytest.raises(PasswordPolicyError):
                change_password(
                    session,
                    acting_admin_id=admin.id,
                    current_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                    new_password="short",
                    confirm_password="short",
                )

            with pytest.raises(PasswordPolicyError):
                change_password(
                    session,
                    acting_admin_id=admin.id,
                    current_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                    new_password="NewSecurePassword!1",
                    confirm_password="MismatchPassword!1",
                )

            with pytest.raises(PasswordPolicyError):
                change_password(
                    session,
                    acting_admin_id=admin.id,
                    current_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                    new_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                    confirm_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                )

            updated = change_password(
                session,
                acting_admin_id=admin.id,
                current_password=config.DEFAULT_ADMIN_TEMP_PASSWORD,
                new_password="NewSecurePassword!1",
                confirm_password="NewSecurePassword!1",
            )
            assert updated.must_change_password is False
    finally:
        engine1.dispose()

    # Restart simulation with fresh engine
    engine2 = create_db_engine(db_url)
    try:
        init_db(engine=engine2)
        factory2 = get_session_factory(engine=engine2)
        with get_session(session_factory=factory2) as session:
            old_login = authenticate(session, "admin", config.DEFAULT_ADMIN_TEMP_PASSWORD)
            assert old_login.success is False

            new_login = authenticate(session, "admin", "NewSecurePassword!1")
            assert new_login.success is True
            assert new_login.must_change_password is False
    finally:
        engine2.dispose()


def test_app_require_login_and_auth_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_url = _temp_db_url(tmp_path, "ui_auth.db")
    test_engine = create_db_engine(db_url)
    init_db(engine=test_engine)

    # Point default DB module singletons at our isolated temp database
    monkeypatch.setattr(db_module, "_default_engine", test_engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        # 1. Unauthenticated access shows only login form (no Dashboard title)
        at = AppTest.from_file("d:/points/app.py").run(timeout=15)
        assert not at.exception
        assert [t.value for t in at.title] == []
        assert len(at.text_input) == 2

        # 2. Wrong password rejected
        at.text_input[0].set_value("admin")
        at.text_input[1].set_value("wrong-pass")
        at.button[0].click().run(timeout=15)
        assert any("Invalid username or password" in e.value for e in at.error)
        assert "admin_id" not in at.session_state

        # 3. Default admin login triggers forced password change (Dashboard still blocked)
        at.text_input[0].set_value(config.DEFAULT_ADMIN_USERNAME)
        at.text_input[1].set_value(config.DEFAULT_ADMIN_TEMP_PASSWORD)
        at.button[0].click().run(timeout=15)
        assert at.session_state["admin_id"] == 1
        assert at.session_state["must_change_password"] is True
        assert [t.value for t in at.title] == []
        assert any("must change your temporary password" in w.value for w in at.warning)

        # 4. Completing forced password change unlocks Dashboard and sidebar Logout
        at.text_input[0].set_value(config.DEFAULT_ADMIN_TEMP_PASSWORD)
        at.text_input[1].set_value("StrongClassXP!99")
        at.text_input[2].set_value("StrongClassXP!99")
        at.button[0].click().run(timeout=15)
        assert at.session_state["must_change_password"] is False
        assert [t.value for t in at.title] == ["📊 Dashboard"]

        # 5. Sidebar logout clears session and returns to login screen
        logout_btns = [b for b in at.sidebar.button if "Logout" in b.label]
        assert len(logout_btns) == 1
        logout_btns[0].click().run(timeout=15)
        assert "admin_id" not in at.session_state
        assert [t.value for t in at.title] == []
    finally:
        test_engine.dispose()
