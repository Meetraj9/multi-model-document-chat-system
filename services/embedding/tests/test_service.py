from collections.abc import Iterator

import pytest
from docchat_embedding import main
from docchat_embedding.model import TextTooLongError
from docchat_embedding.settings import EmbeddingSettings
from fastapi.testclient import TestClient


class FakeModel:
    name = "fake"

    def __init__(self, settings: EmbeddingSettings) -> None:
        self._limit = settings.max_tokens

    def count_tokens(self, texts: list[str]) -> list[int]:
        return [len(text.split()) for text in texts]

    def embed(self, texts: list[str]) -> list[list[float]]:
        if max(self.count_tokens(texts)) > self._limit:
            raise TextTooLongError("A text is too long.")
        return [[1.0, 0.0] for _ in texts]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(main, "EmbeddingModel", FakeModel)
    with TestClient(main.create_app(EmbeddingSettings(dimensions=2, max_tokens=3))) as client:
        yield client


def test_vectors_come_with_the_model_that_made_them(client: TestClient) -> None:
    response = client.post("/embeddings", json={"texts": ["a", "b"]})
    assert response.json() == {
        "model": "fake",
        "dimensions": 2,
        "vectors": [[1.0, 0.0], [1.0, 0.0]],
    }
    assert client.get("/model").json() == {"model": "fake", "dimensions": 2}


def test_a_text_above_the_limit_is_refused_instead_of_cut(client: TestClient) -> None:
    response = client.post("/embeddings", json={"texts": ["one two three four"]})
    assert response.status_code == 422


@pytest.mark.parametrize("path", ["/embeddings", "/token-counts"])
def test_an_empty_request_is_refused(client: TestClient, path: str) -> None:
    assert client.post(path, json={"texts": []}).status_code == 422


def test_tokens_are_counted_per_text(client: TestClient) -> None:
    response = client.post("/token-counts", json={"texts": ["one two", ""]})
    assert response.json() == {"counts": [2, 0]}
