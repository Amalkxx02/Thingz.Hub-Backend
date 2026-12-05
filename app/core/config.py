"""Core Configuration Module"""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application Settings"""

    # --- Project Metadata ---
    API_V1_STR: str
    PROJECT_VERSION: str

    # --- JWT ---
    JWT_ALGORITHM: str

    JWT_ACCESS_KEY: str
    JWT_ACCESS_TTL: int

    JWT_REFRESH_KEY: str
    JWT_REFRESH_TTL: int

    # --- API_KEY_PREFIX ---
    PREFIX: str
    DEVICE_KEY_PEPPER: str | None = None
    DEVICE_SESSION_TTL: int = 86400
    DEVICE_AUTH_MAX_ATTEMPTS: int = 10
    DEVICE_AUTH_WINDOW_SECONDS: int = 60

    # --- Server Configuration ---
    DEBUG: bool
    APP_BASE_URL: str = "http://127.0.0.1:8000"
    FRONTEND_URL: str | None = None

    # --- Database Configuration ---
    DATABASE_URL: str

    # --- Valkey Configuration ---
    VALKEY_URL: str

    # --- Mail Configuration ---
    EMAIL_API_KEY: str
    EMAIL_FROM_ADDRESS: str
    EMAIL_FROM_NAME: str = "ThingzHub"
    EMAIL_TOKEN_TTL: int = 600

    # --- CORS Configuration ---
    CORS_ORIGINS: list[str]

    model_config = {"env_file": ".env", "case_sensitive": True}


settings = Settings()
