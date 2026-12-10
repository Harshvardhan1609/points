"""Tests for services/backup_service.py and Backup/Restore in views/settings.py."""

from __future__ import annotations

import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import Admin, create_db_engine, get_session, get_session_factory, init_db
from services.auth_service import MissingActingAdminError
from services.backup_service import (
    BackupRestoreError,
    BackupValidationError,
    create_backup,
    list_backups,
    read_backup_bytes,
    restore_backup,
    run_auto_backup_if_due,
)
from services.points_service import award, get_balance, reconcile
from services.settings_service import update_settings
from services.student_service import create_student, list_students


def _make_png(color: tuple[int, int, int] = (20, 140, 220)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (24, 24), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _setup_env(tmp_path: Path):
    db_path = tmp_path / "data" / "classxp.db"
    backups_dir = tmp_path / "backups"
    avatars_dir = tmp_path / "avatars"
    backups_dir.mkdir(parents=True, exist_ok=True)
    avatars_dir.mkdir(parents=True, exist_ok=True)

    db_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_db_engine(db_url)
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return db_path, db_url, backups_dir, avatars_dir, engine, factory, admin_id


def test_test8_backup_change_restore_and_corrupted_rejected(tmp_path: Path) -> None:
    """TEST 8: backup, modify live DB, restore original state, verify pre-restore backup & corruption guard."""
    db_path, db_url, backups_dir, avatars_dir, engine1, factory1, admin_id = _setup_env(tmp_path)

    # 1. Seed initial student + avatar + points (committed), then take manual backup
    with get_session(session_factory=factory1) as session:
        s1 = create_student(
            session,
            acting_admin_id=admin_id,
            full_name="Original Student",
            learning_mode="Online",
            photo_bytes=_make_png(),
            photo_filename="orig.png",
            avatars_dir=avatars_dir,
        )
        award(session, student_id=s1.id, points=35, reason="Before backup", admin_id=admin_id)
        s1_id = s1.id
        s1_code = s1.student_code

    with get_session(session_factory=factory1) as session:
        with pytest.raises(MissingActingAdminError):
            create_backup(
                session,
                acting_admin_id=None,
                db_path=db_path,
                backups_dir=backups_dir,
                avatars_dir=avatars_dir,
            )

        backup_info = create_backup(
            session,
            acting_admin_id=admin_id,
            db_path=db_path,
            backups_dir=backups_dir,
            avatars_dir=avatars_dir,
        )
        assert backup_info.path.exists()
        assert backup_info.kind == "manual"
        with zipfile.ZipFile(backup_info.path, "r") as zf:
            names = set(zf.namelist())
            assert "classxp.db" in names
            assert "manifest.json" in names
            assert f"avatars/{s1_code}.png" in names

    # 2. Change live DB after backup (committed)
    with get_session(session_factory=factory1) as session:
        s2 = create_student(
            session,
            acting_admin_id=admin_id,
            full_name="Post Backup Student",
            learning_mode="Offline",
        )
        award(session, student_id=s1_id, points=50, reason="After backup", admin_id=admin_id)
        award(session, student_id=s2.id, points=15, reason="Post backup award", admin_id=admin_id)
        assert len(list_students(session, status="All")) == 2
        assert get_balance(session, s1_id) == 85

    # 3. Corrupted files are rejected WITHOUT touching the live DB
    with get_session(session_factory=factory1) as session:
        with pytest.raises(BackupValidationError):
            restore_backup(
                session,
                acting_admin_id=admin_id,
                uploaded_bytes=b"corrupted non-sqlite garbage bytes" * 10,
                uploaded_name="broken.db",
                db_path=db_path,
                backups_dir=backups_dir,
                avatars_dir=avatars_dir,
                engine=engine1,
            )

        # Valid SQLite DB missing ClassXP schema tables is also rejected
        foreign_db = tmp_path / "foreign.db"
        fconn = sqlite3.connect(str(foreign_db))
        fconn.execute("CREATE TABLE other (x INT)")
        fconn.commit()
        fconn.close()
        with pytest.raises(BackupValidationError):
            restore_backup(
                session,
                acting_admin_id=admin_id,
                uploaded_bytes=foreign_db.read_bytes(),
                uploaded_name="foreign.db",
                db_path=db_path,
                backups_dir=backups_dir,
                avatars_dir=avatars_dir,
                engine=engine1,
            )

        # Live DB remained completely untouched
        assert len(list_students(session, status="All")) == 2
        assert get_balance(session, s1_id) == 85
        assert len(list_backups(backups_dir)) == 1

    # 4. Restore from the valid manual backup
    with get_session(session_factory=factory1) as session:
        res = restore_backup(
            session,
            acting_admin_id=admin_id,
            backup_filename=backup_info.filename,
            db_path=db_path,
            backups_dir=backups_dir,
            avatars_dir=avatars_dir,
            engine=engine1,
        )
        assert res.restored_from == backup_info.filename
        assert res.pre_restore_backup.path.exists()
        assert res.pre_restore_backup.kind == "pre_restore"
        assert res.avatars_restored == 1

    # 5. Reopen fresh engine and verify original records preserved & pre-restore backup exists
    engine2 = create_db_engine(db_url)
    try:
        factory2 = get_session_factory(engine=engine2)
        with get_session(session_factory=factory2) as session:
            restored_students = list_students(session, status="All")
            assert len(restored_students) == 1
            assert restored_students[0].full_name == "Original Student"
            assert get_balance(session, restored_students[0].id) == 35
            assert reconcile(session) == []
            assert (avatars_dir / f"{restored_students[0].student_code}.png").exists()

        backups = list_backups(backups_dir)
        assert len(backups) == 2
        assert {b.kind for b in backups} == {"manual", "pre_restore"}
        assert len(read_backup_bytes(backup_info.filename, backups_dir=backups_dir)) > 0
    finally:
        engine2.dispose()


def test_restore_rollback_on_failure_and_auto_backup_interval(tmp_path: Path) -> None:
    db_path, db_url, backups_dir, avatars_dir, engine1, factory1, admin_id = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    with get_session(session_factory=factory1) as session:
        s1 = create_student(session, acting_admin_id=admin_id, full_name="Before Rollback")
        bk1 = create_backup(
            session,
            acting_admin_id=admin_id,
            db_path=db_path,
            backups_dir=backups_dir,
            avatars_dir=avatars_dir,
            now=t0,
        )
        create_student(session, acting_admin_id=admin_id, full_name="Live Change")

        # Simulated failure mid-restore rolls back cleanly to pre-restore state
        with pytest.raises(BackupRestoreError):
            restore_backup(
                session,
                acting_admin_id=admin_id,
                backup_filename=bk1.filename,
                db_path=db_path,
                backups_dir=backups_dir,
                avatars_dir=avatars_dir,
                engine=engine1,
                simulate_failure_after_swap=True,
            )

    engine2 = create_db_engine(db_url)
    try:
        factory2 = get_session_factory(engine=engine2)
        with get_session(session_factory=factory2) as session:
            # Because rollback succeeded, both students are still present
            assert len(list_students(session, status="All")) == 2
            assert s1.id == 1

            # Auto-backup interval test
            assert run_auto_backup_if_due(
                session, db_path=db_path, backups_dir=backups_dir, avatars_dir=avatars_dir, now=t0
            ) is None  # disabled (0)

            update_settings(session, acting_admin_id=admin_id, auto_backup_days=7)
            # Last backup is recent (< 7 days from now) -> skipped
            recent_now = datetime.now(timezone.utc) + timedelta(days=2)
            assert run_auto_backup_if_due(
                session, db_path=db_path, backups_dir=backups_dir, avatars_dir=avatars_dir, now=recent_now
            ) is None

            # > 7 days later -> creates auto-backup
            due_now = datetime.now(timezone.utc) + timedelta(days=8)
            auto_bk = run_auto_backup_if_due(
                session, db_path=db_path, backups_dir=backups_dir, avatars_dir=avatars_dir, now=due_now
            )
            assert auto_bk is not None
            assert auto_bk.kind == "auto"
    finally:
        engine2.dispose()


def test_settings_backup_tab_renders_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, _, engine, _, _ = _setup_env(tmp_path)
    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        def _run_settings():
            import streamlit as st
            from views.settings import render

            st.session_state["admin_id"] = 1
            render()

        at = AppTest.from_function(_run_settings).run(timeout=15)
        assert not at.exception
        assert [t.value for t in at.title] == ["⚙️ Settings & Admin"]
        assert any("Create Manual Backup Now" in b.label for b in at.button)
    finally:
        engine.dispose()
