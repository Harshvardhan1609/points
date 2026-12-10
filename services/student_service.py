"""Student management, avatar handling, and CSV/XLSX import-export service."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Sequence

import pandas as pd
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from config import (
    ALLOWED_AVATAR_EXTENSIONS,
    AVATARS_DIR,
    BASE_DIR,
    MAX_AVATAR_BYTES,
    MAX_IMPORT_BYTES,
)
from db.models import PointTransaction, Student
from services.auth_service import require_acting_admin
from utils.logging_config import get_logger
from utils.timezone import to_local, utc_now

logger = get_logger("services.students")

_UNSET: Any = object()
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_ALLOWED_RE = re.compile(r"^[+\d\s\-()]{7,25}$")
_AVATAR_PALETTE = (
    (79, 70, 229),   # Indigo
    (14, 165, 233),  # Sky
    (16, 185, 129),  # Emerald
    (245, 158, 11),  # Amber
    (236, 72, 153),  # Pink
    (139, 92, 246),  # Violet
)


class StudentServiceError(ValueError):
    """Base error for student service operations."""


class StudentValidationError(StudentServiceError):
    """Raised when student input fails validation."""


class StudentNotFoundError(StudentServiceError):
    """Raised when a target student does not exist."""


class StudentArchiveError(StudentServiceError):
    """Raised when an invalid archive/delete operation is attempted."""


class AvatarValidationError(StudentServiceError):
    """Raised when an uploaded student avatar violates size/format rules."""


@dataclass(slots=True)
class ImportPreviewRow:
    """Single row preview for CSV/XLSX student import."""

    row_number: int
    status: str  # "New" | "Duplicate" | "Invalid"
    data: dict[str, Any]
    error: str | None = None
    matched_student_id: int | None = None
    matched_student_code: str | None = None
    match_source: str | None = None  # "database" | "file"
    duplicate_key: tuple[str, ...] = ()


@dataclass(slots=True)
class ImportPreview:
    """Summary and row-level breakdown before committing a student import."""

    rows: list[ImportPreviewRow] = field(default_factory=list)
    new_count: int = 0
    duplicate_count: int = 0
    invalid_count: int = 0

    @property
    def total_count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True, slots=True)
class ImportCommitResult:
    """Outcome summary of committing an import preview."""

    created_count: int
    updated_count: int
    skipped_count: int
    invalid_count: int


def validate_full_name(full_name: str | None) -> str:
    """Validate and normalize a student's full name."""
    if not isinstance(full_name, str):
        raise StudentValidationError("Full name is required.")
    cleaned = " ".join(full_name.strip().split())
    if not cleaned:
        raise StudentValidationError("Full name is required.")
    if len(cleaned) > 150:
        raise StudentValidationError("Full name must be 150 characters or fewer.")
    return cleaned


def validate_learning_mode(learning_mode: str | None) -> str:
    """Validate and normalize learning mode ('Online' or 'Offline')."""
    if not isinstance(learning_mode, str) or not learning_mode.strip():
        raise StudentValidationError("Learning mode must be 'Online' or 'Offline'.")
    normalized = learning_mode.strip().lower()
    if normalized == "online":
        return "Online"
    if normalized == "offline":
        return "Offline"
    raise StudentValidationError(
        f"Invalid learning mode '{learning_mode}'. Must be 'Online' or 'Offline'."
    )


def validate_status(status: str | None) -> str:
    """Validate and normalize student status ('Active', 'Inactive', or 'Archived')."""
    if not isinstance(status, str) or not status.strip():
        raise StudentValidationError("Status must be 'Active', 'Inactive', or 'Archived'.")
    normalized = status.strip().lower()
    mapping = {
        "active": "Active",
        "inactive": "Inactive",
        "archived": "Archived",
    }
    if normalized not in mapping:
        raise StudentValidationError(
            f"Invalid status '{status}'. Must be 'Active', 'Inactive', or 'Archived'."
        )
    return mapping[normalized]


def validate_email(email: str | None) -> str | None:
    """Validate optional email format and return lowercase address or None."""
    if email is None:
        return None
    if not isinstance(email, str):
        raise StudentValidationError("Invalid email value.")
    cleaned = email.strip().lower()
    if not cleaned:
        return None
    if len(cleaned) > 255 or not _EMAIL_RE.match(cleaned):
        raise StudentValidationError(f"Invalid email format: '{email}'.")
    return cleaned


