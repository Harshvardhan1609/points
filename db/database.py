"""SQLAlchemy 2.x engine (Neon Postgres + SQLite test support), migrations, and sessions."""

from __future__ import annotations

import importlib
import pkgutil
import socket
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

import config
import db.migrations as migrations_pkg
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


def create_db_engine(
    database_url: str | None = None,
    *,
    use_null_pool: bool = False,
) -> Engine:
    """Create a configured SQLAlchemy Engine (Neon Postgres pooled/direct or SQLite)."""
    target_url = (database_url or config.get_database_url() or config.DATABASE_URL or "").strip()
    if not target_url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Run `neon deploy` or set DATABASE_URL in .env.local."
        )

    url = make_url(target_url)
    is_sqlite = url.drivername.startswith("sqlite")

    if is_sqlite:
        _ensure_sqlite_parent_dir(target_url)
        engine = create_engine(
            target_url,
            echo=False,
            future=True,
            connect_args={"check_same_thread": False},
        )
        _configure_sqlite_pragmas(engine)
        return engine

    # PostgreSQL / Neon Lakebase Postgres (uses psycopg 3 in SQLAlchemy 2.1)
    kwargs: dict[str, object] = {
        "echo": False,
        "future": True,
        "pool_pre_ping": True,
        "connect_args": {"connect_timeout": 15},
    }
    if use_null_pool:
        kwargs["poolclass"] = NullPool
    else:
        kwargs["pool_recycle"] = 300

    engine = create_engine(target_url, **kwargs)

    # Prefer IPv4 via libpq hostaddr (while preserving host for TLS SNI) so cloud
    # containers without IPv6 egress do not hang on AAAA records.
    if url.host:
        target_host = url.host
        target_port = url.port or 5432

        @event.listens_for(engine, "do_connect")
        def _prefer_ipv4(_dialect, _conn_rec, _cargs, cparams) -> None:
            if "hostaddr" in cparams:
                return
            try:
                infos = socket.getaddrinfo(
                    target_host, target_port, socket.AF_INET, socket.SOCK_STREAM
                )
                if infos:
                    cparams["hostaddr"] = infos[0][4][0]
            except OSError:
                pass

    return engine


def get_engine() -> Engine:
    """Return the singleton application Engine (pooled DATABASE_URL)."""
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
    from db.models import SchemaVersion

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
    """Initialize schema via direct/unpooled migrations and run idempotent seeding."""
    import time
    from sqlalchemy.exc import OperationalError
    from db.seed import seed_defaults

    def _run_init() -> Engine:
        if engine is None and database_url is None:
            # Use direct unpooled connection for migrations when configured (Neon best practice)
            pooled_url = config.get_database_url() or config.DATABASE_URL
            migration_url = config.get_unpooled_database_url() or pooled_url
            if migration_url and not make_url(migration_url).drivername.startswith("sqlite"):
                try:
                    mig_engine = create_db_engine(migration_url, use_null_pool=True)
                    try:
                        apply_migrations(mig_engine)
                    finally:
                        mig_engine.dispose()
                except OperationalError as mig_exc:
                    if pooled_url and migration_url != pooled_url:
                        logger.warning(
                            "Direct migration URL failed (%s); falling back to pooled DATABASE_URL.",
                            type(mig_exc).__name__,
                        )
                        apply_migrations(get_engine())
                    else:
                        raise
                target = get_engine()
            else:
                target = get_engine()
                apply_migrations(target)
        else:
            target = engine or create_db_engine(database_url)
            apply_migrations(target)

        factory = get_session_factory(engine=target)
        with get_session(session_factory=factory) as session:
            seed_defaults(session)
        return target

    last_exc: Exception | None = None
    target_engine: Engine | None = None
    for attempt in range(3):
        try:
            target_engine = _run_init()
            break
        except OperationalError as exc:
            last_exc = exc
            if attempt < 2:
                logger.warning("Database connection attempt %d failed; retrying in 2s...", attempt + 1)
                time.sleep(2)
            else:
                logger.error("Database initialization failed after 3 attempts: %s", exc)
                raise

    assert target_engine is not None
    safe_url = target_engine.url.render_as_string(hide_password=True)
    logger.info("Database initialized successfully (%s).", safe_url)
    return target_engine
