from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from docchat_core.database import SessionFactory
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text

from docchat_ai.settings import AiSettings

# Any fixed number: it keeps two replicas from creating the tables at the same moment.
_SETUP_LOCK = 5_201_314


@asynccontextmanager
async def open_checkpointer(settings: AiSettings) -> AsyncIterator[AsyncPostgresSaver]:
    # psycopg takes the plain form of the address that SQLAlchemy uses.
    address = str(settings.database_url).replace("postgresql+psycopg://", "postgresql://", 1)
    async with AsyncConnectionPool[AsyncConnection[DictRow]](
        address,
        open=False,
        max_size=settings.checkpoint_connections,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": "-c search_path=checkpoints",
        },
        check=AsyncConnectionPool.check_connection,
    ) as pool:
        saver = AsyncPostgresSaver(pool, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
        async with pool.connection() as connection:
            await connection.execute("SELECT pg_advisory_lock(%s)", (_SETUP_LOCK,))
            try:
                await saver.setup()
            finally:
                await connection.execute("SELECT pg_advisory_unlock(%s)", (_SETUP_LOCK,))
        yield saver


async def delete_orphans(sessions: SessionFactory, checkpointer: AsyncPostgresSaver) -> None:
    """Forgets conversations that the user has deleted."""
    async with sessions() as session:
        threads = await session.scalars(
            text(
                "SELECT DISTINCT thread_id FROM checkpoints.checkpoints AS c WHERE NOT EXISTS "
                "(SELECT FROM conversations WHERE id::text = c.thread_id)"
            )
        )
    for thread_id in threads.all():
        await checkpointer.adelete_thread(thread_id)
