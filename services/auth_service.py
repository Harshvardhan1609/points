"""Authentication, password hashing, lockout, and acting-admin validation service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.orm import Session

from config import (
    ACCOUNT_LOCKOUT_MINUTES,
    DEFAULT_ADMIN_DISPLAY_NAME,
    DEFAULT_ADMIN_TEMP_PASSWORD,
    DEFAULT_ADMIN_USERNAME,
    MAX_FAILED_LOGIN_ATTEMPTS,
    MIN_PASSWORD_LENGTH,
)
from db.models import Admin
from utils.logging_config import get_logger
from utils.timezone import utc_now

logger = get_logger("services.auth")

_hasher = PasswordHasher()


class AuthError(ValueError):
    """Base error for authentication and authorization failures."""


class MissingActingAdminError(AuthError):
    """Raised when a mutating service operation lacks a valid active acting admin_id."""


class AccountLockedError(AuthError):
    """Raised when an account is temporarily locked due to failed login attempts."""


class PasswordPolicyError(AuthError):
    """Raised when a new password violates length, confirmation, or reuse rules."""


@dataclass(frozen=True, slots=True)
class AuthResult:
    """Outcome of an authentication attempt."""

    success: bool
    admin_id: int | None = None
    username: str | None = None
    display_name: str | None = None
    role: str | None = None
    must_change_password: bool = False
    is_locked: bool = False
    locked_until: datetime | None = None
    error: str | None = None


def _normalize_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2."""
    if not isinstance(password, str) or not password:
        raise PasswordPolicyError("Password cannot be empty.")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    if not password_hash or not password:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def validate_password_strength(password: str) -> None:
    """Validate minimum password length and non-blank content."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"New password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if not password.strip():
        raise PasswordPolicyError("New password cannot be whitespace only.")


def get_active_admin(session: Session, admin_id: int | None) -> Admin | None:
    """Return an active Admin matching admin_id, or None."""
    if admin_id is None or isinstance(admin_id, bool) or not isinstance(admin_id, int):
        return None
    if admin_id <= 0:
        return None
    admin = session.get(Admin, admin_id)
    if admin is None or not admin.is_active:
        return None
    return admin


def require_acting_admin(session: Session, acting_admin_id: int | None) -> Admin:
    """Validate and return the acting active Admin, raising if missing or invalid."""
    admin = get_active_admin(session, acting_admin_id)
    if admin is None:
        raise MissingActingAdminError(
            "A valid active acting admin_id is required to modify data."
        )
    return admin


def ensure_default_admin(session: Session) -> Admin | None:
    """Create the default admin account on first run if no admins exist yet."""
    existing_id = session.scalar(select(Admin.id).limit(1))
    if existing_id is not None:
        return None

    admin = Admin(
        username=DEFAULT_ADMIN_USERNAME,
        password_hash=hash_password(DEFAULT_ADMIN_TEMP_PASSWORD),
        display_name=DEFAULT_ADMIN_DISPLAY_NAME,
        role="admin",
        is_active=True,
        failed_attempts=0,
        locked_until=None,
        must_change_password=True,
    )
    session.add(admin)
    session.flush()
    logger.info(
        "Created default admin account '%s' with must_change_password=True.",
        DEFAULT_ADMIN_USERNAME,
    )
    return admin


def authenticate(
    session: Session,
    username: str,
    password: str,
    *,
    now: datetime | None = None,
) -> AuthResult:
    """Authenticate an admin/teacher account with 5-attempt / 5-minute lockout."""
    current_time = _normalize_utc(now)
    clean_username = (username or "").strip()

    if not clean_username or not password:
        return AuthResult(success=False, error="Username and password are required.")

    admin = session.scalar(select(Admin).where(Admin.username == clean_username))
    if admin is None or not admin.is_active:
        logger.warning("Failed login attempt for unknown or inactive user '%s'.", clean_username)
        return AuthResult(success=False, error="Invalid username or password.")

    if admin.locked_until is not None:
        locked_until = _normalize_utc(admin.locked_until)
        if current_time < locked_until:
            remaining_seconds = max(1, int((locked_until - current_time).total_seconds()))
            remaining_mins = (remaining_seconds + 59) // 60
            logger.warning(
                "Blocked login attempt for locked account '%s' (%ds remaining).",
                clean_username,
                remaining_seconds,
            )
            return AuthResult(
                success=False,
                is_locked=True,
                locked_until=locked_until,
                error=(
                    f"Account is locked due to too many failed attempts. "
                    f"Try again in ~{remaining_mins} minute(s)."
                ),
            )
        # Lockout period has elapsed; reset counter before evaluating this attempt.
        admin.failed_attempts = 0
        admin.locked_until = None

    if verify_password(admin.password_hash, password):
        admin.failed_attempts = 0
        admin.locked_until = None
        if _hasher.check_needs_rehash(admin.password_hash):
            admin.password_hash = hash_password(password)
        session.flush()
        logger.info("Successful login for '%s' (id=%d).", admin.username, admin.id)
        return AuthResult(
            success=True,
            admin_id=admin.id,
            username=admin.username,
            display_name=admin.display_name,
            role=admin.role,
            must_change_password=admin.must_change_password,
        )

    admin.failed_attempts += 1
    if admin.failed_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
        admin.locked_until = current_time + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
        session.flush()
        logger.warning(
            "Account '%s' locked for %d minutes after %d failed attempts.",
            admin.username,
            ACCOUNT_LOCKOUT_MINUTES,
            admin.failed_attempts,
        )
        return AuthResult(
            success=False,
            is_locked=True,
            locked_until=admin.locked_until,
            error=(
                f"Too many failed login attempts. "
                f"Account locked for {ACCOUNT_LOCKOUT_MINUTES} minutes."
            ),
        )

    session.flush()
    remaining = MAX_FAILED_LOGIN_ATTEMPTS - admin.failed_attempts
    logger.warning(
        "Invalid password for '%s' (%d/%d failed attempts).",
        admin.username,
        admin.failed_attempts,
        MAX_FAILED_LOGIN_ATTEMPTS,
    )
    return AuthResult(
        success=False,
        error=f"Invalid username or password. {remaining} attempt(s) remaining before lockout.",
    )


def change_password(
    session: Session,
    *,
    acting_admin_id: int | None,
    current_password: str,
    new_password: str,
    confirm_password: str,
) -> Admin:
    """Change the password for the acting admin and clear must_change_password."""
    admin = require_acting_admin(session, acting_admin_id)

    if not verify_password(admin.password_hash, current_password):
        raise AuthError("Current password is incorrect.")

    if new_password != confirm_password:
        raise PasswordPolicyError("New password and confirmation do not match.")

    validate_password_strength(new_password)

    if new_password == current_password:
        raise PasswordPolicyError("New password must differ from the current password.")

    admin.password_hash = hash_password(new_password)
    admin.must_change_password = False
    admin.failed_attempts = 0
    admin.locked_until = None
    session.flush()
    logger.info("Password changed for admin '%s' (id=%d).", admin.username, admin.id)
    return admin
