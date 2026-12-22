from docchat_core.auth import TokenSettings
from docchat_core.settings import CoreSettings
from pydantic import Field


class McpSettings(CoreSettings, TokenSettings):
    # The address clients use for this server. Tokens must name auth_audience.
    public_url: str = "http://localhost:58003/mcp"
    auth_audience: str = "docchat-mcp"
    # Host names that requests may be sent to, which guards against DNS rebinding.
    allowed_hosts: list[str] = Field(
        default_factory=lambda: ["localhost:*", "127.0.0.1:*", "mcp:*"]
    )

    documents_scope: str = "documents:read"
    usage_scope: str = "usage:read"
    admin_role: str = "admin"

    search_max_results: int = 20
    query_max_tables: int = 8
    query_max_rows: int = 200
    query_timeout_seconds: float = 10
    query_memory_limit: str = "128MB"
    max_concurrent_queries: int = 8
    usage_max_hours: int = 24 * 90
