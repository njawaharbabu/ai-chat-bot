"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the NRI India Desk FEMA chatbot service."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "NRI India Desk - FEMA Assistant"
    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000

    llm_provider: str = "mock"
    llm_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_base_url: str = ""

    database_url: str = "sqlite:///./nri_desk_bot.db"
    client_app_origins: str = "http://localhost:3000,http://localhost:5173,http://127.0.0.1:8000"

    client_webhook_url: str = ""
    client_webhook_secret: str = ""

    default_annual_fema_query_allowance: int = 5
    indicative_inr_per_usd: float = 85.0

    @property
    def cors_origins(self) -> List[str]:
        """Parse comma-separated CORS origins into a clean list."""
        origins = [o.strip() for o in self.client_app_origins.split(",") if o.strip()]
        return origins or ["*"]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
