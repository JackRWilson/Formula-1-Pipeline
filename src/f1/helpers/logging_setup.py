"""One place to configure pipeline logging for local runs.

Every module logs through `logging.getLogger(__name__)`. Locally, `main.py` calls
`configure_logging()` to send those records to the terminal and a log file.
Under Airflow, do NOT call it: Airflow attaches its own handlers to the root
logger, so the same `logger.info(...)` calls show up in the task logs unchanged.
"""

import functools
import logging
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

LOG_FORMAT = "[%(levelname)s]: %(message)s"
DEFAULT_LOG_FILE = Path(__file__).resolve().parents[3] / "logs" / "etl.log"

NOISY_LOGGERS = (
    "azure",
    "urllib3",
    "selenium",
    "fastf1",
    "requests_cache",
    "matplotlib",
    "alembic",
)


def quiet_noisy_loggers() -> None:
    """Safe under Airflow too: it changes library log levels, not handlers."""
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def configure_logging(
    level: int = logging.INFO, log_file: Path | None = DEFAULT_LOG_FILE
) -> None:
    """Log "[LEVEL]: message" to stdout and, if log_file is set, to that file."""
    formatter = logging.Formatter(LOG_FORMAT)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, mode="a", encoding="utf-8"))

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)

    quiet_noisy_loggers()


class LevelCounter(logging.Handler):
    """Counts WARNING and ERROR (incl. CRITICAL) records; writes nothing.

    Attach it to the root logger for a run. It is independent of
    configure_logging(), so it works under Airflow's handlers too.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.warnings = 0
        self.errors = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.ERROR:
            self.errors += 1
        else:
            self.warnings += 1


@contextmanager
def count_problems() -> Iterator[LevelCounter]:
    """Log how many warnings and errors a run or Airflow task produced, even if it fails."""
    counter = LevelCounter()
    root = logging.getLogger()
    root.addHandler(counter)
    try:
        yield counter
    finally:
        root.removeHandler(counter)
        logging.getLogger(__name__).info(
            "Run finished with %d WARNING(s) and %d ERROR(s)",
            counter.warnings,
            counter.errors,
        )


def describe_result(result: object) -> str:
    """Short size summary for a step's return value."""
    if hasattr(result, "columns") and hasattr(result, "__len__"):
        return f"{len(result):,} rows x {len(result.columns)} columns"
    if isinstance(result, (list, tuple, dict, set)):
        return f"{len(result):,} items"
    return "done"


def log_step(label: str | None = None) -> Callable:
    """Decorator: log when a step starts, finishes (size + duration) or fails.

    The label defaults to the class name for methods (e.g. "TransformDriver").
    Failures log at ERROR without a traceback and re-raise; the top level logs
    the traceback once.
    """

    def decorator(func: Callable) -> Callable:
        step_logger = logging.getLogger(func.__module__)
        name = label or func.__qualname__.split(".")[0]

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            step_logger.info("%s started", name)
            start = time.perf_counter()
            try:
                result = func(*args, **kwargs)
            except Exception as error:
                step_logger.error(
                    "%s failed after %.1fs: %s: %s",
                    name,
                    time.perf_counter() - start,
                    type(error).__name__,
                    error,
                )
                raise
            step_logger.info(
                "%s finished in %.1fs: %s",
                name,
                time.perf_counter() - start,
                describe_result(result),
            )
            return result

        return wrapper

    return decorator
