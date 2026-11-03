"""Run migrations using the same secret-safe application settings."""

import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CHECKPOINT_TABLES
from retrieval_graph.storage.models import Base


def include_name(name, type_, parent_names):
    """Leave explicitly registered community saver tables to saver migrations."""
    return type_ != "table" or name not in CHECKPOINT_TABLES


def configure(connection):
    """Bind Alembic to a live connection without logging a DSN."""
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_type=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


async def online():
    """Use the configured async driver and close it on failure."""
    engine = create_async_engine(Settings().require_storage(), hide_parameters=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(configure)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(
        url=Settings().require_storage(),
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
elif context.config.attributes.get("connection") is not None:
    configure(context.config.attributes["connection"])
else:
    try:
        asyncio.run(online())
    except Exception:
        raise RuntimeError(
            "数据库迁移失败，请检查专属数据库、权限和网络；连接信息已隐藏。"
        ) from None
