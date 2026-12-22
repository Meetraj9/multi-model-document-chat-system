"""Real users in the identity provider, for tests: each is a client with its own service account."""

import base64
import json
from dataclasses import dataclass, field
from uuid import uuid4

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdentitySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    keycloak_url: str = "http://localhost:58080"
    keycloak_realm: str = "docchat"
    keycloak_admin_password: SecretStr
    auth_client_secret: SecretStr


@dataclass(frozen=True)
class SignedInUser:
    subject: str
    token: str
    client_id: str
    secret: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class Identity:
    settings: IdentitySettings = field(default_factory=IdentitySettings)
    _clients: list[str] = field(default_factory=list)

    @property
    def realm_url(self) -> str:
        return f"{self.settings.keycloak_url}/realms/{self.settings.keycloak_realm}"

    @property
    def token_url(self) -> str:
        return f"{self.realm_url}/protocol/openid-connect/token"

    async def new_user(
        self, *, roles: tuple[str, ...] = (), token_seconds: int | None = None
    ) -> SignedInUser:
        """A user with the default role, and the given realm roles besides."""
        client_id, secret = f"test-{uuid4().hex[:12]}", uuid4().hex
        async with self._admin() as admin:
            response = await admin.post(
                "/clients",
                json={
                    "clientId": client_id,
                    "secret": secret,
                    "publicClient": False,
                    "serviceAccountsEnabled": True,
                    "standardFlowEnabled": False,
                    "defaultClientScopes": ["basic", "roles", "docchat-api"],
                    "attributes": (
                        {"access.token.lifespan": str(token_seconds)} if token_seconds else {}
                    ),
                },
            )
            response.raise_for_status()
            self._clients.append(response.headers["Location"].rsplit("/", 1)[1])
            internal_id = self._clients[-1]
            account = (await admin.get(f"/clients/{internal_id}/service-account-user")).json()
            if roles:
                granted = [(await admin.get(f"/roles/{role}")).json() for role in roles]
                response = await admin.post(
                    f"/users/{account['id']}/role-mappings/realm", json=granted
                )
                response.raise_for_status()
        token = await self.client_token(client_id, secret)
        return SignedInUser(subject=account["id"], token=token, client_id=client_id, secret=secret)

    async def client_token(self, client_id: str, secret: str, **form: str) -> str:
        async with httpx.AsyncClient(timeout=10) as http:
            response = await http.post(
                self.token_url,
                auth=(client_id, secret),
                data={"grant_type": "client_credentials", **form},
            )
            response.raise_for_status()
            token: str = response.json()["access_token"]
            return token

    async def exchange(self, token: str, scope: str = "documents:read") -> str:
        """What the AI service does: a token for the MCP server, for the same user."""
        async with httpx.AsyncClient(timeout=10) as http:
            response = await http.post(
                self.token_url,
                auth=("docchat-ai", self.settings.auth_client_secret.get_secret_value()),
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                    "subject_token": token,
                    "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
                    "scope": scope,
                },
            )
            response.raise_for_status()
            exchanged: str = response.json()["access_token"]
            return exchanged

    async def remove_all(self) -> None:
        async with self._admin() as admin:
            for internal_id in self._clients:
                await admin.delete(f"/clients/{internal_id}")
        self._clients.clear()

    def _admin(self) -> "_AdminClient":
        return _AdminClient(self.settings)


class _AdminClient:
    def __init__(self, settings: IdentitySettings) -> None:
        self._settings = settings
        self._http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> httpx.AsyncClient:
        settings = self._settings
        async with httpx.AsyncClient(timeout=10) as http:
            response = await http.post(
                f"{settings.keycloak_url}/realms/master/protocol/openid-connect/token",
                data={
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": "admin",
                    "password": settings.keycloak_admin_password.get_secret_value(),
                },
            )
            response.raise_for_status()
        self._http = httpx.AsyncClient(
            base_url=f"{settings.keycloak_url}/admin/realms/{settings.keycloak_realm}",
            headers={"Authorization": f"Bearer {response.json()['access_token']}"},
            timeout=10,
        )
        return self._http

    async def __aexit__(self, *_: object) -> None:
        if self._http is not None:
            await self._http.aclose()


def claims(token: str) -> dict[str, object]:
    """The claims of a token, unverified, to inspect what the identity provider issued."""
    payload = token.split(".")[1]
    padded = payload + "=" * (-len(payload) % 4)
    decoded: dict[str, object] = json.loads(base64.urlsafe_b64decode(padded))
    return decoded
