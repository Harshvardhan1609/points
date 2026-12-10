"""Consistent SQLite backup, integrity validation, safe atomic restore, and auto-backup service.

Backup archive choice:
    Each backup is stored as a single ZIP archive under backups/
    (e.g. classxp_backup_YYYYMMDD_HHMMSS.zip) containing:
      - classxp.db: consistent hot snapshot created via sqlite3.Connection.backup()
        and verified with PRAGMA integrity_check
      - avatars/: copies of all student avatar files from assets/avatars/
      - manifest.json: backup metadata and schema version

    Restore accepts both .zip backup archives and standalone .db SQLite files.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from config import (
    APP_VERSION,
    AVATARS_DIR,
    BACKUPS_DIR,
    DB_PATH,
    MAX_BACKUP_UPLOAD_BYTES,
)
from db.database import create_db_engine, dispose_default_engine, get_session_factory
from services.auth_service import require_acting_admin
from services.settings_service import get_settings
from utils.logging_config import get_logger
from utils.timezone import to_local, utc_now

logger = get_logger("services.backup")

EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "admins",
        "students",
        "point_transactions",
        "activity_categories",
        "achievements",
        "student_achievements",
        "application_settings",
        "schema_version",
    }
)


class BackupServiceError(ValueError):
    """Base error for backup and restore operations."""


class BackupValidationError(BackupServiceError):
    """Raised when a backup file is corrupted, missing tables, or not a valid ClassXP DB."""


class BackupRestoreError(BackupServiceError):
    """Raised when restoring a backup fails (after rolling back to pre-restore backup)."""


@dataclass(frozen=True, slots=True)
class BackupInfo:
    """Metadata for a stored backup archive."""

    filename: str
    path: Path
    created_at: datetime
    size_bytes: int
    kind: str  # "manual" | "pre_restore" | "auto" | "other"


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """Outcome summary of a successful database restore."""

    restored_from: str
    pre_restore_backup: BackupInfo
    avatars_restored: int


def _classify_backup_kind(filename: str) -> str:
    lower = filename.lower()
    if lower.startswith("classxp_prerestore_"):
        return "pre_restore"
    if lower.startswith("classxp_autobackup_"):
        return "auto"
    if lower.startswith("classxp_backup_"):
        return "manual"
    return "other"


def _unique_backup_path(backups_dir: Path, prefix: str, now: datetime) -> Path:
    local_ts = to_local(now).strftime("%Y%m%d_%H%M%S")
    candidate = backups_dir / f"{prefix}_{local_ts}.zip"
    if not candidate.exists():
        return candidate
    counter = 1
    while True:
        alt = backups_dir / f"{prefix}_{local_ts}_{counter:02d}.zip"
        if not alt.exists():
            return alt
        counter += 1


def _verify_sqlite_db(db_file: Path) -> int:
    """Validate SQLite header, PRAGMA integrity_check, and ClassXP tables; return schema version."""
    if not db_file.exists() or not db_file.is_file() or db_file.stat().st_size < 100:
        raise BackupValidationError("Backup file is missing, empty, or too small to be a SQLite DB.")

    with db_file.open("rb") as fh:
        header = fh.read(16)
    if header != b"SQLite format 3\x00":
        raise BackupValidationError("File is not a valid SQLite 3 database.")

    try:
        conn = sqlite3.connect(str(db_file))
    except sqlite3.Error as exc:
        raise BackupValidationError(f"Could not open SQLite database: {exc}") from exc

    try:
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
        if not integrity_rows or integrity_rows[0][0] != "ok":
            raise BackupValidationError(f"SQLite integrity check failed: {integrity_rows}")

        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        found_tables = {str(row[0]) for row in table_rows}
        missing = EXPECTED_TABLES - found_tables
        if missing:
            raise BackupValidationError(
                f"Backup is not a valid ClassXP database (missing tables: {sorted(missing)})."
            )

        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM schema_version"
        ).fetchone()
        schema_ver = row[0] if row else 0
        if not schema_ver or int(schema_ver) < 1:
            raise BackupValidationError("Backup database has no valid ClassXP schema_version.")
        return int(schema_ver)
    except sqlite3.Error as exc:
        raise BackupValidationError(f"Backup validation failed: {exc}") from exc
    finally:
        conn.close()


def _create_backup_archive(
    *,
    db_path: Path,
    backups_dir: Path,
    avatars_dir: Path,
    prefix: str = "classxp_backup",
    now: datetime | None = None,
) -> BackupInfo:
    if not db_path.exists():
        raise BackupServiceError(f"Source database does not exist at {db_path}.")

    backups_dir.mkdir(parents=True, exist_ok=True)
    current_time = now or utc_now()
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)

    archive_path = _unique_backup_path(backups_dir, prefix, current_time)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        tmp_db = Path(tmp_dir) / "classxp.db"

        src_conn = sqlite3.connect(str(db_path), timeout=10.0)
        dst_conn = sqlite3.connect(str(tmp_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        schema_ver = _verify_sqlite_db(tmp_db)

        avatar_files: list[Path] = []
        if avatars_dir.exists():
            avatar_files = [
                p for p in avatars_dir.iterdir()
                if p.is_file() and p.name != ".gitkeep"
            ]

        manifest = {
            "app_version": APP_VERSION,
            "schema_version": schema_ver,
            "created_at_utc": current_time.isoformat(),
            "avatar_count": len(avatar_files),
        }

        tmp_zip = Path(tmp_dir) / archive_path.name
        with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_db, arcname="classxp.db")
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            for avatar in avatar_files:
                zf.write(avatar, arcname=f"avatars/{avatar.name}")

        shutil.move(str(tmp_zip), str(archive_path))

    size_bytes = archive_path.stat().st_size
    logger.info(
        "Created backup %s (%d bytes, %d avatar(s)).",
        archive_path.name,
        size_bytes,
        len(avatar_files),
    )
    return BackupInfo(
        filename=archive_path.name,
        path=archive_path,
        created_at=current_time,
        size_bytes=size_bytes,
        kind=_classify_backup_kind(archive_path.name),
    )


def create_backup(
    session: Session,
    *,
    acting_admin_id: int | None,
    db_path: Path | None = None,
    backups_dir: Path | None = None,
    avatars_dir: Path | None = None,
    now: datetime | None = None,
) -> BackupInfo:
    """Create a manual consistent SQLite + avatars backup archive."""
    require_acting_admin(session, acting_admin_id)
    return _create_backup_archive(
        db_path=db_path or DB_PATH,
        backups_dir=backups_dir or BACKUPS_DIR,
        avatars_dir=avatars_dir or AVATARS_DIR,
        prefix="classxp_backup",
        now=now,
    )


def list_backups(backups_dir: Path | None = None) -> list[BackupInfo]:
    """List available backup files sorted newest first."""
    target_dir = backups_dir or BACKUPS_DIR
    if not target_dir.exists():
        return []

    items: list[BackupInfo] = []
    for path in target_dir.iterdir():
        if not path.is_file() or path.name == ".gitkeep":
            continue
        if path.suffix.lower() not in (".zip", ".db"):
            continue
        stat = path.stat()
        created = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        items.append(
            BackupInfo(
                filename=path.name,
                path=path,
                created_at=created,
                size_bytes=stat.st_size,
                kind=_classify_backup_kind(path.name),
            )
        )

    items.sort(key=lambda b: (b.created_at, b.filename), reverse=True)
    return items


def _sanitize_filename(filename: str) -> str:
    leaf = Path(filename or "").name
    if not leaf or leaf != filename or ".." in leaf or "/" in filename or "\\" in filename:
        raise BackupValidationError(f"Invalid backup filename: '{filename}'.")
    return leaf


def read_backup_bytes(filename: str, backups_dir: Path | None = None) -> bytes:
    """Read raw bytes of a named backup file for download."""
    safe_name = _sanitize_filename(filename)
    target_dir = (backups_dir or BACKUPS_DIR).resolve()
    candidate = (target_dir / safe_name).resolve()
    if candidate.parent != target_dir or not candidate.exists() or not candidate.is_file():
        raise BackupServiceError(f"Backup '{safe_name}' not found.")
    return candidate.read_bytes()


def _extract_and_validate_backup(
    *,
    source_bytes: bytes,
    source_name: str,
    extract_dir: Path,
) -> tuple[Path, list[Path]]:
    """Validate a .zip or .db backup and return (validated_db_path, extracted_avatar_paths)."""
    if not source_bytes:
        raise BackupValidationError("Uploaded backup file is empty.")
    if len(source_bytes) > MAX_BACKUP_UPLOAD_BYTES:
        raise BackupValidationError("Uploaded backup exceeds the 100 MB maximum file size limit.")

    safe_name = Path(source_name or "backup").name
    suffix = Path(safe_name).suffix.lower()
    if suffix == ".zip" or source_bytes[:4] == b"PK\x03\x04":
        zip_path = extract_dir / "candidate.zip"
        zip_path.write_bytes(source_bytes)
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                members = zf.infolist()
                db_member = next(
                    (m for m in members if not m.is_dir() and m.filename.lower().endswith(".db")),
                    None,
                )
                if db_member is None:
                    raise BackupValidationError("Backup ZIP does not contain a .db SQLite file.")

                db_dest = extract_dir / "validated_restore.db"
                with zf.open(db_member) as src_f, db_dest.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)

                avatar_paths: list[Path] = []
                avatars_tmp_dir = extract_dir / "avatars"
                avatars_tmp_dir.mkdir(parents=True, exist_ok=True)
                for m in members:
                    if m.is_dir():
                        continue
                    norm_name = m.filename.replace("\\", "/")
                    if norm_name.startswith("avatars/") and ".." not in norm_name:
                        leaf = Path(norm_name).name
                        if leaf and leaf != ".gitkeep":
                            av_dest = avatars_tmp_dir / leaf
                            with zf.open(m) as src_a, av_dest.open("wb") as dst_a:
                                shutil.copyfileobj(src_a, dst_a)
                            avatar_paths.append(av_dest)
        except zipfile.BadZipFile as exc:
            raise BackupValidationError("Corrupted or invalid ZIP archive.") from exc

        _verify_sqlite_db(db_dest)
        return db_dest, avatar_paths

    if suffix == ".db" or source_bytes[:16] == b"SQLite format 3\x00":
        db_dest = extract_dir / "validated_restore.db"
        db_dest.write_bytes(source_bytes)
        _verify_sqlite_db(db_dest)
        return db_dest, []

    raise BackupValidationError(
        "Unsupported or corrupted backup file. Expected a valid ClassXP .zip or .db file."
    )


def _clear_wal_sidecars(db_path: Path) -> None:
    for ext in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{ext}")
        if sidecar.exists():
            sidecar.unlink()


def _replace_db_and_avatars(
    *,
    validated_db: Path,
    avatar_files: list[Path],
    target_db_path: Path,
    target_avatars_dir: Path,
) -> None:
    target_db_path.parent.mkdir(parents=True, exist_ok=True)
    staged_db = target_db_path.parent / f".restore_{uuid.uuid4().hex}.db"
    shutil.copy2(validated_db, staged_db)
    _clear_wal_sidecars(target_db_path)
    os.replace(staged_db, target_db_path)

    if avatar_files:
        target_avatars_dir.mkdir(parents=True, exist_ok=True)
        for existing in target_avatars_dir.iterdir():
            if existing.is_file() and existing.name != ".gitkeep":
                existing.unlink()
        for av in avatar_files:
            shutil.copy2(av, target_avatars_dir / av.name)


def restore_backup(
    session: Session,
    *,
    acting_admin_id: int | None,
    backup_filename: str | None = None,
    uploaded_bytes: bytes | None = None,
    uploaded_name: str | None = None,
    db_path: Path | None = None,
    backups_dir: Path | None = None,
    avatars_dir: Path | None = None,
    engine: Engine | None = None,
    simulate_failure_after_swap: bool = False,
) -> RestoreResult:
    """Validate backup, create pre-restore backup, dispose engines, atomically swap, and reinit.

    Rolls back automatically to the pre-restore backup if swapping or engine reinitialization fails.
    """
    require_acting_admin(session, acting_admin_id)

    target_db = db_path or DB_PATH
    target_backups = backups_dir or BACKUPS_DIR
    target_avatars = avatars_dir or AVATARS_DIR

    if uploaded_bytes is not None:
        source_bytes = uploaded_bytes
        source_label = uploaded_name or "uploaded_backup.zip"
    elif backup_filename:
        source_bytes = read_backup_bytes(backup_filename, backups_dir=target_backups)
        source_label = backup_filename
    else:
        raise BackupValidationError("Choose an existing backup or upload a backup file to restore.")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        tmp_root = Path(tmp_dir)
        # 1. Validate candidate backup completely BEFORE touching the live DB
        validated_db, avatar_files = _extract_and_validate_backup(
            source_bytes=source_bytes,
            source_name=source_label,
            extract_dir=tmp_root,
        )

        # 2. Close current session cleanly & create automatic pre-restore backup
        session.commit()
        pre_restore = _create_backup_archive(
            db_path=target_db,
            backups_dir=target_backups,
            avatars_dir=target_avatars,
            prefix="classxp_prerestore",
        )

        # 3. Dispose all DB connections before swapping file
        if engine is not None:
            engine.dispose()
        dispose_default_engine()

        # 4. Atomic swap & reinit with automatic rollback on failure
        try:
            _replace_db_and_avatars(
                validated_db=validated_db,
                avatar_files=avatar_files,
                target_db_path=target_db,
                target_avatars_dir=target_avatars,
            )

            if simulate_failure_after_swap:
                raise RuntimeError("Simulated failure after DB swap")

            reinit_engine = create_db_engine(f"sqlite:///{target_db.as_posix()}")
            try:
                _verify_sqlite_db(target_db)
                factory = get_session_factory(engine=reinit_engine)
                with factory() as verify_sess:
                    verify_sess.execute(
                        __import__("sqlalchemy").text("SELECT 1")
                    )
            finally:
                reinit_engine.dispose()
        except Exception as exc:
            logger.error("Restore failed (%s); rolling back to %s.", exc, pre_restore.filename)
            try:
                rollback_dir = tmp_root / "rollback"
                rollback_dir.mkdir(parents=True, exist_ok=True)
                rb_db, rb_avatars = _extract_and_validate_backup(
                    source_bytes=pre_restore.path.read_bytes(),
                    source_name=pre_restore.filename,
                    extract_dir=rollback_dir,
                )
                _replace_db_and_avatars(
                    validated_db=rb_db,
                    avatar_files=rb_avatars,
                    target_db_path=target_db,
                    target_avatars_dir=target_avatars,
                )
            except Exception as rb_exc:
                raise BackupRestoreError(
                    f"Restore failed ({exc}) AND rollback failed ({rb_exc})."
                ) from rb_exc

            raise BackupRestoreError(
                f"Restore failed ({exc}); rolled back to pre-restore backup '{pre_restore.filename}'."
            ) from exc

    logger.info(
        "Restored database from '%s' (pre-restore backup: %s, %d avatar(s)) by admin_id=%s.",
        source_label,
        pre_restore.filename,
        len(avatar_files),
        acting_admin_id,
    )
    return RestoreResult(
        restored_from=source_label,
        pre_restore_backup=pre_restore,
        avatars_restored=len(avatar_files),
    )


def run_auto_backup_if_due(
    session: Session,
    *,
    db_path: Path | None = None,
    backups_dir: Path | None = None,
    avatars_dir: Path | None = None,
    now: datetime | None = None,
) -> BackupInfo | None:
    """Create an automatic startup backup if auto_backup_days > 0 and last backup is older."""
    interval_days = get_settings(session).auto_backup_days
    if interval_days <= 0:
        return None

    target_db = db_path or DB_PATH
    target_backups = backups_dir or BACKUPS_DIR
    target_avatars = avatars_dir or AVATARS_DIR
    current_time = now or utc_now()
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)

    existing = list_backups(backups_dir=target_backups)
    if existing:
        newest = existing[0]
        if (current_time - newest.created_at) < timedelta(days=interval_days):
            return None

    return _create_backup_archive(
        db_path=target_db,
        backups_dir=target_backups,
        avatars_dir=target_avatars,
        prefix="classxp_autobackup",
        now=current_time,
    )
