import time
from collections.abc import Callable

import httpx
import pytest
from httpx import AsyncClient

from .conftest import make_token


async def test_a_request_without_a_token_is_challenged(client: AsyncClient) -> None:
    response = await client.get("/documents")
    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert response.headers["WWW-Authenticate"].startswith("Bearer")
    assert response.json()["detail"]["code"] == "unauthenticated"


@pytest.mark.parametrize(
    "token",
    [
        make_token(exp=int(time.time()) - 120),
        make_token(aud="docchat-mcp"),
        make_token(iss="https://elsewhere.example"),
        "not-a-token",
    ],
    ids=["expired", "wrong audience", "wrong issuer", "malformed"],
)
async def test_a_bad_token_is_refused(client: AsyncClient, token: str) -> None:
    response = await client.get("/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert 'error="invalid_token"' in response.headers["WWW-Authenticate"]


async def test_a_user_without_the_user_role_is_forbidden(client: AsyncClient) -> None:
    token = make_token(realm_access={"roles": ["offline_access"]})
    response = await client.get("/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == httpx.codes.FORBIDDEN


async def test_an_unreachable_identity_provider_is_reported_as_unavailable(
    client: AsyncClient, keys: list[Callable[[httpx.Request], httpx.Response]]
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    keys[0] = down
    response = await client.get("/documents", headers={"Authorization": f"Bearer {make_token()}"})
    assert response.status_code == httpx.codes.SERVICE_UNAVAILABLE
    assert response.json()["detail"]["code"] == "sign_in_unavailable"
