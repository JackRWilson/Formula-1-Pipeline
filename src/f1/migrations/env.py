from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

SCHEMA = "formula_one"
REPO_ROOT = Path(__file__).resolve().parents[3]

config = context.config


def _engine() -> Engine:
    # f1.migrate.upgrade_to_head passes the caller's engine; the CLI builds one.
    engine = config.attributes.get("engine")
    if engine is not None:
        return engine

    from dotenv import load_dotenv
    from dynaconf import Dynaconf

    load_dotenv(REPO_ROOT / ".env")
    settings = Dynaconf(envvar_prefix="DB", load_dotenv=True, dotenv_override=True)
    return create_engine(settings.ENGINE_URL)


def run_migrations_online() -> None:
    with _engine().begin() as connection:
        # alembic_version lives in our schema, which must exist before Alembic
        # creates that table.
        connection.execute(text(f"create schema if not exists {SCHEMA}"))
        context.configure(connection=connection, version_table_schema=SCHEMA)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported.")
run_migrations_online()
