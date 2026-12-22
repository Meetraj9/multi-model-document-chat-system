from docchat_core.settings import CoreSettings


class ApiSettings(CoreSettings):
    dev_auth_enabled: bool = False
    max_upload_bytes: int = 50 * 1024 * 1024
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
