"""Rotating file and console logging setup for ClassXP."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from config import LOG_BACKUP_COUNT, LOG_FILE, LOG_MAX_BYTES, LOGS_DIR

_HANDLER_TAG = "_classxp_rotating_file"


def setup_logging(
    log_file: Path | None = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure rotating file logging safely across Streamlit reruns."""
    target_file = Path(log_file) if log_file is not None else LOG_FILE
    target_file.parent.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("classxp")
    logger.setLevel(level)

    resolved_target = str(target_file.resolve())
    for existing in logger.handlers:
        if getattr(existing, _HANDLER_TAG, False) and getattr(existing, "baseFilename", None) == resolved_target:
            return logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        target_file,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    setattr(file_handler, _HANDLER_TAG, True)
    logger.addHandler(file_handler)

    has_stream = any(getattr(h, "_classxp_stream_handler", False) for h in logger.handlers)
    if not has_stream:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        setattr(stream_handler, "_classxp_stream_handler", True)
        logger.addHandler(stream_handler)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a child logger under the configured ClassXP root logger."""
    setup_logging()
    if name:
        return logging.getLogger(f"classxp.{name}")
    return logging.getLogger("classxp")
