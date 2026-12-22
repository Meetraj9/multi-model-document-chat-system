from dataclasses import dataclass

from docchat_core.auth import TokenVerifier
from docchat_core.database import SessionFactory
from docchat_core.events import AnswerEvents, IngestionEvents
from docchat_core.index import ChunkIndex
from docchat_core.storage import FileStorage
from taskiq_redis import RedisStreamBroker

from docchat_api.ai import AiClient
from docchat_api.settings import ApiSettings


@dataclass(frozen=True)
class Resources:
    settings: ApiSettings
    sessions: SessionFactory
    storage: FileStorage
    broker: RedisStreamBroker
    events: IngestionEvents
    index: ChunkIndex
    answers: AnswerEvents
    ai: AiClient
    verifier: TokenVerifier
