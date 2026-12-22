"""Limits of the model provider's account, shared by every service and replica that calls it."""

import asyncio
import time
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.rate_limiters import BaseRateLimiter
from redis.asyncio import Redis

_MINUTE = 60


class SharedRateLimiter(BaseRateLimiter):
    """Requests and tokens per minute, counted in Redis for all replicas together.

    Tokens are counted once a call has finished, so calls that run at the same time can pass the
    limit a little. The provider's own limit then answers with a time to wait, which is respected.
    """

    def __init__(self, redis: Redis, *, name: str, requests: int, tokens: int) -> None:
        self._redis = redis
        self._name = name
        self._requests = requests
        self._tokens = tokens

    def acquire(self, *, blocking: bool = True) -> bool:
        raise NotImplementedError("Only asynchronous calls are used")

    async def aacquire(self, *, blocking: bool = True) -> bool:
        while True:
            now = time.time()
            window = int(now // _MINUTE)
            async with self._redis.pipeline(transaction=True) as pipeline:
                pipeline.incr(self._key("requests", window))
                pipeline.expire(self._key("requests", window), 2 * _MINUTE)
                pipeline.get(self._key("tokens", window))
                requests, _, tokens = await pipeline.execute()
            if requests <= self._requests and int(tokens or 0) < self._tokens:
                return True
            if not blocking:
                return False
            await asyncio.sleep((window + 1) * _MINUTE - now)

    async def add_tokens(self, count: int) -> None:
        key = self._key("tokens", int(time.time() // _MINUTE))
        async with self._redis.pipeline(transaction=True) as pipeline:
            pipeline.incrby(key, count)
            pipeline.expire(key, 2 * _MINUTE)
            await pipeline.execute()

    def _key(self, kind: str, window: int) -> str:
        return f"limits:{self._name}:{kind}:{window}"


class TokenCounter(AsyncCallbackHandler):
    """Adds up what one question uses, and reports it to the shared limit."""

    def __init__(self, limiter: SharedRateLimiter) -> None:
        self._limiter = limiter
        self.calls = 0
        self.input_tokens = 0
        self.cached_input_tokens = 0
        self.output_tokens = 0

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **_: Any) -> None:
        for generations in response.generations:
            for generation in generations:
                message = generation.message if isinstance(generation, ChatGeneration) else None
                if not isinstance(message, AIMessage) or message.usage_metadata is None:
                    continue
                usage = message.usage_metadata
                self.calls += 1
                self.input_tokens += usage["input_tokens"]
                self.cached_input_tokens += usage.get("input_token_details", {}).get(
                    "cache_read", 0
                )
                self.output_tokens += usage["output_tokens"]
                await self._limiter.add_tokens(usage["total_tokens"])
