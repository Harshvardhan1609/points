"""Immutable double-entry point transaction ledger service for ClassXP."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterator, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, aliased, joinedload

from config import DEFAULT_SETTINGS
from db.models import ActivityCategory, Admin, ApplicationSetting, PointTransaction, Student
from services.achievement_service import evaluate_and_unlock_achievements
from services.auth_service import require_acting_admin
from utils.logging_config import get_logger
from utils.timezone import to_local, utc_now

logger = get_logger("services.points")


class PointsServiceError(ValueError):
    """Base error for point ledger operations."""


class PointsValidationError(PointsServiceError):
    """Raised when transaction inputs fail validation."""


class StudentNotFoundError(PointsServiceError):
    """Raised when a target student does not exist."""


class InactiveStudentError(PointsServiceError):
    """Raised when trying to credit/debit a non-Active student."""


class NegativeBalanceError(PointsServiceError):
    """Raised when a debit/reversal would drop balance below zero while disallowed."""


class ReversalError(PointsServiceError):
    """Raised when a transaction cannot be reversed."""


class CategoryNotFoundError(PointsServiceError):
    """Raised when a specified activity category does not exist."""


@dataclass(frozen=True, slots=True)
class PointResult:
    """Outcome of a single award, deduct, or reversal operation."""

    status: str  # "committed" | "duplicate_ignored" | "possible_duplicate"
    transaction: PointTransaction | None = None
    message: str = ""
    idempotent_replay: bool = False
    possible_duplicate: bool = False
    unlocked_achievements: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BulkPointResult:
    """Outcome of an atomic bulk award or bulk deduct operation."""

    status: str  # "committed" | "duplicate_ignored" | "possible_duplicate"
    batch_id: str | None = None
    transactions: list[PointTransaction] = field(default_factory=list)
    message: str = ""
    idempotent_replay: bool = False
    possible_duplicate: bool = False
    duplicate_student_ids: list[int] = field(default_factory=list)
    unlocked_achievements: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ReconciliationMismatch:
    """Represents a student whose cached points diverge from SUM(delta)."""

    student_id: int
    student_code: str
    full_name: str
    cached_balance: int
    ledger_sum: int
    difference: int


def _normalize_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_setting_bool(session: Session, key: str) -> bool:
    default_val = bool(DEFAULT_SETTINGS.get(key, False))
    row = session.get(ApplicationSetting, key)
    if row is None:
        return default_val
    raw = row.value.strip().lower()
    if raw in ("true", "1", "yes", "on"):
        return True
    if raw in ("false", "0", "no", "off"):
        return False
    try:
        return bool(json.loads(row.value))
    except (ValueError, TypeError):
        return default_val


def _get_setting_int(session: Session, key: str) -> int:
    default_val = int(DEFAULT_SETTINGS.get(key, 0))  # type: ignore[arg-type]
    row = session.get(ApplicationSetting, key)
    if row is None:
        return default_val
    try:
        return int(json.loads(row.value))
    except (ValueError, TypeError):
        try:
            return int(row.value.strip())
        except ValueError:
            return default_val


def _validate_positive_points(points: int) -> int:
    if isinstance(points, bool) or not isinstance(points, int) or points <= 0:
        raise PointsValidationError("Points must be a positive integer greater than 0.")
    return points


def _validate_reason(reason: str | None) -> str:
    if not isinstance(reason, str):
        raise PointsValidationError("Reason is required.")
    cleaned = " ".join(reason.strip().split())
    if not cleaned:
        raise PointsValidationError("Reason is required.")
    if len(cleaned) > 255:
        raise PointsValidationError("Reason must be 255 characters or fewer.")
    return cleaned


def _clean_comments(comments: str | None) -> str | None:
    if comments is None:
        return None
    cleaned = str(comments).strip()
    return cleaned or None


def _validate_category(session: Session, category_id: int | None) -> int | None:
    if category_id is None:
        return None
    if isinstance(category_id, bool) or not isinstance(category_id, int) or category_id <= 0:
        raise CategoryNotFoundError(f"Invalid category_id: {category_id}.")
    category = session.get(ActivityCategory, category_id)
    if category is None:
        raise CategoryNotFoundError(f"Activity category id={category_id} not found.")
    return category.id


@contextmanager
def _write_transaction(session: Session) -> Iterator[None]:
    """Acquire an IMMEDIATE SQLite write lock when on SQLite, or a SAVEPOINT when nested."""
    dialect_name = session.get_bind().dialect.name
    if dialect_name != "sqlite":
        if session.in_transaction():
            with session.begin_nested():
                yield
        else:
            yield
        return

    conn = session.connection()
    started_savepoint = False
    try:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    except OperationalError as exc:
        if "within a transaction" in str(exc).lower():
            started_savepoint = True
        else:
            raise

    if started_savepoint:
        with session.begin_nested():
            yield
    else:
        yield


def _find_recent_duplicate(
    session: Session,
    *,
    student_id: int,
    txn_type: str,
    points: int,
    reason: str,
    now: datetime,
) -> PointTransaction | None:
    window_seconds = _get_setting_int(session, "duplicate_window_seconds")
    if window_seconds <= 0:
        return None
    cutoff = now - timedelta(seconds=window_seconds)
    return session.scalar(
        select(PointTransaction)
        .where(
            PointTransaction.student_id == student_id,
            PointTransaction.txn_type == txn_type,
            PointTransaction.points == points,
            PointTransaction.reason == reason,
            PointTransaction.reversal_of_id.is_(None),
            PointTransaction.created_at >= cutoff,
        )
        .order_by(PointTransaction.created_at.desc(), PointTransaction.id.desc())
        .limit(1)
    )


def _load_student_for_write(session: Session, student_id: int) -> Student | None:
    stmt = select(Student).where(Student.id == student_id)
    if session.get_bind().dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    return session.scalar(stmt)


def _apply_single_entry(
    session: Session,
    *,
    student_id: int,
    txn_type: str,
    points: int,
    reason: str,
    comments: str | None,
    category_id: int | None,
    admin_id: int,
    idempotency_key: str,
    batch_id: str | None,
    allow_negative_balance: bool,
    now: datetime,
) -> tuple[PointTransaction, list[str]]:
    student = _load_student_for_write(session, student_id)
    if student is None:
        raise StudentNotFoundError(f"Student id={student_id} not found.")
    if student.status != "Active":
        raise InactiveStudentError(
            f"Student {student.student_code} ({student.full_name}) is '{student.status}'. "
            "Only Active students can receive or lose points."
        )

    balance_before = int(student.current_points)
    delta = points if txn_type == "Credit" else -points
    balance_after = balance_before + delta

    if balance_after < 0 and not allow_negative_balance:
        raise NegativeBalanceError(
            f"Cannot deduct {points} XP from {student.full_name}: "
            f"balance would drop from {balance_before} to {balance_after}."
        )

    tx = PointTransaction(
        student_id=student.id,
        student_name_snapshot=student.full_name,
        txn_type=txn_type,
        points=points,
        delta=delta,
        balance_before=balance_before,
        balance_after=balance_after,
        category_id=category_id,
        reason=reason,
        comments=comments,
        admin_id=admin_id,
        reversal_of_id=None,
        idempotency_key=idempotency_key,
        batch_id=batch_id,
        created_at=now,
        updated_at=now,
    )
    session.add(tx)
    student.current_points = balance_after
    session.flush()
    unlocked = evaluate_and_unlock_achievements(
        session,
        student=student,
        admin_id=admin_id,
        now=now,
    )
    return tx, [a.name for a in unlocked]


def _execute_single(
    session: Session,
    *,
    txn_type: str,
    student_id: int,
    points: int,
    reason: str,
    comments: str | None,
    category_id: int | None,
    admin_id: int | None,
    idempotency_key: str | None,
    confirm_duplicate: bool,
    now: datetime | None,
) -> PointResult:
    admin = require_acting_admin(session, admin_id)
    valid_points = _validate_positive_points(points)
    valid_reason = _validate_reason(reason)
    clean_comments = _clean_comments(comments)
    valid_category_id = _validate_category(session, category_id)
    current_time = _normalize_utc(now)

    key = (idempotency_key or "").strip() or uuid.uuid4().hex

    with _write_transaction(session):
        existing = session.scalar(
            select(PointTransaction).where(PointTransaction.idempotency_key == key)
        )
        if existing is not None:
            logger.info("Idempotent replay ignored for key=%s (tx_id=%d).", key, existing.id)
            return PointResult(
                status="duplicate_ignored",
                transaction=existing,
                message="Duplicate submission ignored (idempotency key already processed).",
                idempotent_replay=True,
            )

        if not confirm_duplicate:
            dup = _find_recent_duplicate(
                session,
                student_id=student_id,
                txn_type=txn_type,
                points=valid_points,
                reason=valid_reason,
                now=current_time,
            )
            if dup is not None:
                return PointResult(
                    status="possible_duplicate",
                    transaction=dup,
                    message=(
                        f"Possible duplicate: identical {txn_type.lower()} of {valid_points} XP "
                        f"for '{valid_reason}' was recorded recently."
                    ),
                    possible_duplicate=True,
                )

        allow_negative = _get_setting_bool(session, "allow_negative_balance")
        tx, unlocked_names = _apply_single_entry(
            session,
            student_id=student_id,
            txn_type=txn_type,
            points=valid_points,
            reason=valid_reason,
            comments=clean_comments,
            category_id=valid_category_id,
            admin_id=admin.id,
            idempotency_key=key,
            batch_id=None,
            allow_negative_balance=allow_negative,
            now=current_time,
        )

    logger.info(
        "%s %d XP for student_id=%d (before=%d, after=%d, tx_id=%d) by admin_id=%d.",
        txn_type,
        valid_points,
        student_id,
        tx.balance_before,
        tx.balance_after,
        tx.id,
        admin.id,
    )
    return PointResult(
        status="committed",
        transaction=tx,
        message=f"{txn_type} of {valid_points} XP recorded for {tx.student_name_snapshot}.",
        unlocked_achievements=tuple(unlocked_names),
    )


def award(
    session: Session,
    *,
    student_id: int,
    points: int,
    reason: str,
    comments: str | None = None,
    category_id: int | None = None,
    admin_id: int | None,
    idempotency_key: str | None = None,
    confirm_duplicate: bool = False,
    now: datetime | None = None,
) -> PointResult:
    """Award positive XP points to an active student."""
    return _execute_single(
        session,
        txn_type="Credit",
        student_id=student_id,
        points=points,
        reason=reason,
        comments=comments,
        category_id=category_id,
        admin_id=admin_id,
        idempotency_key=idempotency_key,
        confirm_duplicate=confirm_duplicate,
        now=now,
    )


def deduct(
    session: Session,
    *,
    student_id: int,
    points: int,
    reason: str,
    comments: str | None = None,
    category_id: int | None = None,
    admin_id: int | None,
    idempotency_key: str | None = None,
    confirm_duplicate: bool = False,
    now: datetime | None = None,
) -> PointResult:
    """Deduct XP points from an active student, respecting negative-balance settings."""
    return _execute_single(
        session,
        txn_type="Debit",
        student_id=student_id,
        points=points,
        reason=reason,
        comments=comments,
        category_id=category_id,
        admin_id=admin_id,
        idempotency_key=idempotency_key,
        confirm_duplicate=confirm_duplicate,
        now=now,
    )


def _execute_bulk(
    session: Session,
    *,
    txn_type: str,
    student_ids: Sequence[int],
    points: int,
    reason: str,
    comments: str | None,
    category_id: int | None,
    admin_id: int | None,
    idempotency_key: str | None,
    confirm_duplicate: bool,
    now: datetime | None,
) -> BulkPointResult:
    admin = require_acting_admin(session, admin_id)
    if not student_ids:
        raise PointsValidationError("At least one student must be selected for bulk action.")
    if len(set(student_ids)) != len(student_ids):
        raise PointsValidationError("Duplicate student IDs are not allowed in a single bulk batch.")

    valid_points = _validate_positive_points(points)
    valid_reason = _validate_reason(reason)
    clean_comments = _clean_comments(comments)
    valid_category_id = _validate_category(session, category_id)
    current_time = _normalize_utc(now)

    batch_key_base = (idempotency_key or "").strip() or uuid.uuid4().hex
    per_student_keys = {sid: f"{batch_key_base}:{sid}" for sid in student_ids}

    with _write_transaction(session):
        existing_txns = list(
            session.scalars(
                select(PointTransaction)
                .where(PointTransaction.idempotency_key.in_(list(per_student_keys.values())))
                .order_by(PointTransaction.id.asc())
            ).all()
        )
        if existing_txns:
            return BulkPointResult(
                status="duplicate_ignored",
                batch_id=existing_txns[0].batch_id,
                transactions=existing_txns,
                message="Bulk submission ignored (idempotency key already processed).",
                idempotent_replay=True,
            )

        if not confirm_duplicate:
            dup_ids = [
                sid
                for sid in student_ids
                if _find_recent_duplicate(
                    session,
                    student_id=sid,
                    txn_type=txn_type,
                    points=valid_points,
                    reason=valid_reason,
                    now=current_time,
                )
                is not None
            ]
            if dup_ids:
                return BulkPointResult(
                    status="possible_duplicate",
                    message=(
                        f"Possible duplicate detected for {len(dup_ids)} student(s) within "
                        "the duplicate window."
                    ),
                    possible_duplicate=True,
                    duplicate_student_ids=dup_ids,
                )

        allow_negative = _get_setting_bool(session, "allow_negative_balance")
        batch_id = uuid.uuid4().hex
        created: list[PointTransaction] = []
        bulk_unlocked: list[tuple[int, str]] = []

        # Wrap loop in a savepoint so any failure rolls back the entire batch atomically
        with session.begin_nested():
            for sid in student_ids:
                tx, unlocked_names = _apply_single_entry(
                    session,
                    student_id=sid,
                    txn_type=txn_type,
                    points=valid_points,
                    reason=valid_reason,
                    comments=clean_comments,
                    category_id=valid_category_id,
                    admin_id=admin.id,
                    idempotency_key=per_student_keys[sid],
                    batch_id=batch_id,
                    allow_negative_balance=allow_negative,
                    now=current_time,
                )
                created.append(tx)
                for badge_name in unlocked_names:
                    bulk_unlocked.append((sid, badge_name))

    logger.info(
        "Bulk %s of %d XP for %d students (batch_id=%s) by admin_id=%d.",
        txn_type,
        valid_points,
        len(created),
        batch_id,
        admin.id,
    )
    return BulkPointResult(
        status="committed",
        batch_id=batch_id,
        transactions=created,
        message=f"Bulk {txn_type.lower()} of {valid_points} XP applied to {len(created)} student(s).",
        unlocked_achievements=tuple(bulk_unlocked),
    )


def bulk_award(
    session: Session,
    *,
    student_ids: Sequence[int],
    points: int,
    reason: str,
    comments: str | None = None,
    category_id: int | None = None,
    admin_id: int | None,
    idempotency_key: str | None = None,
    confirm_duplicate: bool = False,
    now: datetime | None = None,
) -> BulkPointResult:
    """Atomically award XP points to multiple active students under one shared batch_id."""
    return _execute_bulk(
        session,
        txn_type="Credit",
        student_ids=student_ids,
        points=points,
        reason=reason,
        comments=comments,
        category_id=category_id,
        admin_id=admin_id,
        idempotency_key=idempotency_key,
        confirm_duplicate=confirm_duplicate,
        now=now,
    )


def bulk_deduct(
    session: Session,
    *,
    student_ids: Sequence[int],
    points: int,
    reason: str,
    comments: str | None = None,
    category_id: int | None = None,
    admin_id: int | None,
    idempotency_key: str | None = None,
    confirm_duplicate: bool = False,
    now: datetime | None = None,
) -> BulkPointResult:
    """Atomically deduct XP points from multiple active students under one shared batch_id."""
    return _execute_bulk(
        session,
        txn_type="Debit",
        student_ids=student_ids,
        points=points,
        reason=reason,
        comments=comments,
        category_id=category_id,
        admin_id=admin_id,
        idempotency_key=idempotency_key,
        confirm_duplicate=confirm_duplicate,
        now=now,
    )


def reverse(
    session: Session,
    *,
    transaction_id: int,
    admin_id: int | None,
    reason: str,
    allow_negative_override: bool | None = None,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> PointResult:
    """Create a compensating transaction reversing an original transaction once."""
    admin = require_acting_admin(session, admin_id)
    valid_reason = _validate_reason(reason)
    current_time = _normalize_utc(now)
    key = (idempotency_key or "").strip() or uuid.uuid4().hex

    with _write_transaction(session):
        existing_idempotent = session.scalar(
            select(PointTransaction).where(PointTransaction.idempotency_key == key)
        )
        if existing_idempotent is not None:
            return PointResult(
                status="duplicate_ignored",
                transaction=existing_idempotent,
                message="Duplicate reversal ignored (idempotency key already processed).",
                idempotent_replay=True,
            )

        original = session.get(PointTransaction, transaction_id)
        if original is None:
            raise ReversalError(f"Transaction id={transaction_id} not found.")

        if original.reversal_of_id is not None:
            raise ReversalError("Cannot reverse a reversal transaction.")

        already_reversed = session.scalar(
            select(PointTransaction.id).where(PointTransaction.reversal_of_id == original.id)
        )
        if already_reversed is not None:
            raise ReversalError(f"Transaction id={original.id} has already been reversed.")

        student = _load_student_for_write(session, original.student_id)
        if student is None:
            raise StudentNotFoundError(f"Student id={original.student_id} not found.")

        compensating_type = "Debit" if original.txn_type == "Credit" else "Credit"
        compensating_delta = -original.delta
        balance_before = int(student.current_points)
        balance_after = balance_before + compensating_delta

        if balance_after < 0:
            setting_allows = _get_setting_bool(session, "allow_negative_balance")
            if not setting_allows:
                raise NegativeBalanceError(
                    f"Reversal would make {student.full_name}'s balance negative ({balance_after}), "
                    "and negative balances are disabled."
                )
            if allow_negative_override is False:
                raise NegativeBalanceError(
                    f"Reversal would make {student.full_name}'s balance negative ({balance_after}). "
                    "Explicit admin override is required."
                )

        reversal_tx = PointTransaction(
            student_id=student.id,
            student_name_snapshot=student.full_name,
            txn_type=compensating_type,
            points=original.points,
            delta=compensating_delta,
            balance_before=balance_before,
            balance_after=balance_after,
            category_id=original.category_id,
            reason=valid_reason,
            comments=f"Reversal of transaction #{original.id}",
            admin_id=admin.id,
            reversal_of_id=original.id,
            idempotency_key=key,
            batch_id=None,
            created_at=current_time,
            updated_at=current_time,
        )
        session.add(reversal_tx)
        student.current_points = balance_after
        session.flush()
        # Keep previously unlocked badges intact; evaluate only in case a reversed debit crossed upward
        unlocked = evaluate_and_unlock_achievements(
            session,
            student=student,
            admin_id=admin.id,
            now=current_time,
        )

    logger.info(
        "Reversed tx_id=%d via tx_id=%d (delta=%+d, student_id=%d) by admin_id=%d.",
        original.id,
        reversal_tx.id,
        reversal_tx.delta,
        student.id,
        admin.id,
    )
    return PointResult(
        status="committed",
        transaction=reversal_tx,
        message=f"Transaction #{original.id} reversed.",
        unlocked_achievements=tuple(a.name for a in unlocked),
    )


def get_balance(session: Session, student_id: int) -> int:
    """Return the cached current_points balance for a student."""
    student = session.get(Student, student_id)
    if student is None:
        raise StudentNotFoundError(f"Student id={student_id} not found.")
    return int(student.current_points)


def reconcile(session: Session) -> list[ReconciliationMismatch]:
    """Compare every student's cached current_points against SUM(point_transactions.delta)."""
    ledger_subq = (
        select(
            PointTransaction.student_id.label("student_id"),
            func.coalesce(func.sum(PointTransaction.delta), 0).label("ledger_sum"),
        )
        .group_by(PointTransaction.student_id)
        .subquery()
    )

    stmt = select(
        Student.id,
        Student.student_code,
        Student.full_name,
        Student.current_points,
        func.coalesce(ledger_subq.c.ledger_sum, 0).label("ledger_sum"),
    ).outerjoin(ledger_subq, Student.id == ledger_subq.c.student_id)

    mismatches: list[ReconciliationMismatch] = []
    for student_id, student_code, full_name, cached_balance, ledger_sum in session.execute(stmt).all():
        cached = int(cached_balance)
        computed = int(ledger_sum)
        if cached != computed:
            mismatches.append(
                ReconciliationMismatch(
                    student_id=int(student_id),
                    student_code=str(student_code),
                    full_name=str(full_name),
                    cached_balance=cached,
                    ledger_sum=computed,
                    difference=cached - computed,
                )
            )
    return mismatches


