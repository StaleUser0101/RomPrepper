"""Rotating local event logs. Callers supply event labels, without paths or tool output."""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


class DiagnosticHandler(RotatingFileHandler):
    def handleError(self, _record):
        # Full disks and disconnected state directories must not affect processing.
        if not getattr(self, "_reported_failure", False):
            self._reported_failure = True
            print("RomPrepper could not write its diagnostic log.", file=sys.stderr)


def configure_logging(state: Path):
    logger = logging.getLogger("romprepper")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in tuple(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    try:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        handler = DiagnosticHandler(state / "romprepper.log", maxBytes=256 * 1024,
                                      backupCount=2, encoding="utf-8")
    except OSError:
        logger.addHandler(logging.NullHandler())
        print("RomPrepper diagnostic logging is unavailable.", file=sys.stderr)
        return logger
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger
