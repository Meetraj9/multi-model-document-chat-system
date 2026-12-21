import asyncio
import logging
from collections.abc import Awaitable

from fastapi import APIRouter, Response, status
from redis.asyncio import Redis
from sqlalchemy import text

from docchat_api.dependencies import ResourcesDep
from docchat_api.resources import Resources
from docchat_api.schemas import ReadinessResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])


async def _check_database(resources: Resources) -> None:
    async with resources.sessions() as session:
        await session.execute(text("SELECT 1"))


async def _check_queue(resources: Resources) -> None:
    async with Redis(connection_pool=resources.broker.connection_pool) as redis:
        await redis.ping()


async def _passes(name: str, check: Awaitable[None], timeout_seconds: float) -> bool:
    try:
        async with asyncio.timeout(timeout_seconds):
            await check
    except Exception:
        logger.exception("Readiness check failed: %s", name)
        return False
    return True


@router.get("/live", status_code=status.HTTP_204_NO_CONTENT)
async def live() -> None:
    return None


@router.get("/ready", responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}})
async def ready(resources: ResourcesDep, response: Response) -> ReadinessResponse:
    checks = {
        "database": _check_database(resources),
        "queue": _check_queue(resources),
        "storage": resources.storage.check(),
    }
    timeout_seconds = resources.settings.readiness_timeout_seconds
    results = await asyncio.gather(
        *(_passes(name, check, timeout_seconds) for name, check in checks.items())
    )
    outcome = ReadinessResponse(ready=all(results), checks=dict(zip(checks, results, strict=True)))
    if not outcome.ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return outcome