def _apply_transaction_filters(
    stmt,
    *,
    student_id: int | None = None,
    learning_mode: str | None = None,
    txn_type: str | None = None,
    category_id: int | None = None,
    admin_id: int | None = None,
    batch_id: str | None = None,
    reversal_filter: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    search: str | None = None,
):
    if student_id is not None:
        stmt = stmt.where(PointTransaction.student_id == student_id)
    if learning_mode and learning_mode.strip().lower() != "all":
        norm_mode = "Online" if learning_mode.strip().lower() == "online" else "Offline"
        stmt = stmt.join(Student, PointTransaction.student_id == Student.id).where(
            Student.learning_mode == norm_mode
        )
    if txn_type and txn_type.strip().lower() != "all":
        stmt = stmt.where(PointTransaction.txn_type == txn_type)
    if category_id is not None:
        if category_id == -1:
            stmt = stmt.where(PointTransaction.category_id.is_(None))
        else:
            stmt = stmt.where(PointTransaction.category_id == category_id)
    if admin_id is not None:
        stmt = stmt.where(PointTransaction.admin_id == admin_id)
    if batch_id:
        stmt = stmt.where(PointTransaction.batch_id == batch_id)
    if reversal_filter:
        rf = reversal_filter.strip().lower()
        if rf == "reversals_only":
            stmt = stmt.where(PointTransaction.reversal_of_id.is_not(None))
        elif rf == "non_reversals":
            stmt = stmt.where(PointTransaction.reversal_of_id.is_(None))
        elif rf == "reversed_only":
            rev_alias = aliased(PointTransaction)
            stmt = stmt.where(
                select(rev_alias.id)
                .where(rev_alias.reversal_of_id == PointTransaction.id)
                .exists()
            )
    if start_utc is not None:
        stmt = stmt.where(PointTransaction.created_at >= _normalize_utc(start_utc))
    if end_utc is not None:
        stmt = stmt.where(PointTransaction.created_at < _normalize_utc(end_utc))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                PointTransaction.student_name_snapshot.ilike(pattern),
                PointTransaction.reason.ilike(pattern),
                PointTransaction.comments.ilike(pattern),
            )
        )
    return stmt


