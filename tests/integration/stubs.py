import math
import re
from dataclasses import dataclass, field
from uuid import uuid4
from zlib import crc32

from docchat_core.embedding import EmbeddingError, EmbeddingsResponse, ModelInfo

DIMENSIONS = 256


@dataclass
class StubEmbedder:
    """Texts that share words get similar vectors."""

    model: str = field(default_factory=lambda: f"test-{uuid4().hex}")
    embedded: list[str] = field(default_factory=list)
    is_down: bool = False

    async def model_info(self) -> ModelInfo:
        self._check()
        return ModelInfo(model=self.model, dimensions=DIMENSIONS)

    async def embed(self, texts: list[str]) -> EmbeddingsResponse:
        self._check()
        self.embedded += texts
        return EmbeddingsResponse(
            model=self.model, dimensions=DIMENSIONS, vectors=[_vector(text) for text in texts]
        )

    async def count_tokens(self, texts: list[str]) -> list[int]:
        self._check()
        return [len(text.split()) for text in texts]

    def _check(self) -> None:
        if self.is_down:
            raise EmbeddingError("down")


def _vector(text: str) -> list[float]:
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"\w+", text.lower()):
        vector[crc32(word.encode()) % DIMENSIONS] += 1
    length = math.hypot(*vector) or 1
    return [value / length for value in vector]