def validate_phone(phone: str | None) -> str | None:
    """Validate optional phone format (7-15 digits) and return trimmed value or None."""
    if phone is None:
        return None
    if not isinstance(phone, str):
        phone = str(phone)
    cleaned = phone.strip()
    if not cleaned:
        return None
    if not _PHONE_ALLOWED_RE.match(cleaned):
        raise StudentValidationError(f"Invalid phone format: '{phone}'.")
    digit_count = sum(ch.isdigit() for ch in cleaned)
    if not (7 <= digit_count <= 15):
        raise StudentValidationError(
            f"Phone number must contain between 7 and 15 digits: '{phone}'."
        )
    return cleaned


def validate_enrollment_date(value: date | datetime | str | None) -> date:
    """Validate and coerce an enrollment date, defaulting to today (local Asia/Kolkata)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return to_local(utc_now()).date()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return date.fromisoformat(text)
        except ValueError:
            parsed = pd.to_datetime(text, errors="coerce")
            if pd.isna(parsed):
                raise StudentValidationError(f"Invalid enrollment date: '{value}'.")
            return parsed.date()
    raise StudentValidationError(f"Invalid enrollment date: '{value}'.")


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def duplicate_key_for_student(
    full_name: str,
    email: str | None,
    phone: str | None,
) -> tuple[str, ...]:
    """Compute duplicate matching key: email if present, else lowercase full_name + phone."""
    if email:
        return ("email", email.strip().lower())
    normalized_name = " ".join(full_name.strip().lower().split())
    normalized_phone = (phone or "").strip()
    return ("name_phone", normalized_name, normalized_phone)


def _sanitize_student_code_filename(student_code: str) -> str:
    safe_code = re.sub(r"[^A-Za-z0-9_-]", "", student_code or "")
    if not safe_code:
        raise AvatarValidationError("Invalid student code for avatar storage.")
    return safe_code


def save_student_avatar(
    student_code: str,
    photo_bytes: bytes,
    filename: str,
    *,
    avatars_dir: Path | None = None,
) -> str:
    """Validate and persist an uploaded avatar image under assets/avatars/<student_code>.<ext>."""
    if not photo_bytes:
        raise AvatarValidationError("Uploaded photo file is empty.")
    if len(photo_bytes) > MAX_AVATAR_BYTES:
        raise AvatarValidationError("Photo exceeds the 2 MB maximum file size limit.")

    safe_code = _sanitize_student_code_filename(student_code)
    leaf_name = Path(filename or "").name
    ext = Path(leaf_name).suffix.lower().lstrip(".")
    if ext not in ALLOWED_AVATAR_EXTENSIONS:
        raise AvatarValidationError(
            "Unsupported photo format. Please upload a PNG or JPG image."
        )
    normalized_ext = "jpg" if ext == "jpeg" else ext

    try:
        with Image.open(BytesIO(photo_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise AvatarValidationError("Uploaded file is not a valid PNG or JPG image.") from exc

    target_dir = avatars_dir or AVATARS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    # Remove older avatar files for the same student_code if extension changed
    for old_ext in ALLOWED_AVATAR_EXTENSIONS:
        old_path = target_dir / f"{safe_code}.{old_ext}"
        if old_path.exists():
            old_path.unlink()

    target_path = target_dir / f"{safe_code}.{normalized_ext}"
    target_path.write_bytes(photo_bytes)

    try:
        return target_path.resolve().relative_to(BASE_DIR.resolve()).as_posix()
    except ValueError:
        return str(target_path)


def _remove_student_avatar_file(photo_path: str | None) -> None:
    if not photo_path:
        return
    candidate = Path(photo_path)
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    if candidate.exists() and candidate.is_file():
        candidate.unlink()


def generate_initials_avatar_bytes(
    full_name: str,
    student_code: str = "",
    *,
    size: int = 128,
) -> bytes:
    """Generate a fallback PNG initials avatar in memory."""
    parts = [part for part in (full_name or "?").strip().split() if part]
    if len(parts) >= 2:
        initials = (parts[0][0] + parts[-1][0]).upper()
    elif parts:
        initials = parts[0][:2].upper()
    else:
        initials = "?"

    seed = student_code or full_name or "ClassXP"
    color = _AVATAR_PALETTE[sum(ord(ch) for ch in seed) % len(_AVATAR_PALETTE)]

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, size - 1, size - 1), fill=color + (255,))

    try:
        font = ImageFont.load_default(size=max(16, int(size * 0.38)))
    except TypeError:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), initials, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    x = (size - text_w) / 2 - bbox[0]
    y = (size - text_h) / 2 - bbox[1]
    draw.text((x, y), initials, fill=(255, 255, 255, 255), font=font)

    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def get_student_avatar_bytes(student: Student) -> bytes:
    """Return uploaded avatar bytes if present on disk, else a generated initials PNG."""
    if student.photo_path:
        candidate = Path(student.photo_path)
        if not candidate.is_absolute():
            candidate = BASE_DIR / candidate
        if candidate.exists() and candidate.is_file():
            return candidate.read_bytes()
    return generate_initials_avatar_bytes(student.full_name, student.student_code)


def create_student(
    session: Session,
    *,
    acting_admin_id: int | None,
    full_name: str,
    learning_mode: str = "Offline",
    email: str | None = None,
    phone: str | None = None,
    enrollment_date: date | datetime | str | None = None,
    status: str = "Active",
    notes: str | None = None,
    photo_bytes: bytes | None = None,
    photo_filename: str | None = None,
    avatars_dir: Path | None = None,
) -> Student:
    """Create a new student with validation, auto student_code, and optional avatar."""
    require_acting_admin(session, acting_admin_id)

    student = Student(
        full_name=validate_full_name(full_name),
        learning_mode=validate_learning_mode(learning_mode),
        email=validate_email(email),
        phone=validate_phone(phone),
        enrollment_date=validate_enrollment_date(enrollment_date),
        status=validate_status(status),
        notes=_clean_optional_text(notes),
    )
    session.add(student)
    session.flush()

    if photo_bytes is not None:
        if not photo_filename:
            raise AvatarValidationError("Photo filename is required when uploading an avatar.")
        student.photo_path = save_student_avatar(
            student.student_code,
            photo_bytes,
            photo_filename,
            avatars_dir=avatars_dir,
        )
        session.flush()

    logger.info(
        "Created student %s (%s, %s) by admin_id=%s.",
        student.student_code,
        student.full_name,
        student.learning_mode,
        acting_admin_id,
    )
    return student


def get_student(session: Session, student_id: int) -> Student | None:
    """Fetch a student by primary key."""
    return session.get(Student, student_id)


def get_student_by_code(session: Session, student_code: str) -> Student | None:
    """Fetch a student by unique student_code."""
    return session.scalar(
        select(Student).where(Student.student_code == student_code.strip().upper())
    )


def update_student(
    session: Session,
    *,
    acting_admin_id: int | None,
    student_id: int,
    full_name: Any = _UNSET,
    learning_mode: Any = _UNSET,
    email: Any = _UNSET,
    phone: Any = _UNSET,
    enrollment_date: Any = _UNSET,
    status: Any = _UNSET,
    notes: Any = _UNSET,
    photo_bytes: bytes | None = None,
    photo_filename: str | None = None,
    remove_photo: bool = False,
    avatars_dir: Path | None = None,
) -> Student:
    """Update an existing student's profile fields and/or avatar."""
    require_acting_admin(session, acting_admin_id)

    student = session.get(Student, student_id)
    if student is None:
        raise StudentNotFoundError(f"Student id={student_id} not found.")

    if full_name is not _UNSET:
        student.full_name = validate_full_name(full_name)
    if learning_mode is not _UNSET:
        student.learning_mode = validate_learning_mode(learning_mode)
    if email is not _UNSET:
        student.email = validate_email(email)
    if phone is not _UNSET:
        student.phone = validate_phone(phone)
    if enrollment_date is not _UNSET:
        student.enrollment_date = validate_enrollment_date(enrollment_date)
    if status is not _UNSET:
        student.status = validate_status(status)
    if notes is not _UNSET:
        student.notes = _clean_optional_text(notes)

    if remove_photo and student.photo_path:
        _remove_student_avatar_file(student.photo_path)
        student.photo_path = None

    if photo_bytes is not None:
        if not photo_filename:
            raise AvatarValidationError("Photo filename is required when uploading an avatar.")
        student.photo_path = save_student_avatar(
            student.student_code,
            photo_bytes,
            photo_filename,
            avatars_dir=avatars_dir,
        )

    session.flush()
    logger.info("Updated student %s (id=%d) by admin_id=%s.", student.student_code, student.id, acting_admin_id)
    return student


