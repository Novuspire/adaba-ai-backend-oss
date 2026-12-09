from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="APP_",
        extra="ignore",
    )

    # Core application & brand details
    name: str = "Justice Intake"
    tagline: str = "Justice starts with being heard."
    description: str = "Legal evidence preservation and testimony platform"
    support_email: str = "support@example.invalid"
    frontend_url: str = "http://localhost:3000"
    version: str = "0.1.0"


app_settings = AppSettings()
