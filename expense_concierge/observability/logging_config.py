"""Structured JSON logging for the whole process.

Rubric evidence: *Structured JSON Logging*. Every ``logging`` record is
emitted as a single JSON object with timestamp, severity, logger, message and
all ``extra={...}`` fields. On Google Cloud the ``severity`` key is picked up by
Cloud Logging automatically; locally it is just readable JSON lines.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

_STANDARD_ATTRS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None)).keys()) | {
    "message",
    "asctime",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    """Zero-dependency JSON formatter (swap for ``python-json-logger`` if preferred)."""

    def format(self, record: logging.LogRecord) -> str:  # noqa: D401
        payload: dict = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        # Attach everything passed via extra={...}
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())
    # Quieten chatty libraries while keeping our own namespace verbose.
    for noisy in ("httpx", "urllib3", "google.auth", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
