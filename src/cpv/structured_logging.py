"""Small JSON-lines logging foundation shared by CLI, VLM and app code."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", "log"),
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(settings=None) -> None:
    level = getattr(settings, "CPV_LOG_LEVEL", None) if settings else None
    level = str(level or "INFO").upper()
    logger = logging.getLogger("cpv")
    logger.setLevel(level)
    logger.propagate = False
    handler = next((item for item in logger.handlers if getattr(item, "_cpv_json", False)), None)
    if handler is None:
        handler = logging.StreamHandler(sys.stderr)
        handler._cpv_json = True
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    else:
        handler.setFormatter(JsonFormatter())


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log_event(logger: logging.Logger, event: str, message: str, **fields: Any) -> None:
    if not any(getattr(handler, "_cpv_json", False) for handler in logging.getLogger("cpv").handlers):
        configure_logging()
    level = logging.WARNING if fields.get("error_code") else logging.INFO
    logger.log(level, message, extra={"event": event, "fields": fields})
