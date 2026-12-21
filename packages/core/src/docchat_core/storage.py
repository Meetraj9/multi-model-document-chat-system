import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO

import httpx

CHUNK_BYTES = 1024 * 1024


class StorageError(Exception):
    pass


async def _read_chunks(body: BinaryIO) -> AsyncIterator[bytes]:
    while chunk := await asyncio.to_thread(body.read, CHUNK_BYTES):
        yield chunk


class FileStorage:
    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout_seconds)

    async def upload(self, key: str, body: BinaryIO, content_type: str) -> None:
        size = body.seek(0, os.SEEK_END)
        body.seek(0)
        try:
            response = await self._client.put(
                key,
                content=_read_chunks(body),
                headers={"Content-Type": content_type, "Content-Length": str(size)},
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise StorageError(f"Could not store {key}") from error

    async def download(self, key: str, destination: Path) -> None:
        try:
            async with self._client.stream("GET", key) as response:
                response.raise_for_status()
                with destination.open("wb") as file:
                    async for chunk in response.aiter_bytes(CHUNK_BYTES):
                        await asyncio.to_thread(file.write, chunk)
        except httpx.HTTPError as error:
            raise StorageError(f"Could not read {key}") from error

    async def check(self) -> None:
        response = await self._client.get("/healthz")
        response.raise_for_status()

    async def close(self) -> None:
        await self._client.aclose()
