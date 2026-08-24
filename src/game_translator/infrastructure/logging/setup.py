from __future__ import annotations

import logging
import logging.handlers
import queue
import re
from dataclasses import dataclass, field
from pathlib import Path

_AUTHORIZATION_PATTERN = re.compile(
    r"(?i)([\"']?authorization[\"']?\s*[:=]\s*)[\s\S]*"
)
_API_KEY_PATTERN = re.compile(
    r"(?i)([\"']?api[_\s-]?key[\"']?\s*[:=]\s*[\"']?)[^\"'\s,;}]+"
)


def _redact_secrets(value: str) -> str:
    # Authorization schemes can contain arbitrary tokens, commas, quoted fields, or
    # folded lines. Once an Authorization label is present, retaining the remainder
    # of that log message is less important than guaranteeing that no credential leaks.
    value = _AUTHORIZATION_PATTERN.sub(r"\1[REDACTED]", value)
    value = _API_KEY_PATTERN.sub(r"\1[REDACTED]", value)
    return value


class SecretRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _redact_secrets(record.getMessage())
        record.args = ()
        if record.exc_info is not None:
            formatter = logging.Formatter()
            record.exc_text = _redact_secrets(formatter.formatException(record.exc_info))
        elif record.exc_text:
            record.exc_text = _redact_secrets(record.exc_text)
        if record.stack_info:
            record.stack_info = _redact_secrets(record.stack_info)
        return True


@dataclass(slots=True)
class LoggingRuntime:
    listener: logging.handlers.QueueListener
    logger: logging.Logger
    queue_handler: logging.Handler
    sinks: tuple[logging.Handler, ...]
    _closed: bool = field(default=False, init=False, repr=False)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.listener.stop()
        finally:
            if self.queue_handler in self.logger.handlers:
                self.logger.removeHandler(self.queue_handler)
            self.queue_handler.close()
            for sink in self.sinks:
                sink.close()


def configure_logging(log_dir: Path, level: str = "INFO") -> LoggingRuntime:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_queue: queue.SimpleQueue[logging.LogRecord] = queue.SimpleQueue()
    queue_handler = logging.handlers.QueueHandler(log_queue)
    queue_handler.addFilter(SecretRedactionFilter())

    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "game-translator.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s")
    )

    logger = logging.getLogger("game_translator")
    logger.disabled = False
    logger.setLevel(level)
    logger.propagate = False
    for existing in tuple(logger.handlers):
        logger.removeHandler(existing)
        existing.close()
    logger.addHandler(queue_handler)

    listener = logging.handlers.QueueListener(log_queue, file_handler, respect_handler_level=True)
    listener.start()
    return LoggingRuntime(
        listener=listener,
        logger=logger,
        queue_handler=queue_handler,
        sinks=(file_handler,),
    )
