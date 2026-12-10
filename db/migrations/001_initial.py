"""Migration 001: Initial ClassXP database schema."""

from sqlalchemy.engine import Engine

from db.models import Base

VERSION = 1
DESCRIPTION = "Initial schema for ClassXP"


def upgrade(engine: Engine) -> None:
    """Create all initial tables, constraints, and indexes."""
    Base.metadata.create_all(bind=engine)
