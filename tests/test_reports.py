"""Tests for services/report_service.py, utils/exporters.py, and views/reports.py."""

from __future__ import annotations

from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import ActivityCategory, Admin, create_db_engine, get_session, get_session_factory, init_db
from services.points_service import award, deduct, reverse
from services.report_service import REPORT_TYPES, ReportValidationError, generate_report
from services.student_service import create_student
from utils.exporters import export_report_csv, export_report_pdf, export_report_xlsx


def _setup_db(tmp_path: Path, name: str = "reports_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        part = session.scalar(select(ActivityCategory).where(ActivityCategory.name == "Participation"))
        disc = session.scalar(select(ActivityCategory).where(ActivityCategory.name == "Discipline"))
        assert part is not None and disc is not None
        ids = (admin.id, part.id, disc.id)
    return engine, factory, ids


def test_test10_monthly_report_totals_and_ist_day_boundaries(tmp_path: Path) -> None:
    """TEST 10: Monthly report totals equal underlying transactions and respect IST calendar days."""
    engine, factory, (admin_id, part_id, disc_id) = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            on_stu = create_student(session, acting_admin_id=admin_id, full_name="Online Reporter", learning_mode="Online")
            off_stu = create_student(session, acting_admin_id=admin_id, full_name="Offline Reporter", learning_mode="Offline")

            # Nov 30, 2026 17:00 UTC = Nov 30, 2026 22:30 IST (belongs to Nov!)
            award(
                session,
                student_id=on_stu.id,
                points=40,
                reason="Nov award",
                category_id=part_id,
                admin_id=admin_id,
                now=datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc),
            )
            # Nov 30, 2026 19:00 UTC = Dec 1, 2026 00:30 IST (belongs to Dec in Asia/Kolkata!)
            r_dec1 = award(
                session,
                student_id=on_stu.id,
                points=30,
                reason="Dec 1 IST midnight",
                category_id=part_id,
                admin_id=admin_id,
                now=datetime(2026, 11, 30, 19, 0, tzinfo=timezone.utc),
            )
            # Give off_stu +25 on Dec 4, deduct -10 on Dec 5, then award +25 wrong entry and reverse it on Dec 6
            award(
                session,
                student_id=off_stu.id,
                points=25,
                reason="Dec 4 award",
                category_id=part_id,
                admin_id=admin_id,
                now=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc),
            )
            # Dec 5, 2026 10:00 UTC
            deduct(
                session,
                student_id=off_stu.id,
                points=10,
                reason="Dec 5 penalty",
                category_id=disc_id,
                admin_id=admin_id,
                now=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc),
            )
            r_rev_target = award(
                session,
                student_id=off_stu.id,
                points=25,
                reason="Wrong entry",
                category_id=part_id,
                admin_id=admin_id,
                now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
            )
            assert r_rev_target.transaction is not None and r_dec1.transaction is not None
            reverse(
                session,
                transaction_id=r_rev_target.transaction.id,
                admin_id=admin_id,
                reason="Reversal in Dec",
                now=datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc),
            )

            # Full monthly report (Nov + Dec)
            monthly = generate_report(session, "monthly")
            assert len(monthly.rows) == 2
            nov_row, dec_row = monthly.rows[0], monthly.rows[1]
            assert nov_row["Month"] == "2026-11"
            assert nov_row["Credits (+)"] == 40
            assert nov_row["Debits (-)"] == 0
            assert nov_row["Net Points"] == 40

            # Dec: +30 + 25 + 25 = 80 credits; 10 + 25 = 35 debits; net = 45; 1 reversal included
            assert dec_row["Month"] == "2026-12"
            assert dec_row["Transactions"] == 5
            assert dec_row["Credits (+)"] == 80
            assert dec_row["Debits (-)"] == 35
            assert dec_row["Reversals"] == 1
            assert dec_row["Net Points"] == 45

            # Date-filtered monthly report for Dec 1..Dec 31 only
            dec_only = generate_report(
                session,
                "monthly",
                start_date=date(2026, 12, 1),
                end_date=date(2026, 12, 31),
            )
            assert dec_only.total_credits == 80
            assert dec_only.total_debits == 35
            assert dec_only.net_points == dec_only.total_credits - dec_only.total_debits == 45
            assert dec_only.reversal_count == 1
    finally:
        engine.dispose()


