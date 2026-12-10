"""SQLAlchemy 2.x engine, PRAGMA configuration, migrations, and session management."""

from __future__ import annotations

import importlib
import pkgutil
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker

import db.migrations as migrations_pkg
from config import DATABASE_URL
from db.models import SchemaVersion
from utils.logging_config import get_logger

logger = get_logger("db")

_default_engine: Engine | None = None
_default_session_factory: sessionmaker[Session] | None = None


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    url = make_url(database_url)
    if url.drivername.startswith("sqlite") and url.database and url.database != ":memory:":
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)


def _configure_sqlite_pragmas(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a configured SQLAlchemy Engine with SQLite FK and WAL pragmas."""
    target_url = database_url or DATABASE_URL
    _ensure_sqlite_parent_dir(target_url)

    connect_args = {"check_same_thread": False} if target_url.startswith("sqlite") else {}
    engine = create_engine(
        target_url,
        echo=False,
        future=True,
        connect_args=connect_args,
    )
    if target_url.startswith("sqlite"):
        _configure_sqlite_pragmas(engine)
    return engine


def get_engine() -> Engine:
    """Return the singleton application Engine."""
    global _default_engine
    if _default_engine is None:
        _default_engine = create_db_engine()
    return _default_engine


def dispose_default_engine() -> None:
    """Dispose the singleton default engine and clear cached session factory."""
    global _default_engine, _default_session_factory
    if _default_engine is not None:
        _default_engine.dispose()
    _default_engine = None
    _default_session_factory = None


def reset_db_engine(database_url: str | None = None) -> Engine:
    """Dispose any active default engine and return a freshly initialized Engine."""
    dispose_default_engine()
    if database_url is not None:
        return create_db_engine(database_url)
    return get_engine()


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Return a sessionmaker bound to the given engine or default application engine."""
    global _default_session_factory
    if engine is not None:
        return sessionmaker(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )
    if _default_session_factory is None:
        _default_session_factory = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )
    return _default_session_factory


@contextmanager
def get_session(
    session_factory: sessionmaker[Session] | None = None,
    engine: Engine | None = None,
) -> Iterator[Session]:
    """Provide a transactional SQLAlchemy Session with automatic commit/rollback."""
    factory = session_factory or get_session_factory(engine=engine)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _discover_migrations() -> list[tuple[int, str, object]]:
    """Discover migration modules inside db.migrations ordered by VERSION."""
    migrations: list[tuple[int, str, object]] = []
    for module_info in pkgutil.iter_modules(migrations_pkg.__path__):
        if module_info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{migrations_pkg.__name__}.{module_info.name}")
        version = getattr(mod, "VERSION", None)
        upgrade_fn = getattr(mod, "upgrade", None)
        description = getattr(mod, "DESCRIPTION", module_info.name)
        if isinstance(version, int) and callable(upgrade_fn):
            migrations.append((version, str(description), upgrade_fn))
    migrations.sort(key=lambda item: item[0])
    return migrations


def apply_migrations(engine: Engine) -> list[int]:
    """Run any unapplied versioned migrations and return newly applied version numbers."""
    SchemaVersion.__table__.create(bind=engine, checkfirst=True)
    factory = get_session_factory(engine=engine)

    with get_session(session_factory=factory) as session:
        applied_versions = set(session.scalars(select(SchemaVersion.version)).all())

    newly_applied: list[int] = []
    for version, description, upgrade_fn in _discover_migrations():
        if version in applied_versions:
            continue
        logger.info("Applying database migration v%d: %s", version, description)
        upgrade_fn(engine)  # type: ignore[operator]
        with get_session(session_factory=factory) as session:
            session.add(SchemaVersion(version=version, description=description))
        newly_applied.append(version)

    return newly_applied


def init_db(engine: Engine | None = None, database_url: str | None = None) -> Engine:
    """Initialize schema via migrations and run idempotent default seeding."""
    from db.seed import seed_defaults

    target_engine = engine
    if target_engine is None:
        target_engine = create_db_engine(database_url) if database_url else get_engine()

    apply_migrations(target_engine)

    factory = get_session_factory(engine=target_engine)
    with get_session(session_factory=factory) as session:
        seed_defaults(session)

    logger.info("Database initialized successfully (%s).", target_engine.url)
    return target_engine
