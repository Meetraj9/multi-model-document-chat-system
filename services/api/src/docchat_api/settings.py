from docchat_core.settings import CoreSettings


class ApiSettings(CoreSettings):
    dev_auth_enabled: bool = False
    max_upload_bytes: int = 50 * 1024 * 1024
    readiness_timeout_seconds: float = 3
    event_poll_seconds: float = 10
