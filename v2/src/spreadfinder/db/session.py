from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.config import Settings, get_settings


def build_engine(settings: Settings | None = None):  # type: ignore[no-untyped-def]
    active = settings or get_settings()
    return create_engine(active.database_url.get_secret_value(), pool_pre_ping=True)


def build_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=build_engine(settings), expire_on_commit=False)


@contextmanager
def session_scope(settings: Settings | None = None) -> Iterator[Session]:
    factory = build_session_factory(settings)
    with factory.begin() as session:
        yield session
