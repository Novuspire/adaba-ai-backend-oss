from pydantic_settings import BaseSettings, SettingsConfigDict


class CaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="CASE_",
        extra="ignore",
    )

    # Optional prefix for case numbers (e.g. "ADB", "CASE", or "" for none)
    prefix: str = ""

    # Whether to include date in the case number
    include_date: bool = True

    # Date formatting pattern (e.g. "%y%m" for YYMM like '2609', "%Y%m" for '202609')
    date_format: str = "%y%m"

    # Number of digits for the sequential counter (default: 6 -> 000001)
    sequence_digits: int = 6

    # Separator between segments (default: "-")
    separator: str = "-"


case_settings = CaseSettings()
