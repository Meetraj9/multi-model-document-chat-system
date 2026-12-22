import json
import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from docchat_core.auth import (
    AuthUnavailableError,
    InvalidTokenError,
    TokenSettings,
    TokenVerifier,
)

ISSUER = "https://identity.example/realms/test"
KEYS_URL = "https://identity.example/keys"
AUDIENCE = "docchat-api"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def published_keys() -> dict[str, Any]:
    key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING_KEY.public_key()))
    return {"keys": [{**key, "kid": "one", "alg": "RS256", "use": "sig"}]}


def token(key: rsa.RSAPrivateKey = SIGNING_KEY, kid: str = "one", **claims: Any) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": [AUDIENCE, "other"],
        "sub": "user-1",
        "iat": now,
        "exp": now + 300,
        "azp": "docchat-web",
        "scope": "openid documents:read",
        "realm_access": {"roles": ["user"]},
        **claims,
    }
    return jwt.encode(
        {k: v for k, v in payload.items() if v is not None}, key, "RS256", {"kid": kid}
    )


def verifier(handler: Any = None) -> tuple[TokenVerifier, list[str]]:
    requests: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json=published_keys())

    settings = TokenSettings(auth_issuer=ISSUER, auth_jwks_url=KEYS_URL, auth_leeway_seconds=0)
    return TokenVerifier(settings, AUDIENCE, httpx.MockTransport(handler or serve)), requests


async def test_a_valid_token_gives_its_user_scopes_and_roles() -> None:
    check, requests = verifier()
    identity = await check.verify(token())
    assert (identity.subject, identity.client_id) == ("user-1", "docchat-web")
    assert identity.scopes == {"openid", "documents:read"}
    assert identity.roles == {"user"}
    await check.verify(token())
    assert requests == [KEYS_URL]


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"exp": int(time.time()) - 60}, "expired"),
        ({"aud": "docchat-mcp"}, "not issued for this service"),
        ({"iss": "https://elsewhere.example"}, "not valid"),
        ({"sub": None}, "not valid"),
    ],
)
async def test_a_token_with_wrong_claims_is_refused(claims: dict[str, Any], reason: str) -> None:
    check, _ = verifier()
    with pytest.raises(InvalidTokenError, match=reason):
        await check.verify(token(**claims))


async def test_a_token_signed_with_another_key_is_refused() -> None:
    check, _ = verifier()
    with pytest.raises(InvalidTokenError):
        await check.verify(token(key=OTHER_KEY))
    with pytest.raises(InvalidTokenError, match="unknown key"):
        await check.verify(token(key=OTHER_KEY, kid="two"))


async def test_unknown_keys_are_not_fetched_on_every_request() -> None:
    check, requests = verifier()
    for _ in range(3):
        with pytest.raises(InvalidTokenError):
            await check.verify(token(kid="two"))
    assert len(requests) == 1


async def test_an_unreachable_identity_provider_is_not_a_bad_token() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    check, _ = verifier(down)
    with pytest.raises(AuthUnavailableError):
        await check.verify(token())


async def test_garbage_is_refused() -> None:
    check, _ = verifier()
    with pytest.raises(InvalidTokenError):
        await check.verify("not a token")
