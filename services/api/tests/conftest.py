import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from docchat_api.main import create_app
from docchat_api.resources import Resources
from docchat_api.settings import ApiSettings
from docchat_core.auth import TokenVerifier
from httpx import ASGITransport, AsyncClient

ISSUER = "https://identity.example/realms/test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

type MakeToken = Callable[..., str]


def make_token(**claims: Any) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": ["docchat-api"],
        "sub": "user-1",
        "iat": now,
        "exp": now + 300,
        "realm_access": {"roles": ["user"]},
        **claims,
    }
    return jwt.encode(payload, KEY, "RS256", {"kid": "one"})


def serve_keys(request: httpx.Request) -> httpx.Response:
    key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    return httpx.Response(200, json={"keys": [{**key, "kid": "one", "alg": "RS256"}]})


@pytest.fixture
def keys() -> list[Callable[[httpx.Request], httpx.Response]]:
    """The handler that serves the identity provider's keys; tests may replace it."""
    return [serve_keys]


@pytest.fixture
async def client(
    keys: list[Callable[[httpx.Request], httpx.Response]],
) -> AsyncIterator[AsyncClient]:
    settings = ApiSettings(
        database_url="postgresql+psycopg://unused:unused@127.0.0.1:1/unused",
        redis_url="redis://127.0.0.1:1/0",
        storage_url="http://127.0.0.1:1",
        auth_issuer=ISSUER,
        auth_jwks_url="https://identity.example/keys",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        resources: Resources = app.state.resources
        transport = httpx.MockTransport(lambda request: keys[0](request))
        app.state.resources = replace(
            resources, verifier=TokenVerifier(settings, settings.auth_audience, transport)
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http
