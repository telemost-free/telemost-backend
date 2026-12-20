from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


class Base(DeclarativeBase):
    pass


engine = create_async_engine(settings.database_url)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    from app import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all не добавляет колонки в уже существующую таблицу rooms
        await conn.execute(
            text(
                "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS owner_id INTEGER "
                "REFERENCES users(id) ON DELETE SET NULL"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_rooms_owner_id ON rooms (owner_id)"
            )
        )
        await conn.execute(
            text("ALTER TABLE recordings ADD COLUMN IF NOT EXISTS transcript JSONB")
        )
        await conn.execute(
            text("ALTER TABLE recordings ADD COLUMN IF NOT EXISTS summary TEXT")
        )
        await conn.execute(
            text(
                "ALTER TABLE recordings ADD COLUMN IF NOT EXISTS summary_status "
                "VARCHAR(32) NOT NULL DEFAULT 'none'"
            )
        )
        await conn.execute(
            text("ALTER TABLE recordings ADD COLUMN IF NOT EXISTS summary_error TEXT")
        )
        await conn.execute(
            text(
                "ALTER TABLE recordings ADD COLUMN IF NOT EXISTS summary_updated_at "
                "TIMESTAMPTZ"
            )
        )


async def close_db() -> None:
    await engine.dispose()


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
