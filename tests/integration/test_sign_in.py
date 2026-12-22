"""Sign-in failures at the MCP server and in the AI service, with tokens from the identity
provider itself. The API's own checks are in the API's unit tests and in test_api."""

import asyncio
from typing import Any

import httpx
import pytest
from docchat_ai.settings import AiSettings
from docchat_ai.tools import SignInExpiredError, ToolCallError, ToolsConnector
from docchat_core.auth import AuthUnavailableError
from docchat_core.settings import CoreSettings
from docchat_mcp.usage import UsageReport

from .conftest import StartMcp
from .identity import Identity

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ACCEPT = {"Accept": "application/json, text/event-stream"}


async def post(url: str, token: str | None = None) -> httpx.Response:
    headers = {**ACCEPT, **({"Authorization": f"Bearer {token}"} if token else {})}
    async with httpx.AsyncClient(timeout=10) as http:
        return await http.post(url, json=LIST_TOOLS, headers=headers)


def connector(
    settings: CoreSettings, identity: Identity, mcp_url: str, **changes: Any
) -> ToolsConnector:
    values = {**settings.model_dump(), "mcp_url": mcp_url, "auth_token_url": identity.token_url}
    return ToolsConnector(AiSettings(**{**values, **changes}))


async def test_mcp_asks_for_a_token_and_says_where_to_get_one(start_mcp: StartMcp) -> None:
    response = await post(await start_mcp())
    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert "resource_metadata=" in response.headers["WWW-Authenticate"]


async def test_mcp_refuses_a_token_issued_for_another_service(
    start_mcp: StartMcp, identity: Identity
) -> None:
    user = await identity.new_user()
    response = await post(await start_mcp(), user.token)
    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert (await post(await start_mcp(), await identity.exchange(user.token))).is_success


async def test_mcp_refuses_an_expired_token(start_mcp: StartMcp, identity: Identity) -> None:
    url = await start_mcp(auth_leeway_seconds=0)
    user = await identity.new_user(token_seconds=2)
    token = await identity.exchange(user.token)
    assert (await post(url, token)).is_success
    await asyncio.sleep(3)
    assert (await post(url, token)).status_code == httpx.codes.UNAUTHORIZED


async def test_mcp_cannot_check_tokens_while_the_identity_provider_is_down(
    start_mcp: StartMcp, identity: Identity
) -> None:
    url = await start_mcp(auth_jwks_url="http://127.0.0.1:9/certs")
    token = await identity.exchange((await identity.new_user()).token)
    response = await post(url, token)
    assert response.status_code == httpx.codes.SERVICE_UNAVAILABLE


async def test_each_tool_needs_its_scope(
    settings: CoreSettings, start_mcp: StartMcp, identity: Identity
) -> None:
    user = await identity.new_user()
    tools = connector(settings, identity, await start_mcp(), mcp_scopes=[])
    async with tools.connect(await tools.exchange(user.token, user.subject)) as library:
        with pytest.raises(ToolCallError, match="documents:read"):
            await library.list_documents()


async def test_only_administrators_get_usage_figures(
    settings: CoreSettings, start_mcp: StartMcp, identity: Identity
) -> None:
    url = await start_mcp()
    tools = connector(settings, identity, url, mcp_scopes=["documents:read", "usage:read"])
    for user, allowed in (
        (await identity.new_user(), False),
        (await identity.new_user(roles=("admin",)), True),
    ):
        async with tools.connect(await tools.exchange(user.token, user.subject)) as library:
            call = library._call("usage_report", {"hours": 1}, UsageReport)
            if allowed:
                assert (await call).questions.asked >= 0
            else:
                with pytest.raises(ToolCallError, match=r"usage:read"):
                    await call


async def test_a_token_that_expires_before_the_answer_is_not_used(
    settings: CoreSettings, start_mcp: StartMcp, identity: Identity
) -> None:
    user = await identity.new_user(token_seconds=60)
    tools = connector(settings, identity, await start_mcp())
    with pytest.raises(SignInExpiredError):
        await tools.exchange(user.token, user.subject)


async def test_a_token_is_only_used_for_its_own_user(
    settings: CoreSettings, start_mcp: StartMcp, identity: Identity
) -> None:
    user, other = await identity.new_user(), await identity.new_user()
    tools = connector(settings, identity, await start_mcp())
    with pytest.raises(SignInExpiredError):
        await tools.exchange(user.token, other.subject)


async def test_no_answer_starts_while_the_identity_provider_is_down(
    settings: CoreSettings, start_mcp: StartMcp, identity: Identity
) -> None:
    user = await identity.new_user()
    tools = connector(
        settings,
        identity,
        await start_mcp(),
        auth_token_url="http://127.0.0.1:9/token",  # noqa: S106
    )
    with pytest.raises(AuthUnavailableError):
        await tools.exchange(user.token, user.subject)