def list_transactions(
    session: Session,
    *,
    student_id: int | None = None,
    learning_mode: str | None = None,
    txn_type: str | None = None,
    category_id: int | None = None,
    admin_id: int | None = None,
    batch_id: str | None = None,
    reversal_filter: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    search: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[PointTransaction]:
    """Query immutable point transactions with full multi-criteria filters and pagination."""
    stmt = select(PointTransaction).options(
        joinedload(PointTransaction.student),
        joinedload(PointTransaction.category),
        joinedload(PointTransaction.admin),
    )
    stmt = _apply_transaction_filters(
        stmt,
        student_id=student_id,
        learning_mode=learning_mode,
        txn_type=txn_type,
        category_id=category_id,
        admin_id=admin_id,
        batch_id=batch_id,
        reversal_filter=reversal_filter,
        start_utc=start_utc,
        end_utc=end_utc,
        search=search,
    )
    stmt = stmt.order_by(PointTransaction.created_at.desc(), PointTransaction.id.desc())
    if offset > 0:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)

    return list(session.scalars(stmt).all())


def count_transactions(
    session: Session,
    *,
    student_id: int | None = None,
    learning_mode: str | None = None,
    txn_type: str | None = None,
    category_id: int | None = None,
    admin_id: int | None = None,
    batch_id: str | None = None,
    reversal_filter: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    search: str | None = None,
) -> int:
    """Count transactions matching the same filters as list_transactions."""
    stmt = select(func.count(PointTransaction.id))
    stmt = _apply_transaction_filters(
        stmt,
        student_id=student_id,
        learning_mode=learning_mode,
        txn_type=txn_type,
        category_id=category_id,
        admin_id=admin_id,
        batch_id=batch_id,
        reversal_filter=reversal_filter,
        start_utc=start_utc,
        end_utc=end_utc,
        search=search,
    )
    return int(session.scalar(stmt) or 0)


