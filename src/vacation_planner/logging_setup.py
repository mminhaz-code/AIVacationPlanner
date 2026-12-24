"""Centralized file logging for all API calls, LLM exchanges, and exceptions."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_CONFIGURED = False


def setup_logging(log_path: Path, level: int = logging.INFO) -> Path:
    """Configure rotating file logging under cache/planner.log (idempotent)."""
    global _CONFIGURED
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root_logger = logging.getLogger("vacation_planner")
    root_logger.setLevel(logging.DEBUG)

    if not _CONFIGURED:
        handler = RotatingFileHandler(
            filename=str(log_path),
            maxBytes=5 * 1024 * 1024,  # 5 MB per file
            backupCount=3,
            encoding="utf-8",
        )
        handler.setLevel(logging.DEBUG)
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)
        root_logger.propagate = False
        _CONFIGURED = True

    return log_path
