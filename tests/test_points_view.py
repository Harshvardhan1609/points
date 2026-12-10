"""UI and integration tests for views/points.py (3-click award, bulk, duplicate dialog, reversal)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from streamlit.testing.v1 import AppTest

import db.database as db_module
from db import Admin, create_db_engine, get_session, get_session_factory, init_db
from services.dashboard_service import get_dashboard_summary
from services.points_service import get_balance, list_transactions
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "points_view_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
        s1 = create_student(session, acting_admin_id=admin_id, full_name="Aarav Online", learning_mode="Online")
        s2 = create_student(session, acting_admin_id=admin_id, full_name="Diya Offline", learning_mode="Offline")
        s3 = create_student(session, acting_admin_id=admin_id, full_name="Kabir Online", learning_mode="Online")
        s_inactive = create_student(
            session,
            acting_admin_id=admin_id,
            full_name="Inactive Student",
            learning_mode="Offline",
            status="Inactive",
        )
        ids = (s1.id, s2.id, s3.id, s_inactive.id)
    return engine, factory, admin_id, ids


def _run_points_view():
    import streamlit as st
    from components import inject_global_styles
    from views.points import render

    inject_global_styles()
    st.session_state["admin_id"] = 1
    render()


def test_points_view_3_click_award_bulk_reversal_and_dashboard_sync(
    tmp_path: Path,
    monkeypatch,
) -> None:
    engine, factory, admin_id, (s1_id, s2_id, s3_id, s_inactive_id) = _setup_db(tmp_path)
    monkeypatch.setattr(db_module, "_default_engine", engine)
    monkeypatch.setattr(db_module, "_default_session_factory", None)

    try:
        at = AppTest.from_function(_run_points_view).run(timeout=15)
        assert not at.exception
        initial_idem_key = at.session_state["points_idempotency_key"]

        # Only the 3 Active students are selectable in multiselect, with current points shown
        ms = at.multiselect[0]
        assert len(ms.options) == 3
        assert any("Aarav Online (STU-0001 · Online · 0 XP)" == opt for opt in ms.options)
        assert not any("Inactive Student" in opt for opt in ms.options)

        # --- 3-CLICK SINGLE AWARD ---
        # Click 1: pick student s1
        s1_opt = next(opt for opt in ms.options if "STU-0001" in opt)
        ms.select(s1_opt).run(timeout=15)
        # Click 2: click Quick-Reason button "Leadership (+20)"
        leadership_btn = next(b for b in at.button if "Leadership (+20)" in b.label)
        leadership_btn.click().run(timeout=15)
        assert at.session_state["points_amount"] == 20
        assert at.session_state["points_reason"] == "Leadership"
        # Click 3: click primary submit button "⚡ Award +20 XP"
        submit_btn = next(b for b in at.button if b.label == "⚡ Award +20 XP")
        submit_btn.click().run(timeout=15)
        assert not at.exception

        # Balance updated and idempotency key rotated
        assert at.session_state["points_idempotency_key"] != initial_idem_key
        with get_session(session_factory=factory) as session:
            assert get_balance(session, s1_id) == 20
            dash = get_dashboard_summary(session)
            assert dash.total_points_balance == 20
            assert dash.points_awarded_today == 20
            assert dash.transactions_this_week == 1

        # --- BULK AWARD ALL ACTIVE ---
        select_all_btn = next(b for b in at.button if b.label.startswith("✅ Select All"))
        select_all_btn.click().run(timeout=15)
        assert set(at.session_state["points_selected_ids"]) == {s1_id, s2_id, s3_id}

        part_btn = next(b for b in at.button if "Participation (+10)" in b.label)
        part_btn.click().run(timeout=15)
        assert any("Award +10 to 3 students" in w.value for w in at.warning)

        bulk_checkbox = next(
            c for c in at.checkbox if "Confirm bulk action: Award +10 to 3 students" in c.label
        )
        bulk_checkbox.check().run(timeout=15)
        bulk_submit = next(b for b in at.button if "Award +10 to 3 students" in b.label)
        bulk_submit.click().run(timeout=15)
        assert not at.exception

        with get_session(session_factory=factory) as session:
            assert get_balance(session, s1_id) == 30
            assert get_balance(session, s2_id) == 10
            assert get_balance(session, s3_id) == 10
            assert get_balance(session, s_inactive_id) == 0
            assert get_dashboard_summary(session).total_points_balance == 50

        # --- DUPLICATE GUARD DIALOG ---
        s2_opt = next(opt for opt in at.multiselect[0].options if "STU-0002" in opt)
        at.multiselect[0].set_value([s2_opt]).run(timeout=15)
        part_btn = next(b for b in at.button if "Participation (+10)" in b.label)
        part_btn.click().run(timeout=15)
        submit_dup = next(b for b in at.button if b.label == "⚡ Award +10 XP")
        submit_dup.click().run(timeout=15)
        assert at.session_state["points_dup_pending"] is not None

        confirm_dup_btn = next(b for b in at.button if b.label == "✅ Confirm & Submit")
        confirm_dup_btn.click().run(timeout=15)
        assert not at.exception
        with get_session(session_factory=factory) as session:
            assert get_balance(session, s2_id) == 20

        # --- REVERSE FROM RECENT 10 TRANSACTIONS PANEL ---
        rev_buttons = [b for b in at.button if b.label == "↩️ Reverse"]
        assert len(rev_buttons) >= 1
        rev_buttons[0].click().run(timeout=15)  # opens reversal dialog for latest tx (s2 +10)

        rev_reason_input = next(
            ti for ti in at.text_input if "Reversal Reason" in ti.label
        )
        rev_reason_input.set_value("Accidental duplicate").run(timeout=15)
        confirm_rev_btn = next(b for b in at.button if b.label == "↩️ Confirm Reverse")
        confirm_rev_btn.click().run(timeout=15)
        assert not at.exception

        with get_session(session_factory=factory) as session:
            assert get_balance(session, s2_id) == 10
            dash = get_dashboard_summary(session)
            assert dash.total_points_balance == 50
            assert len(list_transactions(session)) == 6
    finally:
        engine.dispose()
