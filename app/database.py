from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings


class Base(DeclarativeBase):
    pass


# A row lock that is waited for longer than this is MySQL error 1205, which becomes
# 409 TRY_AGAIN (app/errors.py). The MySQL default is 50 seconds.
LOCK_WAIT_TIMEOUT_SECONDS = 5


def _make_engine(url: str):
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    # READ COMMITTED, so a read after a row lock sees what other requests have committed.
    # MySQL's default (REPEATABLE READ) keeps showing the snapshot of the request's first read.
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=3600,
        isolation_level="READ COMMITTED",
        connect_args={"init_command": f"SET SESSION innodb_lock_wait_timeout={LOCK_WAIT_TIMEOUT_SECONDS}"},
    )


engine = _make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db
