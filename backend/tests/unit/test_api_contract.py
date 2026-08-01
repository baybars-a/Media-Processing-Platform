"""The HTTP contract clients actually code against: the error envelope, the
status mapping, and the OpenAPI document that advertises both."""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from media_platform.api.errors import register_error_handlers
from media_platform.schemas.common import ERROR_RESPONSES
from media_platform.services.exceptions import (
    DomainError,
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    InvalidCursorError,
    InvalidStateError,
    NotFoundError,
    NotOwnerError,
    TooManyActiveJobsError,
    UploadValidationError,
)


@pytest.fixture
def client() -> TestClient:
    """A minimal app carrying only the error wiring — the mapping under test is
    a property of api.errors, not of any particular route."""
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom", responses=ERROR_RESPONSES)
    def boom(code: str) -> dict[str, str]:
        raise _ERRORS[code]("something went wrong")

    return TestClient(app, raise_server_exceptions=False)


_ERRORS: dict[str, type[DomainError]] = {
    "not_found": NotFoundError,
    "forbidden": NotOwnerError,
    "invalid_state": InvalidStateError,
    "upload_invalid": UploadValidationError,
    "invalid_cursor": InvalidCursorError,
    "email_already_registered": EmailAlreadyRegisteredError,
    "too_many_active_jobs": TooManyActiveJobsError,
    "invalid_credentials": InvalidCredentialsError,
}


@pytest.mark.parametrize(
    ("code", "expected_status"),
    [
        ("not_found", 404),
        ("forbidden", 403),
        ("invalid_state", 409),
        ("upload_invalid", 422),
        ("invalid_cursor", 422),
        ("email_already_registered", 409),
        ("too_many_active_jobs", 429),
        ("invalid_credentials", 401),
    ],
)
def test_each_domain_error_maps_to_its_status_and_envelope(
    client: TestClient, code: str, expected_status: int
) -> None:
    response = client.get("/boom", params={"code": code})

    assert response.status_code == expected_status
    assert response.json() == {"error": {"code": code, "message": "something went wrong"}}


def test_a_malformed_cursor_is_not_reported_as_an_upload_problem() -> None:
    """Regression: paging failures used to surface as `upload_invalid`, telling
    a client its upload was bad when it had merely passed a stale cursor."""
    assert InvalidCursorError.code == "invalid_cursor"
    assert not issubclass(InvalidCursorError, UploadValidationError)


def test_unmapped_domain_errors_fail_closed_as_500(client: TestClient) -> None:
    """A newly added DomainError with no status mapping must not silently
    inherit a 2xx or leak a stack trace — it degrades to a 500 in the envelope,
    and api.errors logs it so the gap is discoverable."""

    class UnmappedError(DomainError):
        code = "brand_new"

    app = FastAPI()
    register_error_handlers(app)

    @app.get("/unmapped")
    def unmapped() -> dict[str, str]:
        raise UnmappedError("no mapping yet")

    with TestClient(app, raise_server_exceptions=False) as unmapped_client:
        response = unmapped_client.get("/unmapped")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "brand_new"


def test_request_validation_errors_use_the_same_envelope(client: TestClient) -> None:
    """FastAPI's own validation failures must not escape in `{"detail": ...}`
    shape — one envelope, or clients need two parsers."""
    response = client.get("/boom")  # required query param `code` missing

    assert response.status_code == 422
    body: dict[str, Any] = response.json()
    assert body["error"]["code"] == "validation_error"
    assert "code" in body["error"]["message"]


def test_openapi_advertises_the_error_envelope_on_v1_routes() -> None:
    """The spec is documented as the canonical client reference, so it has to
    describe the body this API really returns."""
    from media_platform.api.main import app

    schema = app.openapi()
    login = schema["paths"]["/v1/auth/login"]["post"]["responses"]

    assert "4XX" in login
    ref = login["4XX"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/ErrorResponse")

    envelope = schema["components"]["schemas"]["ErrorResponse"]["properties"]
    assert set(envelope) == {"error"}
