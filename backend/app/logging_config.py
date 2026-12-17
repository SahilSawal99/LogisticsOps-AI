"""
Structured logging with a request ID on every line.

The problem this solves: a complaint that goes wrong produces log lines from
the ingest layer, the classifier, the LLM client and the API, interleaved with
every other request in flight. Without a correlation ID you cannot tell which
lines belong to which complaint, so "what happened to ticket C101732 at 14:02"
is answered by reading timestamps and guessing.

Every line now carries `request_id`, taken from the inbound `X-Request-ID`
header when a load balancer or the caller supplies one, and generated when
they do not. The same value goes back on the response header, is recorded on
the audit event for a decision, and is returned in the body of a 500 — so a
customer-facing error message and the stack trace behind it can be tied
together by one string.

Two formats:

  text  the default, for a terminal. Human-readable, request ID inline.
  json  one object per line, for a log collector that will index the fields.
        Set LOG_FORMAT=json in anything that ships its logs somewhere.

The context variable is the mechanism. `contextvars` is the one that survives
`await`: a thread-local would be wrong here, because asyncio runs many
requests on one thread.
"""

from __future__ import annotations

import json
import logging
import sys
import uuid
from contextvars import ContextVar
from typing import Any

# Set per request by the middleware; read by the filter below. The default
# matters: plenty of logging happens at startup, outside any request.
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

# Attributes `logging` puts on every record. Anything not in here was added by
# the caller and belongs in the JSON output as a field of its own.
_RESERVED = frozenset(
    """args asctime created exc_info exc_text filename funcName levelname
    levelno lineno module msecs message msg name pathname process
    processName relativeCreated stack_info thread threadName taskName
    request_id""".split()
)


def new_request_id() -> str:
    """A short, readable correlation ID. Not a secret, so 16 hex chars is plenty."""
    return uuid.uuid4().hex[:16]


class RequestIdFilter(logging.Filter):
    """Attach the current request's ID to every record that passes through."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", "-"),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        # Anything passed as `logger.info("...", extra={"ticket_id": ...})`.
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value

        return json.dumps(payload, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """Readable in a terminal, with the request ID where the eye can find it."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)-8s [%(request_id)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )


def configure_logging(level: str = "INFO", fmt: str = "text") -> None:
    """
    Install the handler on the root logger.

    Existing handlers are removed rather than added to: uvicorn installs its
    own, and leaving them in place prints every line twice, once with a request
    ID and once without.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt.lower() == "json" else TextFormatter())
    handler.addFilter(RequestIdFilter())

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())

    # uvicorn's own loggers propagate to root, so they pick up the same format
    # and the same request ID instead of printing in their own style.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True

    # The access line is emitted by the middleware, which knows the request ID
    # and the duration. uvicorn's own is a duplicate without either.
    logging.getLogger("uvicorn.access").disabled = True

    # These are chatty at INFO and say nothing a human needs.
    for noisy in ("httpx", "httpcore", "asyncio", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
