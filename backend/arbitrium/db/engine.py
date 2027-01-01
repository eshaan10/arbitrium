"""SQLAlchemy 2.0 engine and session factory."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from arbitrium.config import settings

# Every open connection is a Postgres backend process of 10-30 MB, and the
# production database is a 512 MB machine. SQLAlchemy's defaults (5 held open, 15
# at peak, per process) are what let the pools help run a 256 MB one out of memory.
# The timeouts turn a stalled database into a prompt error instead of a hung request.
engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=2,
    max_overflow=4,
    pool_timeout=10,
    connect_args={"connect_timeout": 5},
    future=True,
)

SessionLocal = sessionmaker(bind=engine, class_=Session, expire_on_commit=False, future=True)


def get_session() -> Session:
    """Return a new session. Caller is responsible for closing / committing."""
    return SessionLocal()
