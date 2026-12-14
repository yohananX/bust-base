"""Logging helpers shared by the Django settings.

The application emits one JSON object per line so log shippers can parse
records without guessing at quoting. ``logging.Formatter`` format strings
cannot escape embedded quotes or newlines, which is why this needs a real
formatter rather than a ``'{"msg": "%(message)s"}'`` pattern.
"""

import json
import logging


class JsonFormatter(logging.Formatter):
    """Render a log record as a single-line JSON object."""

    def format(self, record):
        payload = {
            "time": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)