def archive_student(
    session: Session,
    *,
    acting_admin_id: int | None,
    student_id: int,
) -> Student:
    """Archive a student without deleting historical transactions."""
    return update_student(
        session,
        acting_admin_id=acting_admin_id,
        student_id=student_id,
        status="Archived",
    )


def restore_student(
    session: Session,
    *,
    acting_admin_id: int | None,
    student_id: int,
    target_status: str = "Active",
) -> Student:
    """Restore an archived/inactive student to Active or Inactive status."""
    validated_target = validate_status(target_status)
    if validated_target == "Archived":
        raise StudentValidationError("Restore target status must be 'Active' or 'Inactive'.")
    return update_student(
        session,
        acting_admin_id=acting_admin_id,
        student_id=student_id,
        status=validated_target,
    )


def delete_student(
    session: Session,
    *,
    acting_admin_id: int | None,
    student_id: int,
) -> None:
    """Hard-delete a student ONLY if they have zero point transactions."""
    require_acting_admin(session, acting_admin_id)

    student = session.get(Student, student_id)
    if student is None:
        raise StudentNotFoundError(f"Student id={student_id} not found.")

    has_txns = session.scalar(
        select(PointTransaction.id)
        .where(PointTransaction.student_id == student_id)
        .limit(1)
    )
    if has_txns is not None:
        raise StudentArchiveError(
            f"Cannot delete student {student.student_code} because they have point transactions. Archive instead."
        )

    _remove_student_avatar_file(student.photo_path)
    session.delete(student)
    session.flush()
    logger.info("Deleted unused student %s (id=%d) by admin_id=%s.", student.student_code, student_id, acting_admin_id)


