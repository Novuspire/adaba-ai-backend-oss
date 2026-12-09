from typing import Any, Optional
from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="DB_",
        extra="ignore",
    )

    # Direct database connection URL (takes precedence if provided)
    # Examples:
    # - "postgresql+asyncpg://user:pass@localhost:5432/dbname"
    # - "sqlite+aiosqlite:///./adaba.db"
    # - "mysql+asyncmy://user:pass@localhost:3306/dbname"
    url: Optional[str] = None

    # Granular connection parameters used when `url` is not explicitly set
    driver: str = "sqlite+aiosqlite"
    host: str = "localhost"
    port: int = 5432
    user: Optional[str] = None
    password: Optional[str] = None
    name: str = "adaba.db"

    # Engine connection pool & execution settings
    echo: bool = False
    echo_pool: bool = False
    pool_size: int = 5
    max_overflow: int = 10
    pool_timeout: float = 30.0
    pool_recycle: int = 3600
    pool_pre_ping: bool = True

    # Additional custom connect args and engine kwargs
    connect_args: dict[str, Any] = Field(default_factory=dict)
    extra_engine_args: dict[str, Any] = Field(default_factory=dict)

    @computed_field
    @property
    def connection_url(self) -> str:
        """Generates the full connection string if not provided directly."""
        if self.url:
            return self.url

        if "sqlite" in self.driver:
            # For SQLite: sqlite+aiosqlite:///./filename or sqlite+aiosqlite:///:memory:
            return f"{self.driver}:///{self.name}"

        auth = ""
        if self.user:
            auth = f"{self.user}:{self.password}@" if self.password else f"{self.user}@"

        return f"{self.driver}://{auth}{self.host}:{self.port}/{self.name}"

    def get_engine_args(self) -> dict[str, Any]:
        """Constructs engine kwargs based on dialect and settings."""
        args: dict[str, Any] = {
            "echo": self.echo,
            "echo_pool": self.echo_pool,
            "pool_pre_ping": self.pool_pre_ping,
        }

        connect_args = dict(self.connect_args)
        if "sqlite" in self.connection_url:
            connect_args.setdefault("check_same_thread", False)
        else:
            args.update(
                {
                    "pool_size": self.pool_size,
                    "max_overflow": self.max_overflow,
                    "pool_timeout": self.pool_timeout,
                    "pool_recycle": self.pool_recycle,
                }
            )

        if connect_args:
            args["connect_args"] = connect_args

        args.update(self.extra_engine_args)
        return args


# Global default configuration instance
db_settings = DatabaseSettings()