def get_reversal_links(
    session: Session,
    transaction_ids: Sequence[int],
) -> dict[int, int]:
    """Return mapping of original_tx_id -> compensating reversal_tx_id."""
    if not transaction_ids:
        return {}
    rows = session.execute(
        select(PointTransaction.reversal_of_id, PointTransaction.id).where(
            PointTransaction.reversal_of_id.in_(list(transaction_ids))
        )
    ).all()
    return {int(orig_id): int(rev_id) for orig_id, rev_id in rows if orig_id is not None}


def list_transaction_admins(session: Session) -> list[Admin]:
    """Return admins ordered by display_name for transaction history filter."""
    return list(
        session.scalars(select(Admin).order_by(Admin.display_name.asc(), Admin.username.asc())).all()
    )


def export_transactions_csv(
    transactions: Sequence[PointTransaction],
    *,
    reversal_links: dict[int, int] | None = None,
    tz_name: str = "Asia/Kolkata",
) -> bytes:
    """Export filtered point transactions to UTF-8 CSV bytes."""
    import pandas as pd

    links = reversal_links or {}
    records = []
    for tx in transactions:
        if tx.reversal_of_id is not None:
            reversal_status = f"Reverses #{tx.reversal_of_id}"
        elif tx.id in links:
            reversal_status = f"Reversed by #{links[tx.id]}"
        else:
            reversal_status = ""

        records.append(
            {
                "id": tx.id,
                "timestamp_local": to_local(tx.created_at, tz_name=tz_name).strftime("%Y-%m-%d %H:%M:%S"),
                "student_code": tx.student.student_code if tx.student else "",
                "student_name": tx.student_name_snapshot,
                "learning_mode": tx.student.learning_mode if tx.student else "",
                "txn_type": tx.txn_type,
                "points": tx.points,
                "delta": tx.delta,
                "balance_before": tx.balance_before,
                "balance_after": tx.balance_after,
                "category": tx.category.name if tx.category else "General",
                "reason": tx.reason,
                "comments": tx.comments or "",
                "admin": tx.admin.display_name if tx.admin else "",
                "reversal_link": reversal_status,
                "batch_id": tx.batch_id or "",
            }
        )

    df = pd.DataFrame(
        records,
        columns=[
            "id",
            "timestamp_local",
            "student_code",
            "student_name",
            "learning_mode",
            "txn_type",
            "points",
            "delta",
            "balance_before",
            "balance_after",
            "category",
            "reason",
            "comments",
            "admin",
            "reversal_link",
            "batch_id",
        ],
    )
    return df.to_csv(index=False).encode("utf-8")


def list_active_categories(
    session: Session,
    *,
    classification: str | None = None,
) -> list[ActivityCategory]:
    """Return active activity categories ordered by classification and name."""
    stmt = select(ActivityCategory).where(ActivityCategory.is_active.is_(True))
    if classification in ("Positive", "Negative"):
        stmt = stmt.where(ActivityCategory.classification == classification)
    stmt = stmt.order_by(ActivityCategory.classification.desc(), ActivityCategory.name.asc())
    return list(session.scalars(stmt).all())


def get_reversed_transaction_ids(
    session: Session,
    transaction_ids: Sequence[int],
) -> set[int]:
    """Return subset of transaction_ids that already have a compensating reversal."""
    if not transaction_ids:
        return set()
    rows = session.scalars(
        select(PointTransaction.reversal_of_id).where(
            PointTransaction.reversal_of_id.in_(list(transaction_ids))
        )
    ).all()
    return {int(rid) for rid in rows if rid is not None}


def is_negative_balance_allowed(session: Session) -> bool:
    """Return whether application_settings currently permits negative balances."""
    return _get_setting_bool(session, "allow_negative_balance")