def list_students(
    session: Session,
    *,
    search: str | None = None,
    learning_mode: str | None = None,
    status: str | None = None,
) -> list[Student]:
    """List students in one unified classroom list with search, mode, and status filters."""
    stmt = select(Student)

    if search and search.strip():
        pattern = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Student.full_name.ilike(pattern),
                Student.student_code.ilike(pattern),
            )
        )

    if learning_mode and learning_mode.strip().lower() != "all":
        stmt = stmt.where(Student.learning_mode == validate_learning_mode(learning_mode))

    if status and status.strip().lower() != "all":
        stmt = stmt.where(Student.status == validate_status(status))

    stmt = stmt.order_by(Student.student_code.asc())
    return list(session.scalars(stmt).all())


def get_student_counts_by_mode(
    session: Session,
    *,
    status: str | None = None,
) -> dict[str, int]:
    """Return total, Online, and Offline student counts (optionally filtered by status)."""
    stmt = select(Student.learning_mode, func.count(Student.id)).group_by(Student.learning_mode)
    if status and status.strip().lower() != "all":
        stmt = stmt.where(Student.status == validate_status(status))

    counts = {"total": 0, "Online": 0, "Offline": 0}
    for mode, count in session.execute(stmt).all():
        if mode in ("Online", "Offline"):
            counts[mode] = int(count)
        counts["total"] += int(count)
    return counts


_IMPORT_COLUMN_ALIASES: dict[str, str] = {
    "full_name": "full_name",
    "name": "full_name",
    "student_name": "full_name",
    "learning_mode": "learning_mode",
    "mode": "learning_mode",
    "email": "email",
    "phone": "phone",
    "enrollment_date": "enrollment_date",
    "status": "status",
    "notes": "notes",
}


