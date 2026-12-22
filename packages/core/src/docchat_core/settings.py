from pydantic import PostgresDsn, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class CoreSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: PostgresDsn
    redis_url: RedisDsn
    queue_max_length: int = 10_000

    storage_url: str
    storage_timeout_seconds: float = 30

    qdrant_url: str
    qdrant_timeout_seconds: int = 30
    # Passages taken from each of the two searches before they are merged.
    search_candidates: int = 50
    # Weight of the keyword search against 1 for the search by meaning.
    search_keyword_weight: float = 0.5

    embedding_url: str
    # A batch of long passages can take a while on a busy CPU.
    embedding_timeout_seconds: float = 180

    # US dollars for one million tokens of the provider's model.
    model_input_price: float = 0.10
    model_cached_input_price: float = 0.01
    model_output_price: float = 0.50

    # Traces are written only if an address is set.
    mlflow_tracking_uri: str | None = None
    mlflow_experiment: str = "docchat"
