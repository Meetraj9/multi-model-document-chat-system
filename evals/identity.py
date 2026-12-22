"""Signs the evaluation runner in as its own service account, renewing the token as it runs."""

import threading
import time
from collections.abc import Generator

import httpx
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdentitySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    token_url: str = Field(
        default="http://localhost:58080/realms/docchat/protocol/openid-connect/token",
        validation_alias=AliasChoices("AUTH_TOKEN_URL"),
    )
    client_id: str = "docchat-evaluation"
    client_secret: SecretStr = Field(validation_alias=AliasChoices("KEYCLOAK_EVALUATION_SECRET"))
    # The API refuses a question whose token would expire before the answer, so renew before.
    renew_before_seconds: float = 400


class ClientCredentials(httpx.Auth):
    def __init__(self, settings: IdentitySettings | None = None) -> None:
        self._settings = settings or IdentitySettings()
        self._token = ""
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def sync_auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self._current()}"
        yield request

    def _current(self) -> str:
        with self._lock:
            if self._expires_at - time.time() < self._settings.renew_before_seconds:
                settings = self._settings
                response = httpx.post(
                    settings.token_url,
                    auth=(settings.client_id, settings.client_secret.get_secret_value()),
                    data={"grant_type": "client_credentials"},
                    timeout=30,
                )
                response.raise_for_status()
                body = response.json()
                self._token = body["access_token"]
                self._expires_at = time.time() + body["expires_in"]
            return self._token
