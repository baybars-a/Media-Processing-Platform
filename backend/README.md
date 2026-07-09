# backend

One Python package, two deployables (API image, worker image) — see ADR-0001.

| Package | Responsibility | Boundary rules |
|---|---|---|
| `api/` | HTTP layer only: routers (`v1/`), dependency wiring, middleware, exception handlers | Translates HTTP ⇄ service calls. No business logic, no direct ORM queries, never imports `worker/` |
| `core/` | Configuration (pydantic-settings), structured logging setup, security primitives (hashing, JWT) | Imports nothing from other packages — the bottom of the dependency graph |
| `db/` | Engine/session management, Alembic migrations | Owns how we connect, not what we store |
| `models/` | SQLAlchemy ORM models — the schema in code | No behaviour beyond the state-machine transition guards |
| `schemas/` | Pydantic DTOs for requests/responses | API contract only; never leaked into services' internals as storage types |
| `services/` | Business logic: upload brokering, job orchestration, state transitions | Framework-free (no FastAPI, no Celery imports except enqueue seam); unit-testable without I/O |
| `storage/` | Object-storage client (MinIO/S3): presigning, key conventions | The only place boto3 appears |
| `worker/` | Celery app + task defs (`tasks/`) and media/ML implementations (`processors/`) | Tasks are thin: load state → call processor → transition state. Processors know nothing about Celery |

Dependency direction: `api → services → models/storage/core` and
`worker → services/processors → models/storage/core`. Nothing imports upward.

`tests/unit` runs with zero I/O; `tests/integration` runs against real
Postgres/Redis/MinIO (testcontainers). Populated from Milestone 2.
