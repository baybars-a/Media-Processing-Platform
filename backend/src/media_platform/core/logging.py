"""Structured logging: JSON in containers, key-value console in dev.

Context (request_id, job_id, task_id, video_id) is bound via
structlog.contextvars at the edges (API middleware, worker task runner) so
every log line in between carries it automatically.
"""

import logging
import sys

import structlog


def configure_logging(*, json_output: bool, level: int = logging.INFO) -> None:
    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()
    )

    # Imported here rather than at module scope: core.tracing imports
    # core.config, which imports nothing from here, but keeping the edge lazy
    # means logging stays usable during early startup before settings exist.
    from media_platform.core.tracing import add_trace_context

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            # Stamps trace_id/span_id when a span is active. This is the join
            # between logs and traces: an error line names the trace it
            # belongs to, so "this job failed" leads straight to the waterfall
            # showing what it was doing. No-op when tracing is disabled.
            add_trace_context,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Route stdlib logging (uvicorn, celery, sqlalchemy) to stdout at the same level.
    logging.basicConfig(stream=sys.stdout, level=level, format="%(name)s %(levelname)s %(message)s")


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)  # type: ignore[no-any-return]
