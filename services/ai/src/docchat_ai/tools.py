"""The document tools, called over MCP with a token that the identity provider issued for them."""

import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import jwt
from docchat_core.auth import AuthUnavailableError
from docchat_core.chunks import ChunkKind
from docchat_core.conversations import QueryResult
from docchat_core.library import (
    DocumentList,
    DocumentSummary,
    LocatedPassage,
    PageContent,
    QueryAnswer,
    SearchResults,
    TableContent,
)
from fastmcp.client import Client
from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import BaseModel

from docchat_ai.settings import AiSettings

_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
_ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105


class ToolCallError(Exception):
    """The tool refused the call, for a reason that the model can correct."""


class ToolsUnavailableError(Exception):
    """The MCP server, or a service behind it, cannot be reached."""


class SignInExpiredError(Exception):
    """The user's token can no longer be exchanged, so the question must be asked again."""


@dataclass(frozen=True)
class DocumentTools:
    """The tools of one user, for the duration of one question."""

    tools: dict[str, BaseTool]

    async def list_documents(self) -> list[DocumentSummary]:
        return (await self._call("list_documents", {}, DocumentList)).documents

    async def search(
        self,
        *,
        query: str,
        document_ids: Sequence[UUID] | None,
        kinds: Sequence[ChunkKind] | None,
        limit: int,
    ) -> list[LocatedPassage]:
        arguments = {
            "query": query,
            "document_ids": [str(item) for item in document_ids] if document_ids else None,
            "kinds": list(kinds) if kinds else None,
            "limit": limit,
        }
        return (await self._call("search_documents", arguments, SearchResults)).passages

    async def get_page(self, *, document_id: UUID, page: int) -> PageContent:
        arguments = {"document_id": str(document_id), "page": page}
        return await self._call("get_page", arguments, PageContent)

    async def get_table(self, *, table_id: UUID) -> TableContent:
        return await self._call("get_table", {"table_id": str(table_id)}, TableContent)

    async def query(self, *, tables: dict[str, UUID], sql: str) -> QueryResult:
        arguments = {"tables": {name: str(item) for name, item in tables.items()}, "sql": sql}
        return (await self._call("query_tables", arguments, QueryAnswer)).result

    async def _call[R: BaseModel](self, name: str, arguments: dict[str, Any], output: type[R]) -> R:
        tool = self.tools.get(name)
        if not isinstance(tool, StructuredTool) or tool.coroutine is None:
            raise ToolsUnavailableError(f"The MCP server has no {name} tool")
        try:
            _, artifact = await tool.coroutine(**arguments)
        except ToolException as error:
            # A refusal by the tool has no cause; a failed transport or server error has one.
            if error.__cause__ is not None:
                raise ToolsUnavailableError(str(error)) from error
            raise ToolCallError(str(error)) from error
        if artifact is None:
            raise ToolsUnavailableError(f"The {name} tool returned no structured content")
        return output.model_validate(artifact["structured_content"])


class ToolsConnector:
    def __init__(self, settings: AiSettings) -> None:
        self._settings = settings
        self._identity = httpx.AsyncClient(timeout=settings.auth_timeout_seconds)

    async def exchange(self, user_token: str, owner_id: str) -> str:
        """A token for the MCP server, acting for the same user as the user's own token."""
        settings = self._settings
        try:
            response = await self._identity.post(
                settings.auth_token_url,
                auth=(settings.auth_client_id, settings.auth_client_secret.get_secret_value()),
                data={
                    "grant_type": _EXCHANGE,
                    "subject_token": user_token,
                    "subject_token_type": _ACCESS_TOKEN,
                    "requested_token_type": _ACCESS_TOKEN,
                    **({"scope": " ".join(settings.mcp_scopes)} if settings.mcp_scopes else {}),
                },
            )
        except httpx.HTTPError as error:
            raise AuthUnavailableError("The identity provider cannot be reached") from error
        if response.status_code in (httpx.codes.BAD_REQUEST, httpx.codes.UNAUTHORIZED):
            raise SignInExpiredError(response.text)
        if response.is_error:
            raise AuthUnavailableError(f"Token exchange failed with {response.status_code}")
        token: str = response.json()["access_token"]
        # Issued just now by the identity provider; the MCP server verifies it in full.
        claims = jwt.decode(token, options={"verify_signature": False})
        if claims.get("sub") != owner_id:
            raise SignInExpiredError("The token is not the question owner's")
        # An exchanged token never outlives the user's, and cannot be renewed during the run.
        if claims["exp"] - time.time() < settings.run_timeout.total_seconds():
            raise SignInExpiredError("The token expires before the answer would finish")
        return token

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[DocumentTools]:
        settings = self._settings
        client = Client(settings.mcp_url, auth=token, timeout=settings.mcp_timeout_seconds)
        stack = AsyncExitStack()
        try:
            adapter = await stack.enter_async_context(MCPAdapter(client))
            tools = await adapter.list_tools()
        except Exception as error:
            await stack.aclose()
            raise ToolsUnavailableError("The MCP server cannot be reached") from error
        async with stack:
            yield DocumentTools({tool.name: tool for tool in tools})

    async def close(self) -> None:
        await self._identity.aclose()
