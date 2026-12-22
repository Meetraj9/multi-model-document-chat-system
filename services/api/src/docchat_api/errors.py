from datetime import datetime

from fastapi import HTTPException

from docchat_api.limits import LimitReachedError
from docchat_api.schemas import ErrorDetail


def api_error(
    status_code: int,
    code: str,
    message: str,
    resets_at: datetime | None = None,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    detail = ErrorDetail(code=code, message=message, resets_at=resets_at)
    return HTTPException(status_code, detail.model_dump(mode="json"), headers)


def limit_error(status_code: int, error: LimitReachedError) -> HTTPException:
    return api_error(status_code, error.code, error.message, error.resets_at)
