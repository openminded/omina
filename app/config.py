import os
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "Omina"
    APP_SUBTITLE: str = "OLT Monitoring Administration"
    APP_ENV: str = "production"
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 8000

    ENCRYPTION_KEY: str = ""
    APP_SECRET_KEY: str = "dev-secret-change-me"

    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "changeme123"

    DATA_DIR: str = "./data"
    MIBS_DIR: str = "./mibs"

    DEFAULT_POLL_INTERVAL: int = 60
    SNMP_TIMEOUT: int = 5
    SNMP_RETRIES: int = 1
    MAX_CONCURRENT_POLLS: int = 10
    HISTORY_RING_SIZE: int = 50

    RX_POWER_WARNING: float = -25.0
    RX_POWER_CRITICAL: float = -27.0

    CUSTOMER_API_URL: str = ""
    CUSTOMER_API_TOKEN: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache()
def get_settings() -> Settings:
    settings = Settings()
    os.makedirs(settings.DATA_DIR, exist_ok=True)
    os.makedirs(os.path.join(settings.DATA_DIR, "snapshots"), exist_ok=True)
    os.makedirs(settings.MIBS_DIR, exist_ok=True)
    return settings
