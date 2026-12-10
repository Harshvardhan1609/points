"""Tests for full Teacher Dashboard analytics, empty charts, and Transaction History filters."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import ActivityCategory, Admin, create_db_engine, get_session, get_session_factory, init_db
from services.auth_service import hash_password
from services.dashboard_service import get_dashboard_summary
from services.points_service import (
    award,
    count_transactions,
    deduct,
    export_transactions_csv,
    get_reversal_links,
    list_transactions,
    reverse,
)
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "dash_tx_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        teacher = Admin(
            username="teacher_a",
            password_hash=hash_password("TeacherPass!1"),
            display_name="Teacher A",
            role="teacher",
            is_active=True,
        )
        session.add(teacher)
        session.flush()
        part_cat = session.scalar(
            select(ActivityCategory).where(ActivityCategory.name == "Participation")
        )
        disc_cat = session.scalar(
            select(ActivityCategory).where(ActivityCategory.name == "Discipline")
        )
        assert part_cat is not None and disc_cat is not None
        ids = (admin.id, teacher.id, part_cat.id, disc_cat.id)
    return engine, factory, ids


def test_dashboard_totals_equal_ledger_sums_and_empty_charts_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, (admin_id, teacher_id, part_cat_id, disc_cat_id) = _setup_db(tmp_path)
    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        # 1. Empty DB charts & Dashboard UI render without crashing
        def _run_dash():
            import streamlit as st
            from views.dashboard import render

            st.session_state["admin_id"] = 1
            render()

        at_empty = AppTest.from_function(_run_dash).run(timeout=15)
        assert not at_empty.exception
        assert [t.value for t in at_empty.title] == ["📊 Dashboard"]

        # 2. Populate students and transactions across modes and days
        t_day1 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        t_day2 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        with get_session(session_factory=factory) as session:
            on1 = create_student(session, acting_admin_id=admin_id, full_name="On One", learning_mode="Online")
            on2 = create_student(session, acting_admin_id=admin_id, full_name="On Two", learning_mode="Online")
            off1 = create_student(session, acting_admin_id=admin_id, full_name="Off One", learning_mode="Offline")

            award(session, student_id=on1.id, points=40, reason="P1", category_id=part_cat_id, admin_id=admin_id, now=t_day1)
            award(session, student_id=on2.id, points=20, reason="P2", category_id=part_cat_id, admin_id=teacher_id, now=t_day1)
            award(session, student_id=off1.id, points=30, reason="P3", category_id=part_cat_id, admin_id=admin_id, now=t_day2)
            deduct(session, student_id=on1.id, points=10, reason="D1", category_id=disc_cat_id, admin_id=teacher_id, now=t_day2)

            summary = get_dashboard_summary(session)
            assert summary.total_students == 3
            assert summary.online_students == 2
            assert summary.offline_students == 1
            assert summary.total_awarded == 90
            assert summary.total_deducted == 10
            assert summary.total_awarded - summary.total_deducted == summary.total_points_balance == 80
            assert summary.average_points_per_student == round(80 / 3, 2)
            assert len(summary.daily_trend) == 2
            assert summary.most_active_students[0].student_id == on1.id
            assert summary.most_active_students[0].txn_count == 2

            # Verify mode participation averages aren't skewed by group size:
            # Online: 2 students (30 + 20 = 50 -> avg 25.0); Offline: 1 student (30 -> avg 30.0)
            by_mode = {m.mode: m for m in summary.mode_participation}
            assert by_mode["Online"].txn_count == 3
            assert by_mode["Online"].avg_points_per_student == 25.0
            assert by_mode["Offline"].txn_count == 1
            assert by_mode["Offline"].avg_points_per_student == 30.0

        # 3. Populated Dashboard UI renders cleanly
        at_full = AppTest.from_function(_run_dash).run(timeout=15)
        assert not at_full.exception
        assert [t.value for t in at_full.title] == ["📊 Dashboard"]
    finally:
        engine.dispose()


def test_transaction_history_combined_filters_pagination_and_csv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, (admin_id, teacher_id, part_cat_id, disc_cat_id) = _setup_db(tmp_path, "tx_hist.db")
    t1 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)

    try:
        with get_session(session_factory=factory) as session:
            on_stu = create_student(session, acting_admin_id=admin_id, full_name="Online Alpha", learning_mode="Online")
            off_stu = create_student(session, acting_admin_id=admin_id, full_name="Offline Beta", learning_mode="Offline")

            r1 = award(session, student_id=on_stu.id, points=25, reason="Day 1 credit", category_id=part_cat_id, admin_id=admin_id, now=t1)
            award(session, student_id=off_stu.id, points=30, reason="Day 2 credit", category_id=part_cat_id, admin_id=teacher_id, now=t2)
            deduct(session, student_id=off_stu.id, points=5, reason="Day 2 debit", category_id=disc_cat_id, admin_id=teacher_id, now=t2 + timedelta(minutes=5))
            assert r1.transaction is not None
            rev = reverse(session, transaction_id=r1.transaction.id, admin_id=admin_id, reason="Fix Day 1", now=t2 + timedelta(minutes=10))
            assert rev.transaction is not None

            # Combine filters: mode=Offline + admin=teacher_id + type=Debit + category=disc_cat_id
            combined = list_transactions(
                session,
                learning_mode="Offline",
                admin_id=teacher_id,
                txn_type="Debit",
                category_id=disc_cat_id,
            )
            assert len(combined) == 1
            assert combined[0].reason == "Day 2 debit"
            assert count_transactions(
                session,
                learning_mode="Offline",
                admin_id=teacher_id,
                txn_type="Debit",
                category_id=disc_cat_id,
            ) == 1

            # Reversal flag filters
            revs_only = list_transactions(session, reversal_filter="reversals_only")
            assert len(revs_only) == 1 and revs_only[0].id == rev.transaction.id

            reversed_origs = list_transactions(session, reversal_filter="reversed_only")
            assert len(reversed_origs) == 1 and reversed_origs[0].id == r1.transaction.id

            non_revs = list_transactions(session, reversal_filter="non_reversals")
            assert len(non_revs) == 3

            # Pagination
            page1 = list_transactions(session, limit=2, offset=0)
            page2 = list_transactions(session, limit=2, offset=2)
            assert len(page1) == 2 and len(page2) == 2
            assert {t.id for t in page1}.isdisjoint({t.id for t in page2})

            # Reversal links & CSV export
            all_tx = list_transactions(session)
            links = get_reversal_links(session, [t.id for t in all_tx])
            assert links[r1.transaction.id] == rev.transaction.id
            csv_bytes = export_transactions_csv(all_tx, reversal_links=links)
            csv_df = pd.read_csv(BytesIO(csv_bytes), keep_default_na=False)
            assert len(csv_df) == 4
            assert any("Reverses #" in v for v in csv_df["reversal_link"])
            assert any("Reversed by #" in v for v in csv_df["reversal_link"])

        # Render views/transactions.py via AppTest
        monkeypatch.setattr(db_module, "_default_engine", engine)
        monkeypatch.setattr(db_module, "_default_session_factory", None)

        def _run_tx_view():
            import streamlit as st
            from views.transactions import render

            st.session_state["admin_id"] = 1
            render()

        at_tx = AppTest.from_function(_run_tx_view).run(timeout=15)
        assert not at_tx.exception
        assert [t.value for t in at_tx.title] == ["📜 Transaction History"]
        assert len(at_tx.dataframe) == 1
    finally:
        engine.dispose()
