from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class TimelineAISettings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_prefix='TIMELINE_AI_', extra='ignore')
    enabled: bool = False
    # Real survivor processing remains off pending the provider/privacy agreement.
    real_reports_approved: bool = False
    model_id: str = 'bedrock-amazon-nova-lite-v1-0'
    timeout_seconds: int = Field(default=45, ge=5, le=60)

@lru_cache
def get_timeline_ai_settings():
    return TimelineAISettings()
