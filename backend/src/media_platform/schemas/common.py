from typing import Any

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    """Every non-2xx response uses this envelope (see docs/api-design.md).

    This model is both halves of that promise: `api.errors` builds responses
    from it, and `ERROR_RESPONSES` publishes it to OpenAPI. Previously it was
    declared here and used by neither, so the generated spec — advertised as
    the canonical client reference — described FastAPI's default
    `{"detail": ...}` shape that this API never actually returns.
    """

    error: ErrorDetail


# Applied to every route. OpenAPI 3 range codes say "any 4xx/5xx looks like
# this" without forcing each route to enumerate the statuses it might produce,
# which would rot the moment a new domain error is mapped in api/errors.py.
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    "4XX": {"model": ErrorResponse, "description": "Request rejected"},
    "5XX": {"model": ErrorResponse, "description": "Unexpected server error"},
}
