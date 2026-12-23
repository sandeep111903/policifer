"""Alembic environment for Standalone FDI (fdi_core + fdi_platform).

Runs migrations as `fdi_migrator`, switching ownership to NOLOGIN `fdi_owner`
so runtime role `fdi_app_rw` can never bypass FORCE RLS or WORM triggers.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool, text

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _get_url() -> str:
    url = os.environ.get("FDI_MIGRATOR_DATABASE_URL") or config.get_main_option("sqlalchemy.url")
    if not url:
        raise RuntimeError("FDI_MIGRATOR_DATABASE_URL environment variable is required")
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_get_url(),
        target_metadata=None,
        literal_binds=True,
        version_table_schema="fdi_core",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_get_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        # Ensure all created objects are owned by NOLOGIN fdi_owner
        connection.execute(text("SET ROLE fdi_owner"))
        connection.commit()

        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema="fdi_core",
            include_schemas=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
