"""Tests for services/points_service.py immutable ledger and reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from db import (
    ActivityCategory,
    Admin,
    ApplicationSetting,
    PointTransaction,
    Student,
    create_db_engine,
    get_session,
    get_session_factory,
    init_db,
)
from services.auth_service import MissingActingAdminError
from services.points_service import (
    InactiveStudentError,
    NegativeBalanceError,
    PointsValidationError,
    ReversalError,
    StudentNotFoundError,
    award,
    bulk_award,
    bulk_deduct,
    deduct,
    get_balance,
    list_transactions,
    reconcile,
    reverse,
)
from services.student_service import create_student


def _setup_db(tmp_path: Path, name: str = "points_test.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine=engine)
    factory = get_session_factory(engine=engine)
    with get_session(session_factory=factory) as session:
        admin = session.scalar(select(Admin).where(Admin.username == "admin"))
        assert admin is not None
        admin_id = admin.id
        participation = session.scalar(
            select(ActivityCategory).where(ActivityCategory.name == "Participation")
        )
        discipline = session.scalar(
            select(ActivityCategory).where(ActivityCategory.name == "Discipline")
        )
        assert participation is not None and discipline is not None
        cat_pos_id = participation.id
        cat_neg_id = discipline.id
    return engine, factory, admin_id, cat_pos_id, cat_neg_id


def _set_setting(session, key: str, value: str) -> None:
    row = session.get(ApplicationSetting, key)
    assert row is not None
    row.value = value
    session.flush()


def test_test2_award_online_and_test3_deduct_offline(tmp_path: Path) -> None:
    """TEST 2 (+20 online) and TEST 3 (-5 offline) + snapshot & balance checks."""
    engine, factory, admin_id, cat_pos_id, cat_neg_id = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            online_stu = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Aarav Online",
                learning_mode="Online",
            )
            offline_stu = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Diya Offline",
                learning_mode="Offline",
            )
            online_id, offline_id = online_stu.id, offline_stu.id

        # TEST 2: +20 to Online student
        with get_session(session_factory=factory) as session:
            res_on = award(
                session,
                student_id=online_id,
                points=20,
                reason="Active class participation",
                comments="Answered bonus question",
                category_id=cat_pos_id,
                admin_id=admin_id,
                idempotency_key="test2-online-20",
            )
            assert res_on.status == "committed"
            assert res_on.transaction is not None
            assert res_on.transaction.balance_before == 0
            assert res_on.transaction.balance_after == 20
            assert res_on.transaction.delta == 20
            assert res_on.transaction.student_name_snapshot == "Aarav Online"
            assert get_balance(session, online_id) == 20

        # Give offline student 20 first, then TEST 3: -5 to Offline student
        with get_session(session_factory=factory) as session:
            award(
                session,
                student_id=offline_id,
                points=20,
                reason="Initial credit",
                category_id=cat_pos_id,
                admin_id=admin_id,
            )
            res_off = deduct(
                session,
                student_id=offline_id,
                points=5,
                reason="Late submission",
                category_id=cat_neg_id,
                admin_id=admin_id,
                idempotency_key="test3-offline-5",
            )
            assert res_off.status == "committed"
            assert res_off.transaction is not None
            assert res_off.transaction.txn_type == "Debit"
            assert res_off.transaction.points == 5
            assert res_off.transaction.delta == -5
            assert res_off.transaction.balance_before == 20
            assert res_off.transaction.balance_after == 15
            assert get_balance(session, offline_id) == 15

            assert reconcile(session) == []
    finally:
        engine.dispose()


def test_test4_bulk_award_all_active_and_bulk_rollback(tmp_path: Path) -> None:
    """TEST 4 (+10 to all active) and atomic bulk rollback when one student is invalid."""
    engine, factory, admin_id, cat_pos_id, _ = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            s1 = create_student(session, acting_admin_id=admin_id, full_name="Active One", learning_mode="Online")
            s2 = create_student(session, acting_admin_id=admin_id, full_name="Active Two", learning_mode="Offline")
            s3 = create_student(
                session,
                acting_admin_id=admin_id,
                full_name="Inactive Three",
                learning_mode="Offline",
                status="Inactive",
            )
            active_ids = [s1.id, s2.id]
            inactive_id = s3.id

        # TEST 4: +10 to all active students under shared batch_id
        with get_session(session_factory=factory) as session:
            bulk_res = bulk_award(
                session,
                student_ids=active_ids,
                points=10,
                reason="Team challenge bonus",
                category_id=cat_pos_id,
                admin_id=admin_id,
                idempotency_key="bulk-test4",
            )
            assert bulk_res.status == "committed"
            assert bulk_res.batch_id is not None
            assert len(bulk_res.transactions) == 2
            assert {t.batch_id for t in bulk_res.transactions} == {bulk_res.batch_id}
            assert get_balance(session, active_ids[0]) == 10
            assert get_balance(session, active_ids[1]) == 10

        # Bulk rollback when one student in the batch is inactive
        with get_session(session_factory=factory) as session:
            with pytest.raises(InactiveStudentError):
                bulk_award(
                    session,
                    student_ids=[active_ids[0], inactive_id],
                    points=25,
                    reason="Should fail atomically",
                    admin_id=admin_id,
                )

            # Neither student balance nor transaction count changed
            assert get_balance(session, active_ids[0]) == 10
            assert get_balance(session, active_ids[1]) == 10
            assert get_balance(session, inactive_id) == 0
            assert len(list_transactions(session)) == 2

        # Bulk deduct rollback when one student has insufficient balance
        with get_session(session_factory=factory) as session:
            award(
                session,
                student_id=active_ids[0],
                points=30,
                reason="Extra credit",
                admin_id=admin_id,
            )  # s1=40, s2=10
            with pytest.raises(NegativeBalanceError):
                bulk_deduct(
                    session,
                    student_ids=active_ids,
                    points=15,  # s1 would be 25 (ok), s2 would be -5 (fail!)
                    reason="Penalty rollback test",
                    admin_id=admin_id,
                )
            assert get_balance(session, active_ids[0]) == 40
            assert get_balance(session, active_ids[1]) == 10
            assert reconcile(session) == []
    finally:
        engine.dispose()


def test_test7_reversal_rules_and_negative_override(tmp_path: Path) -> None:
    """TEST 7: reversal keeps original + reversal rows, blocks double reversal & reversal-of-reversal."""
    engine, factory, admin_id, cat_pos_id, _ = _setup_db(tmp_path)
    try:
        with get_session(session_factory=factory) as session:
            stu = create_student(session, acting_admin_id=admin_id, full_name="Reversal Student")
            stu_id = stu.id

            tx_res = award(
                session,
                student_id=stu_id,
                points=30,
                reason="Project bonus",
                category_id=cat_pos_id,
                admin_id=admin_id,
            )
            assert tx_res.transaction is not None
            orig_id = tx_res.transaction.id

            # Spend 20 so balance is 10; reversing +30 now would leave -20
            deduct(
                session,
                student_id=stu_id,
                points=20,
                reason="Reward redemption",
                admin_id=admin_id,
            )
            assert get_balance(session, stu_id) == 10

            # Negative-balance setting is False -> even explicit override is blocked
            with pytest.raises(NegativeBalanceError):
                reverse(
                    session,
                    transaction_id=orig_id,
                    admin_id=admin_id,
                    reason="Entered wrong student",
                    allow_negative_override=True,
                )
            assert get_balance(session, stu_id) == 10

            # Enable allow_negative_balance=True in settings
            _set_setting(session, "allow_negative_balance", "true")

            # Explicit False override still prompts admin confirmation
            with pytest.raises(NegativeBalanceError):
                reverse(
                    session,
                    transaction_id=orig_id,
                    admin_id=admin_id,
                    reason="Entered wrong student",
                    allow_negative_override=False,
                )

            # With setting enabled and override allowed, reversal succeeds
            rev_res = reverse(
                session,
                transaction_id=orig_id,
                admin_id=admin_id,
                reason="Entered wrong student",
                allow_negative_override=True,
            )
            assert rev_res.status == "committed"
            assert rev_res.transaction is not None
            rev_id = rev_res.transaction.id
            assert rev_res.transaction.reversal_of_id == orig_id
            assert rev_res.transaction.txn_type == "Debit"
            assert rev_res.transaction.delta == -30
            assert rev_res.transaction.balance_before == 10
            assert rev_res.transaction.balance_after == -20
            assert get_balance(session, stu_id) == -20

            # Both original and reversal rows are kept
            all_txns = list_transactions(session, student_id=stu_id)
            assert len(all_txns) == 3

            # Double reversal is blocked
            with pytest.raises(ReversalError):
                reverse(
                    session,
                    transaction_id=orig_id,
                    admin_id=admin_id,
                    reason="Second reversal attempt",
                )

            # Reversal of a reversal is blocked
            with pytest.raises(ReversalError):
                reverse(
                    session,
                    transaction_id=rev_id,
                    admin_id=admin_id,
                    reason="Reverse the reversal",
                )

            assert reconcile(session) == []
    finally:
        engine.dispose()


def test_negative_balance_idempotency_duplicate_guard_and_validations(tmp_path: Path) -> None:
    engine, factory, admin_id, cat_pos_id, _ = _setup_db(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    try:
        with get_session(session_factory=factory) as session:
            stu = create_student(session, acting_admin_id=admin_id, full_name="Guard Student")
            stu_id = stu.id

            # Validation guards
            with pytest.raises(MissingActingAdminError):
                award(session, student_id=stu_id, points=10, reason="Test", admin_id=None)
            with pytest.raises(PointsValidationError):
                award(session, student_id=stu_id, points=0, reason="Zero", admin_id=admin_id)
            with pytest.raises(PointsValidationError):
                award(session, student_id=stu_id, points=-5, reason="Neg", admin_id=admin_id)
            with pytest.raises(StudentNotFoundError):
                award(session, student_id=9999, points=10, reason="Unknown", admin_id=admin_id)

            # Negative balance blocked by default
            with pytest.raises(NegativeBalanceError):
                deduct(session, student_id=stu_id, points=5, reason="Blocked debit", admin_id=admin_id)

            # Double-submit with same idempotency_key is ignored
            first = award(
                session,
                student_id=stu_id,
                points=15,
                reason="Quiz score",
                category_id=cat_pos_id,
                admin_id=admin_id,
                idempotency_key="idem-quiz-1",
                now=t0,
            )
            second = award(
                session,
                student_id=stu_id,
                points=15,
                reason="Quiz score",
                category_id=cat_pos_id,
                admin_id=admin_id,
                idempotency_key="idem-quiz-1",
                now=t0 + timedelta(seconds=1),
            )
            assert first.status == "committed"
            assert second.status == "duplicate_ignored"
            assert second.idempotent_replay is True
            assert second.transaction is not None and first.transaction is not None
            assert second.transaction.id == first.transaction.id
            assert get_balance(session, stu_id) == 15

            # Duplicate guard with new idempotency_key inside 60s window
            dup_warn = award(
                session,
                student_id=stu_id,
                points=15,
                reason="Quiz score",
                category_id=cat_pos_id,
                admin_id=admin_id,
                idempotency_key="idem-quiz-2",
                now=t0 + timedelta(seconds=20),
            )
            assert dup_warn.status == "possible_duplicate"
            assert dup_warn.possible_duplicate is True
            assert get_balance(session, stu_id) == 15

            # Confirmed duplicate succeeds
            confirmed = award(
                session,
                student_id=stu_id,
                points=15,
                reason="Quiz score",
                category_id=cat_pos_id,
                admin_id=admin_id,
                idempotency_key="idem-quiz-2",
                confirm_duplicate=True,
                now=t0 + timedelta(seconds=20),
            )
            assert confirmed.status == "committed"
            assert get_balance(session, stu_id) == 30

            # Outside duplicate window commits without confirmation
            after_window = award(
                session,
                student_id=stu_id,
                points=15,
                reason="Quiz score",
                category_id=cat_pos_id,
                admin_id=admin_id,
                now=t0 + timedelta(seconds=90),
            )
            assert after_window.status == "committed"
            assert get_balance(session, stu_id) == 45

            # Enable allow_negative_balance -> deduction below 0 works
            _set_setting(session, "allow_negative_balance", "true")
            neg_deduct = deduct(
                session,
                student_id=stu_id,
                points=60,
                reason="Allowed negative deduction",
                admin_id=admin_id,
                now=t0 + timedelta(seconds=100),
            )
            assert neg_deduct.status == "committed"
            assert get_balance(session, stu_id) == -15
            assert reconcile(session) == []
    finally:
        engine.dispose()


def test_history_filters_and_reconcile_detects_mismatch(tmp_path: Path) -> None:
    engine, factory, admin_id, cat_pos_id, cat_neg_id = _setup_db(tmp_path)
    t0 = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)
    try:
        with get_session(session_factory=factory) as session:
            s1 = create_student(session, acting_admin_id=admin_id, full_name="Filter Alpha")
            s2 = create_student(session, acting_admin_id=admin_id, full_name="Filter Beta")

            award(
                session,
                student_id=s1.id,
                points=25,
                reason="Morning star",
                category_id=cat_pos_id,
                admin_id=admin_id,
                now=t0,
            )
            deduct(
                session,
                student_id=s1.id,
                points=5,
                reason="Afternoon deduction",
                category_id=cat_neg_id,
                admin_id=admin_id,
                now=t0 + timedelta(hours=4),
            )
            award(
                session,
                student_id=s2.id,
                points=10,
                reason="Beta credit",
                category_id=cat_pos_id,
                admin_id=admin_id,
                now=t0 + timedelta(hours=8),
            )

            assert len(list_transactions(session, student_id=s1.id)) == 2
            assert len(list_transactions(session, txn_type="Debit")) == 1
            assert len(list_transactions(session, category_id=cat_pos_id)) == 2
            assert len(list_transactions(session, start_utc=t0 + timedelta(hours=2), end_utc=t0 + timedelta(hours=6))) == 1
            assert len(list_transactions(session, search="Morning")) == 1

            # Simulate out-of-band corruption of cached points and confirm reconcile() catches it
            s1.current_points = 999
            session.flush()
            mismatches = reconcile(session)
            assert len(mismatches) == 1
            assert mismatches[0].student_id == s1.id
            assert mismatches[0].cached_balance == 999
            assert mismatches[0].ledger_sum == 20
            assert mismatches[0].difference == 979
    finally:
        engine.dispose()
