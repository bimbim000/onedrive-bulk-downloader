"""
Logging configuration: the terminal stays concise (important status,
progress, warnings, and errors), while a log file records details such as
retries, token refreshes, and listing progress.

The log file rotates automatically (up to five 20 MB files) so it does not
grow indefinitely during long downloads.
"""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(log_path: str, verbose_console: bool = False) -> logging.Logger:
    log_path = Path(log_path).expanduser()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)  # Handlers apply their own output levels.
    root.handlers.clear()

    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose_console else logging.INFO)
    console.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        log_path, maxBytes=20 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    root.addHandler(file_handler)

    logging.getLogger(__name__).info(f"Logging started. Full log file: {log_path}")
    return root
