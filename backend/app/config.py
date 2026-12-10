from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = f"sqlite+aiosqlite:///{BASE_DIR / 'gateway.db'}"

    kodikrouter_api_key: str = ""
    kodikrouter_base_url: str = "https://api.kodikrouter.ru/v1"

    catalog_path: str = str(BASE_DIR / "catalog.yaml")

    # seconds to wait for the upstream to start answering
    upstream_connect_timeout: float = 10.0
    upstream_read_timeout: float = 60.0

    # circuit breaker
    breaker_failure_threshold: int = 3
    breaker_cooldown_seconds: float = 30.0

    # seed values (optional, random ones are generated when empty)
    admin_token: str = ""
    demo_api_key: str = ""

    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
