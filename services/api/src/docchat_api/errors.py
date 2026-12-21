from fastapi import HTTPException

from docchat_api.schemas import ErrorDetail


def api_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code, ErrorDetail(code=code, message=message).model_dump())
