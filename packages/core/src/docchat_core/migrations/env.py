import asyncio

from alembic import context
from docchat_core import chunks, conversations, documents, usage  # noqa: F401
from docchat_core.database import Base, create_engine
from docchat_core.settings import CoreSettings
from sqlalchemy import Connection


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    engine = create_engine(CoreSettings().database_url)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


asyncio.run(main())
