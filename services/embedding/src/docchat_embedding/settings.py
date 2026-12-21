from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class EmbeddingSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="EMBEDDING_", extra="ignore", protected_namespaces=()
    )

    # An ONNX export whose first output token is the text's embedding.
    model_repository: str = "Xenova/bge-m3"
    model_revision: str = "4de13258303883538bd53b696b452bf8099f0858"
    model_file: str = "onnx/model_quantized.onnx"
    model_dir: Path = Path("data/embedding")
    dimensions: int = 1024

    max_tokens: int = 2048
    threads: int = 4
    max_concurrent_requests: int = 2
