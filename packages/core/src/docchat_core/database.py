from pydantic import PostgresDsn
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

type SessionFactory = async_sessionmaker[AsyncSession]


class Base(DeclarativeBase):
    pass


def create_engine(url: PostgresDsn) -> AsyncEngine:
    return create_async_engine(str(url), pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False)


async def lock_owner(session: AsyncSession, owner_id: str) -> None:
    """Serialises one user's limit checks until the transaction ends, across all replicas."""
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(owner_id, 0))))
