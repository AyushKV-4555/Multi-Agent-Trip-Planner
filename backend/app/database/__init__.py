"""Async SQLAlchemy engine and sessions."""

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

Sessions = async_sessionmaker[AsyncSession]


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True)


def make_sessions(engine: AsyncEngine) -> Sessions:
    return async_sessionmaker(engine, expire_on_commit=False)


def psycopg_url(sqlalchemy_url: str) -> str:
    """The same database as a plain libpq URL, for LangGraph's Postgres checkpointer."""
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)
