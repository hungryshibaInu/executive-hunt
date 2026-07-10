from functools import lru_cache
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Serper (google.serper.dev)
    serper_api_key: str = ""

    # Auth
    admin_api_key: str = "admin-secret"
    agent_api_key: str = "agent-secret"

    # Search defaults (Thai-first)
    default_country: str = "th"
    default_language: str = "th"
    pages_per_keyword: int = 2
    recency_filter: str = "qdr:w"

    # Storage backend
    store_backend: str = "firestore"  # "firestore" | "memory"
    google_application_credentials: str = ""
    firestore_project_id: Optional[str] = None
    result_ttl_seconds: int = 604800  # 7 days

    # Response cache
    cache_enabled: bool = True
    cache_ttl_seconds: int = 43200  # 12 hours


@lru_cache
def get_settings() -> Settings:
    return Settings()
