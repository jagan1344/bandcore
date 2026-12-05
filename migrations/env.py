from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
from bondcore.config import get_settings  # noqa: E402
from bondcore.db.models import Base  # noqa: E402

from bondcore.db.privileges import apply_runtime_grants, runtime_role_for  # noqa: E402

# Migrations run as the schema owner (BONDCORE_MIGRATION_DATABASE_URL); the runtime role named in
# BONDCORE_DATABASE_URL gets its table grants re-applied after every run.
_settings = get_settings()
_runtime_url = _settings.database_url.get_secret_value()
_migration_url = _settings.migration_database_url.get_secret_value() if _settings.migration_database_url else None
RUNTIME_ROLE = runtime_role_for(_runtime_url, _migration_url)
config.set_main_option("sqlalchemy.url", (_migration_url or _runtime_url).replace("%", "%%"))
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()
            if RUNTIME_ROLE:
                apply_runtime_grants(connection, RUNTIME_ROLE)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
