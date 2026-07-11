"""Domain exceptions. The API layer maps these to HTTP status codes; services
and workers raise them without knowing HTTP exists."""


class DomainError(Exception):
    code = "domain_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    code = "not_found"


class NotOwnerError(DomainError):
    code = "forbidden"


class InvalidStateError(DomainError):
    """Operation is valid in general but not in the resource's current state (HTTP 409)."""

    code = "invalid_state"


class IllegalTransitionError(InvalidStateError):
    code = "illegal_transition"


class UploadValidationError(DomainError):
    code = "upload_invalid"


class EmailAlreadyRegisteredError(DomainError):
    code = "email_already_registered"


class TooManyActiveJobsError(DomainError):
    """Back-pressure: the caller has hit their active-job cap (HTTP 429)."""

    code = "too_many_active_jobs"


class InvalidCredentialsError(DomainError):
    code = "invalid_credentials"


class TransientTaskError(Exception):
    """A task failure worth retrying (network blip, storage timeout).

    Anything else raised by a processor is treated as permanent — retrying a
    corrupt video three times only wastes worker-minutes.
    """
