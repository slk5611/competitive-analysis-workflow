"""Settings loaded from environment variables or .env."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    app_base_url: str = "http://localhost:8000"

    database_url: str

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 120

    token_encryption_key: str

    n8n_webhook_url: str = "http://localhost:5678/webhook/competitive-analysis"
    n8n_webhook_secret: str
    n8n_callback_secret: str
    n8n_api_url: str = "http://localhost:5678/api/v1"
    n8n_api_key: str = ""
    n8n_trigger_timeout_seconds: float = 15.0
    # Callbacks older than this are rejected (replay protection)
    callback_max_skew_seconds: int = 300
    # If no update arrives for this long, fall back to polling n8n's execution API
    analysis_stale_seconds: int = 180
    # Hard ceiling for a run before it is marked failed
    analysis_timeout_seconds: int = 900

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/gmail/callback"
    oauth_state_ttl_seconds: int = 600

    llm_provider: str = "gemini"

    @property
    def gmail_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
