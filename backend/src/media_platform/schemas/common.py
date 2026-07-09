from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    """Every non-2xx response uses this envelope (see docs/api-design.md)."""

    error: ErrorDetail