def _read_import_dataframe(file_bytes: bytes, filename: str) -> pd.DataFrame:
    if not file_bytes:
        raise StudentValidationError("Uploaded import file is empty.")
    if len(file_bytes) > MAX_IMPORT_BYTES:
        raise StudentValidationError("Import file exceeds the 10 MB maximum file size limit.")
    ext = Path(Path(filename).name).suffix.lower()
    if ext == ".csv":
        df = pd.read_csv(BytesIO(file_bytes), dtype=str, keep_default_na=False)
    elif ext in (".xlsx", ".xls"):
        df = pd.read_excel(BytesIO(file_bytes), dtype=str, keep_default_na=False)
    else:
        raise StudentValidationError("Unsupported import file type. Please upload CSV or XLSX.")

    renamed: dict[str, str] = {}
    for col in df.columns:
        normalized_col = str(col).strip().lower().replace(" ", "_")
        if normalized_col in _IMPORT_COLUMN_ALIASES:
            renamed[col] = _IMPORT_COLUMN_ALIASES[normalized_col]
    df = df.rename(columns=renamed)

    if "full_name" not in df.columns:
        raise StudentValidationError(
            "Import file must contain a 'full_name' (or 'name') column."
        )
    return df


def _build_existing_student_lookup(session: Session) -> dict[tuple[str, ...], Student]:
    lookup: dict[tuple[str, ...], Student] = {}
    for student in session.scalars(select(Student).order_by(Student.id.asc())).all():
        if student.email:
            lookup[("email", student.email.strip().lower())] = student
        name_phone_key = duplicate_key_for_student(student.full_name, None, student.phone)
        lookup.setdefault(name_phone_key, student)
    return lookup


def _lookup_existing_match(
    lookup: dict[tuple[str, ...], Student],
    full_name: str,
    email: str | None,
    phone: str | None,
) -> Student | None:
    if email:
        match = lookup.get(("email", email.strip().lower()))
        if match is not None:
            return match
    return lookup.get(duplicate_key_for_student(full_name, None, phone))


def preview_student_import(
    session: Session,
    file_bytes: bytes,
    filename: str,
) -> ImportPreview:
    """Parse CSV/XLSX and classify rows into New, Duplicate, or Invalid before commit."""
    df = _read_import_dataframe(file_bytes, filename)
    existing_lookup = _build_existing_student_lookup(session)
    seen_in_file: dict[tuple[str, ...], int] = {}

    preview = ImportPreview()
    for idx, raw_row in df.iterrows():
        row_number = int(idx) + 1  # 1-based data row index
        row_dict = {str(k): ("" if pd.isna(v) else str(v).strip()) for k, v in raw_row.items()}

        try:
            clean_name = validate_full_name(row_dict.get("full_name"))
            clean_mode = validate_learning_mode(row_dict.get("learning_mode") or "Offline")
            clean_email = validate_email(row_dict.get("email"))
            clean_phone = validate_phone(row_dict.get("phone"))
            clean_date = validate_enrollment_date(row_dict.get("enrollment_date"))
            clean_status = validate_status(row_dict.get("status") or "Active")
            clean_notes = _clean_optional_text(row_dict.get("notes"))
        except StudentValidationError as exc:
            preview.rows.append(
                ImportPreviewRow(
                    row_number=row_number,
                    status="Invalid",
                    data=row_dict,
                    error=str(exc),
                )
            )
            preview.invalid_count += 1
            continue

        normalized_data: dict[str, Any] = {
            "full_name": clean_name,
            "learning_mode": clean_mode,
            "email": clean_email,
            "phone": clean_phone,
            "enrollment_date": clean_date,
            "status": clean_status,
            "notes": clean_notes,
        }
        dup_key = duplicate_key_for_student(clean_name, clean_email, clean_phone)

        db_match = _lookup_existing_match(existing_lookup, clean_name, clean_email, clean_phone)
        if db_match is not None:
            preview.rows.append(
                ImportPreviewRow(
                    row_number=row_number,
                    status="Duplicate",
                    data=normalized_data,
                    matched_student_id=db_match.id,
                    matched_student_code=db_match.student_code,
                    match_source="database",
                    duplicate_key=dup_key,
                )
            )
            preview.duplicate_count += 1
            continue

        # Also check email/name_phone keys seen earlier in the same import file
        file_dup = False
        if dup_key in seen_in_file:
            file_dup = True
        elif clean_email and duplicate_key_for_student(clean_name, None, clean_phone) in seen_in_file:
            file_dup = True

        if file_dup:
            preview.rows.append(
                ImportPreviewRow(
                    row_number=row_number,
                    status="Duplicate",
                    data=normalized_data,
                    match_source="file",
                    duplicate_key=dup_key,
                )
            )
            preview.duplicate_count += 1
            continue

        seen_in_file[dup_key] = row_number
        if clean_email:
            seen_in_file[duplicate_key_for_student(clean_name, None, clean_phone)] = row_number

        preview.rows.append(
            ImportPreviewRow(
                row_number=row_number,
                status="New",
                data=normalized_data,
                duplicate_key=dup_key,
            )
        )
        preview.new_count += 1

    return preview


