from typing import List, Union, Any, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator, model_validator


def normalize_async_database_url(raw_url: Optional[str]) -> Tuple[str, Optional[str]]:
    """Convert postgres URLs to asyncpg and strip params asyncpg rejects while extracting sslmode."""
    if not raw_url:
        return "sqlite+aiosqlite:///./fastshop.db", None
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://") and not url.startswith("postgresql+asyncpg://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)

    if not url.startswith("postgresql+asyncpg://"):
        return url, None

    parts = urlsplit(url)
    ssl_mode = None
    kept_params = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        kl = k.lower()
        if kl == "sslmode":
            ssl_mode = v.lower()
        elif kl == "channel_binding":
            # asyncpg does not accept libpq's channel_binding parameter in the DSN query string
            continue
        else:
            kept_params.append((k, v))
    clean_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept_params), parts.fragment))
    return clean_url, ssl_mode


class Settings(BaseSettings):
    PROJECT_NAME: str = "FASTSHOP API"
    VERSION: str = "2.0.0"
    API_V1_STR: str = "/api/v1"
    
    # Environment & Debug
    ENVIRONMENT: str = "development"
    DEBUG: bool = False
    
    # Production Seeding & Credential Security
    ALLOW_DEFAULT_CREDENTIALS: Union[bool, None] = None
    INITIAL_ADMIN_USERNAME: Union[str, None] = None
    INITIAL_ADMIN_PIN: Union[str, None] = None

    @property
    def should_seed_demo_accounts(self) -> bool:
        """
        Determines whether demo accounts (e.g. admin with PIN 1234) should be seeded.
        In development/testing, defaults to True for instant testing and fixture support.
        In production, defaults to False to prevent exposing default privileged credentials.
        """
        if self.ALLOW_DEFAULT_CREDENTIALS is not None:
            return self.ALLOW_DEFAULT_CREDENTIALS
        return self.ENVIRONMENT.lower() != "production"
    
    # Database configuration (Defaults to async SQLite for instant zero-config testing; easily switchable to PostgreSQL)
    DATABASE_URL: str = "sqlite+aiosqlite:///./fastshop.db"
    DB_SSL_MODE: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def capture_db_ssl_and_normalize(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("DATABASE_URL"):
            clean_url, ssl_mode = normalize_async_database_url(data["DATABASE_URL"])
            data = dict(data)
            data["DATABASE_URL"] = clean_url
            if ssl_mode and not data.get("DB_SSL_MODE"):
                data["DB_SSL_MODE"] = ssl_mode
        return data

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def assemble_db_connection(cls, v: str | None) -> str:
        clean_url, _ = normalize_async_database_url(v)
        return clean_url
    
    # In production with PostgreSQL:
    # DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/fastshop"
    
    # CORS Configuration - credentials require explicit origin whitelist, wildcard '*' is rejected by browsers
    CORS_ORIGINS: Union[List[str], str] = [
        "http://localhost",
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5500",
        "http://127.0.0.1:8000",
        "https://fastshop.onrender.com"
    ]

    @field_validator("CORS_ORIGINS", mode="after")
    @classmethod
    def assemble_cors_origins(cls, v: Any) -> List[str]:
        if isinstance(v, str):
            v = v.strip()
            if v.startswith("[") and v.endswith("]"):
                import json
                try:
                    return json.loads(v)
                except Exception:
                    pass
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        elif isinstance(v, (list, tuple)):
            return list(v)
        return v
    
    # Store Queue Intelligence Configuration
    BASE_ITEM_SCAN_SECONDS: float = 2.5   # Avg time to scan 1 item
    BASE_PAYMENT_SECONDS: float = 20.0     # Avg time for customer payment
    EXPRESS_LANE_MAX_ITEMS: int = 5        # Express limit
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True
    )


settings = Settings()
