from uuid import UUID

import httpx
from docchat_core.http import CONNECTION_LIMITS


class AiUnavailableError(Exception):
    pass


class AiClient:
    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_seconds, limits=CONNECTION_LIMITS
        )

    async def start_run(self, message_id: UUID, user_token: str) -> None:
        """The AI service exchanges the user's token for one that the MCP server accepts."""
        try:
            response = await self._client.post(
                f"/runs/{message_id}", headers={"Authorization": f"Bearer {user_token}"}
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise AiUnavailableError("The AI service did not accept the question") from error

    async def close(self) -> None:
        await self._client.aclose()
