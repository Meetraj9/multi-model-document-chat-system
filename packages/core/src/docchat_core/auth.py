"""Verifies access tokens that the identity provider signed, with its published keys."""

import asyncio
import time
from typing import Any

import httpx
import jwt
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict


class TokenSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    auth_issuer: str
    auth_jwks_url: str
    auth_algorithms: list[str] = ["RS256"]
    auth_leeway_seconds: float = 30
    auth_timeout_seconds: float = 5
    # Unknown key ids make the keys be fetched again, at most this often.
    auth_keys_refresh_seconds: float = 30
    # Where the identity provider puts the user's roles, as a path of claim names.
    auth_roles_claim: list[str] = ["realm_access", "roles"]


class InvalidTokenError(Exception):
    """The token is missing, malformed, expired, or not for this service."""


class AuthUnavailableError(Exception):
    """The identity provider's keys cannot be fetched, so no token can be checked."""


class Identity(BaseModel):
    subject: str
    scopes: frozenset[str]
    roles: frozenset[str]
    expires_at: int
    client_id: str | None
    token: str


class TokenVerifier:
    def __init__(
        self,
        settings: TokenSettings,
        audience: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._audience = audience
        self._client = httpx.AsyncClient(timeout=settings.auth_timeout_seconds, transport=transport)
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = -float("inf")
        self._lock = asyncio.Lock()

    async def verify(self, token: str) -> Identity:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise InvalidTokenError("The token cannot be read.") from error
        key = await self._key(header.get("kid"))
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=self._settings.auth_algorithms,
                audience=self._audience,
                issuer=self._settings.auth_issuer,
                leeway=self._settings.auth_leeway_seconds,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError as error:
            raise InvalidTokenError("The token has expired.") from error
        except jwt.InvalidAudienceError as error:
            raise InvalidTokenError("The token was not issued for this service.") from error
        except jwt.PyJWTError as error:
            raise InvalidTokenError(f"The token is not valid: {error}") from error
        return Identity(
            subject=claims["sub"],
            scopes=frozenset(str(claims.get("scope", "")).split()),
            roles=frozenset(self._roles(claims)),
            expires_at=claims["exp"],
            client_id=claims.get("azp"),
            token=token,
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _roles(self, claims: dict[str, Any]) -> list[str]:
        value: Any = claims
        for name in self._settings.auth_roles_claim:
            value = value.get(name) if isinstance(value, dict) else None
        return [role for role in value if isinstance(role, str)] if isinstance(value, list) else []

    async def _key(self, key_id: str | None) -> jwt.PyJWK:
        if key_id is None:
            raise InvalidTokenError("The token names no signing key.")
        if key_id not in self._keys:
            async with self._lock:
                refresh_after = self._fetched_at + self._settings.auth_keys_refresh_seconds
                if key_id not in self._keys and time.monotonic() >= refresh_after:
                    self._keys = await self._fetch_keys()
                    self._fetched_at = time.monotonic()
        key = self._keys.get(key_id)
        if key is None:
            raise InvalidTokenError("The token was signed with an unknown key.")
        return key

    async def _fetch_keys(self) -> dict[str, jwt.PyJWK]:
        try:
            response = await self._client.get(self._settings.auth_jwks_url)
            response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json())
        except (httpx.HTTPError, ValueError, jwt.PyJWTError) as error:
            raise AuthUnavailableError("The identity provider's keys could not be read.") from error
        return {key.key_id: key for key in keys.keys if key.key_id}
