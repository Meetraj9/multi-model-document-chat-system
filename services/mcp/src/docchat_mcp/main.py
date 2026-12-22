from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from docchat_core.auth import AuthUnavailableError, TokenVerifier
from docchat_core.database import create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.index import ChunkIndex
from docchat_core.storage import FileStorage
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from docchat_mcp.library import Library
from docchat_mcp.server import build_server
from docchat_mcp.settings import McpSettings


def create_app(settings: McpSettings | None = None, library: Library | None = None) -> Starlette:
    settings = settings or McpSettings()
    closing: list[Callable[[], Awaitable[None]]] = []
    if library is None:
        engine = create_engine(settings.database_url)
        storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
        embedder = EmbeddingClient(settings.embedding_url, settings.embedding_timeout_seconds)
        index = ChunkIndex.connect(settings, embedder)
        library = Library(create_session_factory(engine), storage, index)
        closing += [storage.close, index.close, embedder.close, engine.dispose]
    verifier = TokenVerifier(settings, settings.auth_audience)
    closing.insert(0, verifier.close)
    server = build_server(settings, library, verifier)
    # Each request stands alone, so any replica can serve it.
    tools = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=settings.allowed_hosts, allowed_origins=[]
        ),
    )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with server.session_manager.run():
            yield
        for close in closing:
            await close()

    async def live(request: Request) -> JSONResponse:
        return JSONResponse({"live": True})

    # Tokens are checked in middleware, where only the server error handler sees exceptions.
    async def server_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, AuthUnavailableError):
            return JSONResponse(
                {"error": "temporarily_unavailable", "error_description": str(error)},
                status_code=503,
            )
        return JSONResponse({"error": "server_error"}, status_code=500)

    tools.add_exception_handler(Exception, server_error)
    return Starlette(routes=[Route("/health/live", live), Mount("/", app=tools)], lifespan=lifespan)
