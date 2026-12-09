from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import importlib
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from configs.database import DatabaseSettings, db_settings

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base declarative class for all SQLAlchemy models with explicit naming conventions."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def auto_discover_models(root_dir: Optional[Path | str] = None) -> list[str]:
    """Automatically scans and imports all `models` modules across the project.

    This ensures that all SQLAlchemy models and their relationships are registered
    into Base.metadata without needing manual imports in main.py or migrations.
    """
    root = (
        Path(root_dir)
        if root_dir is not None
        else Path(__file__).resolve().parents[2]
    )
    loaded_modules: list[str] = []

    for model_dir in root.glob("*/models"):
        if model_dir.is_dir() and not model_dir.name.startswith("."):
            for py_file in model_dir.glob("*.py"):
                if py_file.name.startswith(("_", ".")):
                    continue
                rel_parts = py_file.relative_to(root).with_suffix("").parts
                module_name = ".".join(rel_parts)
                try:
                    importlib.import_module(module_name)
                    loaded_modules.append(module_name)
                except Exception:
                    pass

    return loaded_modules


class AsyncDatabaseAdapter:
    """Composable Async SQLAlchemy Database Adapter.

    Manages the lifecycle of AsyncEngine and async_sessionmaker instances.
    Provides session context managers and FastAPI dependency generators.
    """

    def __init__(
        self,
        settings: Optional[DatabaseSettings] = None,
        *,
        url: Optional[str] = None,
        engine_kwargs: Optional[dict[str, Any]] = None,
        session_kwargs: Optional[dict[str, Any]] = None,
        auto_load_models: bool = True,
    ) -> None:
        self._settings = settings or db_settings
        self._url = url or self._settings.connection_url
        self._engine_kwargs = (
            engine_kwargs
            if engine_kwargs is not None
            else self._settings.get_engine_args()
        )
        self._session_kwargs = session_kwargs or {}

        self._engine: Optional[AsyncEngine] = None
        self._session_factory: Optional[async_sessionmaker[AsyncSession]] = None

        if auto_load_models:
            auto_discover_models()

    @property
    def engine(self) -> AsyncEngine:
        """Lazily creates and returns the AsyncEngine instance."""
        if self._engine is None:
            self._engine = create_async_engine(self._url, **self._engine_kwargs)
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """Lazily creates and returns the async_sessionmaker instance."""
        if self._session_factory is None:
            self._session_factory = async_sessionmaker(
                bind=self.engine,
                class_=AsyncSession,
                expire_on_commit=False,
                autoflush=False,
                **self._session_kwargs,
            )
        return self._session_factory

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        """Async context manager that provides a transactional AsyncSession.

        Automatically commits on successful block execution, rolls back on exception,
        and ensures the session is closed upon exit.
        """
        session = self.session_factory()
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        """FastAPI route dependency generator providing an AsyncSession."""
        async with self.session() as session:
            yield session

    async def create_all_tables(self, base: type[DeclarativeBase] = Base) -> None:
        """Create all tables defined on the metadata synchronously via the async engine."""
        async with self.engine.begin() as conn:
            await conn.run_sync(base.metadata.create_all)

    async def drop_all_tables(self, base: type[DeclarativeBase] = Base) -> None:
        """Drop all tables defined on the metadata synchronously via the async engine."""
        async with self.engine.begin() as conn:
            await conn.run_sync(base.metadata.drop_all)

    async def close(self) -> None:
        """Dispose of the engine connection pool cleanly."""
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None


# Default database adapter instance initialized with global configuration
db_adapter = AsyncDatabaseAdapter(settings=db_settings)

# Convenience FastAPI dependency alias
get_db = db_adapter.get_session
