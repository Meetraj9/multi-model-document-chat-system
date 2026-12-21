"""Fills the collection of the configured embedding model from the stored passages.

To change the model, start a second embedding service with it, run this command against that
service, point the API and workers at it, and run the command once more for what was added since.
"""

import asyncio
import logging

from docchat_core.database import create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.index import ChunkIndex
from docchat_core.storage import FileStorage

from docchat_worker.indexing import DocumentIndexer
from docchat_worker.settings import WorkerSettings

logger = logging.getLogger(__name__)


async def main() -> None:
    settings = WorkerSettings()
    engine = create_engine(settings.database_url)
    storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
    embedder = EmbeddingClient(settings.embedding_url, settings.embedding_timeout_seconds)
    index = ChunkIndex.connect(settings, embedder)
    indexer = DocumentIndexer(settings, create_session_factory(engine), storage, embedder, index)
    count = await indexer.index_stored_chunks()
    logger.info("Indexed %d documents with %s", count, (await embedder.model_info()).model)
    await index.close()
    await embedder.close()
    await storage.close()
    await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
