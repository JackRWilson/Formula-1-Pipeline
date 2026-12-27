import logging
import sys
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from dotenv import load_dotenv
from dynaconf import Dynaconf
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from f1.etl import ETLProcessor
from f1.export_site import export_site
from f1.helpers.logging_setup import DEFAULT_LOG_FILE, LevelCounter, configure_logging
from f1.migrate import upgrade_to_head
from f1.run_log import record_step

logger = logging.getLogger("f1.main")


def run() -> None:
    configure_logging()
    counter = LevelCounter()
    logging.getLogger().addHandler(counter)
    logger.info("Logging to the terminal and %s", DEFAULT_LOG_FILE)
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")

    def build_engine() -> Engine:
        settings = Dynaconf(envvar_prefix="DB", load_dotenv=True, dotenv_override=True)
        return create_engine(settings.ENGINE_URL, echo=False)

    engine = build_engine()
    run_id = f"main__{datetime.now(timezone.utc).isoformat()}"
    try:
        logger.info("Applying database migrations")
        upgrade_to_head(engine)
        logger.info("Database schema is up to date")
        with engine.connect() as conn:
            processor = ETLProcessor(conn)
            processor.process(partial(record_step, engine, run_id, "manual"))
            export_site(conn)
    except Exception:
        logger.exception("Pipeline run failed")
        raise
    finally:
        engine.dispose()
        logging.getLogger().removeHandler(counter)
        logger.info(
            "Run finished with %d WARNING(s) and %d ERROR(s)",
            counter.warnings,
            counter.errors,
        )


if __name__ == "__main__":
    run()
