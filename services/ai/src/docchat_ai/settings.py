from datetime import timedelta
from typing import Literal

from docchat_core.settings import CoreSettings
from pydantic import Field, SecretStr


class AiSettings(CoreSettings):
    openai_api_key: SecretStr
    model_name: str = "gpt-6-luna"
    model_reasoning_effort: Literal["none", "low", "medium", "high"] = "medium"
    model_timeout_seconds: float = 120
    # The client waits as long as the provider asks for before each new attempt.
    model_max_retries: int = 4
    # US dollars for one million tokens.
    model_input_price: float = 0.10
    model_cached_input_price: float = 0.01
    model_output_price: float = 0.50

    # Shared by every replica, for the whole provider account.
    model_requests_per_minute: int = 300
    model_tokens_per_minute: int = 400_000

    max_model_calls: int = 14
    max_output_tokens: int = 16_000
    max_concurrent_runs: int = 20
    run_timeout: timedelta = timedelta(minutes=5)
    heartbeat_interval: timedelta = timedelta(seconds=2)
    # A run without a heartbeat for this long belonged to a replica that stopped.
    stale_run_after: timedelta = timedelta(seconds=60)

    # Earlier turns are summarised beyond this size.
    history_max_tokens: int = 6_000
    history_kept_messages: int = 6
    checkpoint_connections: int = 10

    # The relevance check sees the documents' first words and the passages that the question finds.
    guard_reasoning_effort: Literal["none", "low", "medium", "high"] = "low"
    guard_max_documents: int = 100
    guard_opening_characters: int = 150
    guard_passages: int = 5
    guard_passage_characters: int = 300

    chart_schema_url: str = "https://vega.github.io/schema/vega-lite/v6.json"
    chart_max_points: int = 500

    search_result_limit: int = 8
    sample_rows: int = 8

    query_max_tables: int = 8

    # The tools run on the MCP server. This service exchanges the user's token for one issued
    # to that server, with these scopes.
    mcp_url: str = "http://localhost:58003/mcp"
    mcp_timeout_seconds: float = 60
    mcp_scopes: list[str] = Field(default_factory=lambda: ["documents:read"])
    auth_token_url: str = "http://localhost:58080/realms/docchat/protocol/openid-connect/token"  # noqa: S105
    auth_client_id: str = "docchat-ai"
    auth_client_secret: SecretStr
    auth_timeout_seconds: float = 10