def test_all_8_reports_and_csv_xlsx_pdf_exports(tmp_path: Path) -> None:
    engine, factory, (admin_id, part_id, _) = _setup_db(tmp_path, "all_exports.db")
    try:
        with get_session(session_factory=factory) as session:
            # Empty exports work cleanly without crashing
            empty_rep = generate_report(session, "daily")
            assert empty_rep.transaction_count == 0
            assert export_report_csv(empty_rep).startswith(b"Date,")
            wb_empty = openpyxl.load_workbook(BytesIO(export_report_xlsx(empty_rep)))
            assert wb_empty.active is not None
            assert export_report_pdf(empty_rep).startswith(b"%PDF-")

            with pytest.raises(ReportValidationError):
                generate_report(session, "unknown_report")

            # Add data and test every report type + all 3 exporters
            s1 = create_student(session, acting_admin_id=admin_id, full_name="Export Online", learning_mode="Online")
            s2 = create_student(session, acting_admin_id=admin_id, full_name="Export Offline", learning_mode="Offline")
            r1 = award(session, student_id=s1.id, points=20, reason="Participation", category_id=part_id, admin_id=admin_id)
            award(session, student_id=s2.id, points=15, reason="Participation", category_id=part_id, admin_id=admin_id)
            assert r1.transaction is not None
            reverse(session, transaction_id=r1.transaction.id, admin_id=admin_id, reason="Mistake")

            for rep_key in REPORT_TYPES:
                rep = generate_report(session, rep_key)
                assert rep.net_points == rep.total_credits - rep.total_debits == 15
                assert rep.reversal_count == 1

                # CSV opens cleanly
                csv_bytes = export_report_csv(rep)
                df = pd.read_csv(BytesIO(csv_bytes))
                assert list(df.columns) == rep.columns
                assert len(df) == len(rep.rows)

                # Excel opens cleanly with formatted header + totals row + auto width
                xlsx_bytes = export_report_xlsx(rep)
                wb = openpyxl.load_workbook(BytesIO(xlsx_bytes))
                ws = wb.active
                assert ws is not None
                assert ws.cell(row=4, column=1).value == rep.columns[0]
                last_row_vals = [ws.cell(row=ws.max_row, column=c).value for c in range(1, len(rep.columns) + 1)]
                assert "TOTAL" in [str(v) for v in last_row_vals if v is not None]
                assert ws.column_dimensions["A"].width >= 12

                # PDF opens cleanly with valid %PDF- header
                pdf_bytes = export_report_pdf(rep)
                assert pdf_bytes.startswith(b"%PDF-")
                assert len(pdf_bytes) > 1000

            # Mode filter check on complete_history
            online_hist = generate_report(session, "complete_history", learning_mode="Online")
            assert online_hist.transaction_count == 2  # +20 and its -20 reversal
            assert any("Reversal of #" in r["Status / Reversal"] for r in online_hist.rows)
    finally:
        engine.dispose()


def test_reports_view_renders_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, (admin_id, _, _) = _setup_db(tmp_path, "reports_ui.db")
    with get_session(session_factory=factory) as session:
        stu = create_student(session, acting_admin_id=admin_id, full_name="Report UI Student")
        award(session, student_id=stu.id, points=10, reason="UI test", admin_id=admin_id)

    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        def _run_reports():
            import streamlit as st
            from views.reports import render

            st.session_state["admin_id"] = 1
            render()

        at = AppTest.from_function(_run_reports).run(timeout=15)
        assert not at.exception
        assert [t.value for t in at.title] == ["📈 Reports & Backups"]
        assert len(at.dataframe) == 1
    finally:
        engine.dispose()
