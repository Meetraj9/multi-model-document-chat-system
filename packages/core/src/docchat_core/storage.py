import asyncio
import os
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import httpx
from pydantic import BaseModel, Field

from docchat_core.http import CONNECTION_LIMITS

CHUNK_BYTES = 1024 * 1024


class StorageError(Exception):
    pass


async def _read_chunks(body: BinaryIO) -> AsyncIterator[bytes]:
    while chunk := await asyncio.to_thread(body.read, CHUNK_BYTES):
        yield chunk


class Folder(BaseModel):
    path: PurePosixPath = Field(alias="FullPath")
    created_at: datetime = Field(alias="Crtime")


class FileStorage:
    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_seconds, limits=CONNECTION_LIMITS
        )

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
        with destination.open("wb") as file:
            async for chunk in self.stream(key):
                await asyncio.to_thread(file.write, chunk)

    async def stream(self, key: str) -> AsyncIterator[bytes]:
        try:
            async with self._client.stream("GET", key) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(CHUNK_BYTES):
                    yield chunk
        except httpx.HTTPError as error:
            raise StorageError(f"Could not read {key}") from error

    async def delete_folder(self, key: str) -> None:
        try:
            response = await self._client.delete(key, params={"recursive": "true"})
            if response.status_code != httpx.codes.NOT_FOUND:
                response.raise_for_status()
        except httpx.HTTPError as error:
            raise StorageError(f"Could not delete {key}") from error

    async def list_folders(self, key: str, *, after: str, limit: int) -> list[Folder]:
        try:
            response = await self._client.get(
                f"{key}/",
                params={"limit": limit, "lastFileName": after},
                headers={"Accept": "application/json"},
            )
            if response.status_code == httpx.codes.NOT_FOUND:
                return []
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise StorageError(f"Could not list {key}") from error
        return [Folder.model_validate(entry) for entry in response.json()["Entries"] or []]

    async def check(self) -> None:
        response = await self._client.get("/healthz")
        response.raise_for_status()

    async def close(self) -> None:
        await self._client.aclose()
