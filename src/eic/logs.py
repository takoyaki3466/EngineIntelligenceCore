"""Logging setup (``.eic/logs/eic.log``) and query_logs recording."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from eic.config import eic_dir

LOGGER_NAME = "eic"


def get_logger() -> logging.Logger:
    """Return the package logger."""
    return logging.getLogger(LOGGER_NAME)


def setup_logging(root: Path | None, verbose: bool = False) -> None:
    """Send warnings to stderr and, when ``root`` has ``.eic/logs``, everything to eic.log."""
    logger = get_logger()
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    err = logging.StreamHandler()
    err.setLevel(logging.DEBUG if verbose else logging.WARNING)
    err.setFormatter(logging.Formatter("eic: %(levelname)s: %(message)s"))
    logger.addHandler(err)
    if root is not None:
        log_dir = eic_dir(root) / "logs"
        if log_dir.is_dir():
            fh = logging.handlers.RotatingFileHandler(
                log_dir / "eic.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            fh.setLevel(logging.INFO)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(fh)


def close_logging() -> None:
    """Close file handlers (needed on Windows before deleting the folder)."""
    logger = get_logger()
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