def commit_student_import(
    session: Session,
    *,
    acting_admin_id: int | None,
    preview: ImportPreview,
    duplicate_strategy: str = "skip",
) -> ImportCommitResult:
    """Commit a previewed import: insert New rows and skip or update Duplicates."""
    require_acting_admin(session, acting_admin_id)
    if duplicate_strategy not in ("skip", "update"):
        raise StudentValidationError("duplicate_strategy must be 'skip' or 'update'.")

    created_count = 0
    updated_count = 0
    skipped_count = 0
    invalid_count = 0

    created_by_key: dict[tuple[str, ...], Student] = {}

    for row in preview.rows:
        if row.status == "Invalid":
            invalid_count += 1
            continue

        if row.status == "New":
            student = create_student(
                session,
                acting_admin_id=acting_admin_id,
                full_name=row.data["full_name"],
                learning_mode=row.data["learning_mode"],
                email=row.data["email"],
                phone=row.data["phone"],
                enrollment_date=row.data["enrollment_date"],
                status=row.data["status"],
                notes=row.data["notes"],
            )
            created_by_key[row.duplicate_key] = student
            if row.data["email"]:
                fallback_key = duplicate_key_for_student(
                    row.data["full_name"], None, row.data["phone"]
                )
                created_by_key[fallback_key] = student
            created_count += 1
            continue

        if row.status == "Duplicate":
            if duplicate_strategy == "skip":
                skipped_count += 1
                continue

            target_id = row.matched_student_id
            if target_id is None and row.match_source == "file":
                created_target = created_by_key.get(row.duplicate_key)
                if created_target is not None:
                    target_id = created_target.id

            if target_id is None:
                skipped_count += 1
                continue

            update_student(
                session,
                acting_admin_id=acting_admin_id,
                student_id=target_id,
                full_name=row.data["full_name"],
                learning_mode=row.data["learning_mode"],
                email=row.data["email"],
                phone=row.data["phone"],
                enrollment_date=row.data["enrollment_date"],
                status=row.data["status"],
                notes=row.data["notes"],
            )
            updated_count += 1

    logger.info(
        "Committed student import (created=%d, updated=%d, skipped=%d, invalid=%d) by admin_id=%s.",
        created_count,
        updated_count,
        skipped_count,
        invalid_count,
        acting_admin_id,
    )
    return ImportCommitResult(
        created_count=created_count,
        updated_count=updated_count,
        skipped_count=skipped_count,
        invalid_count=invalid_count,
    )


def _students_to_dataframe(students: Sequence[Student]) -> pd.DataFrame:
    records = [
        {
            "student_code": s.student_code,
            "full_name": s.full_name,
            "learning_mode": s.learning_mode,
            "email": s.email or "",
            "phone": s.phone or "",
            "enrollment_date": s.enrollment_date.isoformat(),
            "current_points": s.current_points,
            "status": s.status,
            "notes": s.notes or "",
        }
        for s in students
    ]
    return pd.DataFrame(
        records,
        columns=[
            "student_code",
            "full_name",
            "learning_mode",
            "email",
            "phone",
            "enrollment_date",
            "current_points",
            "status",
            "notes",
        ],
    )


def export_students_csv(students: Sequence[Student]) -> bytes:
    """Serialize students to UTF-8 CSV bytes."""
    df = _students_to_dataframe(students)
    return df.to_csv(index=False).encode("utf-8")


def export_students_xlsx(students: Sequence[Student]) -> bytes:
    """Serialize students to Excel (.xlsx) bytes."""
    df = _students_to_dataframe(students)
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Students")
    return buf.getvalue()
