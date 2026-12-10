"""Tests for student_service CRUD, avatars, archiving, and CSV/XLSX import-export."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest
from PIL import Image
from sqlalchemy import select

from db import Admin, PointTransaction, Student, create_db_engine, get_session, get_session_factory, init_db
from services.auth_service import MissingActingAdminError
from services.student_service import (
    AvatarValidationError,
    StudentArchiveError,
    StudentValidationError,
    archive_student,
    commit_student_import,
    create_student,
    delete_student,
    export_students_csv,
    export_students_xlsx,
    get_student_avatar_bytes,
    get_student_counts_by_mode,
    list_students,
    preview_student_import,
    restore_student,
    update_student,
)


def _setup_db(tmp_path: Path, name: str = "students_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
    return engine, factory, admin_id


def _make_png_bytes(color: tuple[int, int, int] = (50, 120, 220)) -> bytes:
    img = Image.new("RGB", (32, 32), color=color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_test1_add_5_offline_and_5_online_listed_together(tmp_path: Path) -> None:
    """TEST 1: Add 5 offline + 5 online students; all 10 live in one unified list."""
    engine, factory, admin_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            for i in range(1, 6):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name=f"Offline Student {i}",
                    learning_mode="Offline",
                    email=f"offline{i}@example.com",
                    phone=f"+91 980000000{i}",
                )
            for i in range(1, 6):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name=f"Online Student {i}",
                    learning_mode="Online",
                    email=f"online{i}@example.com",
                    phone=f"+91 990000000{i}",
                )

        with get_session(session_factory=factory) as session:
            all_students = list_students(session)
            assert len(all_students) == 10
            assert all_students[0].student_code == "STU-0001"
            assert all_students[-1].student_code == "STU-0010"

            counts = get_student_counts_by_mode(session)
            assert counts == {"total": 10, "Online": 5, "Offline": 5}

            online_only = list_students(session, learning_mode="Online")
            offline_only = list_students(session, learning_mode="Offline")
            assert len(online_only) == 5
            assert len(offline_only) == 5

            code_match = list_students(session, search="STU-0007")
            assert len(code_match) == 1
            assert code_match[0].full_name == "Online Student 2"

            name_match = list_students(session, search="Offline Student 3")
            assert len(name_match) == 1
            assert name_match[0].student_code == "STU-0003"
    finally:
        engine.dispose()


def test_validators_acting_admin_and_avatars(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    avatars_dir = tmp_path / "avatars"
    try:
        with get_session(session_factory=factory) as session:
            with pytest.raises(MissingActingAdminError):
                create_student(session, acting_admin_id=None, full_name="No Admin")

            with pytest.raises(StudentValidationError):
                create_student(session, acting_admin_id=admin_id, full_name="   ")

            with pytest.raises(StudentValidationError):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name="Bad Email",
                    email="not-an-email",
                )

            with pytest.raises(StudentValidationError):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name="Bad Phone",
                    phone="123",
                )

            with pytest.raises(StudentValidationError):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name="Bad Mode",
                    learning_mode="Hybrid",
                )

            # Oversized photo > 2MB
            with pytest.raises(AvatarValidationError):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name="Huge Avatar",
                    photo_bytes=b"x" * (2 * 1024 * 1024 + 1),
                    photo_filename="big.png",
                    avatars_dir=avatars_dir,
                )

            # Invalid image bytes
            with pytest.raises(AvatarValidationError):
                create_student(
                    session,
                    acting_admin_id=admin_id,
                    full_name="Corrupt Avatar",
                    photo_bytes=b"not-an-image",
                    photo_filename="bad.png",
                    avatars_dir=avatars_dir,
                )

            # Student without photo gets initials PNG fallback
            no_photo = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Neha Kapoor",
                learning_mode="Online",
            )
            fallback_bytes = get_student_avatar_bytes(no_photo)
            assert fallback_bytes.startswith(b"\x89PNG")

            # Student with valid PNG saves under avatars/<student_code>.png
            png_bytes = _make_png_bytes()
            with_photo = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Karan Verma",
                learning_mode="Offline",
                photo_bytes=png_bytes,
                photo_filename="karan.PNG",
                avatars_dir=avatars_dir,
            )
            expected_path = avatars_dir / f"{with_photo.student_code}.png"
            assert expected_path.exists()
            assert get_student_avatar_bytes(with_photo) == png_bytes
    finally:
        engine.dispose()


def test_archive_restore_and_no_hard_delete_with_transactions(tmp_path: Path) -> None:
    engine, factory, admin_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            s1 = create_student(session, acting_admin_id=admin_id, full_name="Student With Txn")
            s2 = create_student(session, acting_admin_id=admin_id, full_name="Student No Txn")
            session.add(
                PointTransaction(
                    student_id=s1.id,
                    student_name_snapshot=s1.full_name,
                    txn_type="Credit",
                    points=10,
                    delta=10,
                    balance_before=0,
                    balance_after=10,
                    reason="Test award",
                    admin_id=admin_id,
                    idempotency_key="stu-delete-guard-1",
                )
            )
            s1_id, s2_id = s1.id, s2.id

        with get_session(session_factory=factory) as session:
            with pytest.raises(StudentArchiveError):
                delete_student(session, acting_admin_id=admin_id, student_id=s1_id)

            archived = archive_student(session, acting_admin_id=admin_id, student_id=s1_id)
            assert archived.status == "Archived"
            assert len(list_students(session, status="Active")) == 1
            assert len(list_students(session, status="Archived")) == 1

            restored = restore_student(session, acting_admin_id=admin_id, student_id=s1_id)
            assert restored.status == "Active"

            # Unused student without transactions can be deleted
            delete_student(session, acting_admin_id=admin_id, student_id=s2_id)
            assert len(list_students(session, status="All")) == 1
    finally:
        engine.dispose()


def test_test9_import_preview_duplicates_reimport_and_export(tmp_path: Path) -> None:
    """TEST 9: Import sample_students.csv (5 online + 5 offline + 2 dups), mixed updates, and re-import."""
    engine, factory, admin_id = _setup_db(tmp_path)
    sample_csv = Path("d:/points/sample_students.csv").read_bytes()

    try:
        # 1. Preview and commit sample_students.csv (12 rows: 10 new, 2 duplicates inside file)
        with get_session(session_factory=factory) as session:
            preview1 = preview_student_import(session, sample_csv, "sample_students.csv")
            assert preview1.total_count == 12
            assert preview1.new_count == 10
            assert preview1.duplicate_count == 2
            assert preview1.invalid_count == 0

            res1 = commit_student_import(
                session,
                acting_admin_id=admin_id,
                preview=preview1,
                duplicate_strategy="skip",
            )
            assert res1.created_count == 10
            assert res1.skipped_count == 2
            assert len(list_students(session, status="All")) == 10

        # 2. Re-importing the exact same file creates ZERO new students
        with get_session(session_factory=factory) as session:
            preview2 = preview_student_import(session, sample_csv, "sample_students.csv")
            assert preview2.new_count == 0
            assert preview2.duplicate_count == 12
            assert preview2.invalid_count == 0

            res2 = commit_student_import(
                session,
                acting_admin_id=admin_id,
                preview=preview2,
                duplicate_strategy="skip",
            )
            assert res2.created_count == 0
            assert res2.skipped_count == 12
            assert len(list_students(session, status="All")) == 10

        # 3. Mixed XLSX import: 1 existing by email (update), 1 existing by name+phone (update), 1 new, 1 invalid
        xlsx_df = pd.DataFrame(
            [
                {
                    "full_name": "Aarav Sharma Updated",
                    "learning_mode": "Offline",
                    "email": "AARAV.SHARMA@EXAMPLE.COM",
                    "phone": "+91 9876500001",
                    "status": "Active",
                    "notes": "Updated via XLSX",
                },
                {
                    "full_name": "meera iyer",
                    "learning_mode": "Online",
                    "email": "",
                    "phone": "+91 9876500004",
                    "status": "Inactive",
                    "notes": "Matched by name+phone",
                },
                {
                    "full_name": "Zoya Khan",
                    "learning_mode": "Online",
                    "email": "zoya.khan@example.com",
                    "phone": "+91 9876500099",
                    "status": "Active",
                    "notes": "Brand new student",
                },
                {
                    "full_name": "",
                    "learning_mode": "Online",
                    "email": "bad-row@example.com",
                    "phone": "",
                    "status": "Active",
                    "notes": "Missing name -> invalid",
                },
            ]
        )
        xlsx_buf = BytesIO()
        with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
            xlsx_df.to_excel(writer, index=False)
        xlsx_bytes = xlsx_buf.getvalue()

        with get_session(session_factory=factory) as session:
            preview3 = preview_student_import(session, xlsx_bytes, "mixed.xlsx")
            assert preview3.new_count == 1
            assert preview3.duplicate_count == 2
            assert preview3.invalid_count == 1

            res3 = commit_student_import(
                session,
                acting_admin_id=admin_id,
                preview=preview3,
                duplicate_strategy="update",
            )
            assert res3.created_count == 1
            assert res3.updated_count == 2
            assert res3.invalid_count == 1

            all_students = list_students(session, status="All")
            assert len(all_students) == 11

            # Verify updates applied cleanly
            by_email = {s.email: s for s in all_students if s.email}
            assert by_email["aarav.sharma@example.com"].full_name == "Aarav Sharma Updated"
            assert by_email["aarav.sharma@example.com"].learning_mode == "Offline"

            meera = next(s for s in all_students if s.full_name.lower() == "meera iyer")
            assert meera.status == "Inactive"

            # Verify CSV and XLSX exports contain all 11 students
            csv_out = export_students_csv(all_students)
            xlsx_out = export_students_xlsx(all_students)
            exported_csv_df = pd.read_csv(BytesIO(csv_out))
            exported_xlsx_df = pd.read_excel(BytesIO(xlsx_out))
            assert len(exported_csv_df) == 11
            assert len(exported_xlsx_df) == 11
    finally:
        engine.dispose()
