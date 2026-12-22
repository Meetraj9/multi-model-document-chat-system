from docchat_core.auth import TokenSettings
from docchat_core.settings import CoreSettings


class ApiSettings(CoreSettings, TokenSettings):
    # Tokens must name this audience, and their user must have this role.
    auth_audience: str = "docchat-api"
    auth_user_role: str = "user"
    # A question is answered with the user's token, so it must stay valid this long: the AI
    # service's run timeout and a margin.
    question_token_seconds: float = 330
    max_upload_bytes: int = 50 * 1024 * 1024
    # Cost of the vision model reading one region, shown before any reading has been measured.
    region_cost_estimate_usd: float = 0.001
    # Recent readings whose average cost per region is shown instead, once there are any.
    region_cost_sample_runs: int = 100
    readiness_timeout_seconds: float = 3
    event_poll_seconds: float = 10

    ai_url: str
    ai_timeout_seconds: float = 10
    # Input and output tokens of one user's questions within 24 hours.
    daily_tokens_per_user: int = 2_000_000
    daily_questions_per_user: int = 300
    max_documents_per_user: int = 200
    # Documents of one user that are uploaded but not yet processed.
    max_active_documents_per_user: int = 5
