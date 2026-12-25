import logging
from typing import List, Union, Any, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, field_validator, model_validator

logger = logging.getLogger("fastshop.config")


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
    TRUSTED_PROXY_IPS: Union[List[str], str] = Field(default_factory=list)

    # Persistent Auth Rate Limiting (stored in auth_rate_limits DB table)
    AUTH_RATE_LIMIT_ENABLED: bool = True
    AUTH_LOGIN_IP_USER_LIMIT: int = Field(default=15, ge=1, le=500)
    AUTH_LOGIN_IP_USER_WINDOW_SEC: int = Field(default=120, ge=1, le=86400)
    AUTH_LOGIN_ACCOUNT_LIMIT: int = Field(default=30, ge=1, le=1000)
    AUTH_LOGIN_ACCOUNT_WINDOW_SEC: int = Field(default=300, ge=1, le=86400)
    AUTH_LOGIN_IP_LIMIT: int = Field(default=60, ge=1, le=5000)
    AUTH_LOGIN_IP_WINDOW_SEC: int = Field(default=300, ge=1, le=86400)
    AUTH_REGISTER_IP_LIMIT: int = Field(default=25, ge=1, le=1000)
    AUTH_REGISTER_TARGET_LIMIT: int = Field(default=8, ge=1, le=500)
    AUTH_REGISTER_WINDOW_SEC: int = Field(default=300, ge=1, le=86400)
    AUTH_GUEST_IP_LIMIT: int = Field(default=40, ge=1, le=5000)
    AUTH_GUEST_WINDOW_SEC: int = Field(default=60, ge=1, le=86400)
    AUTH_PIN_VERIFY_LIMIT: int = Field(default=5, ge=1, le=100)
    AUTH_PIN_VERIFY_WINDOW_SEC: int = Field(default=300, ge=1, le=86400)
    AUTH_LINK_GUEST_FAIL_LIMIT: int = Field(default=10, ge=1, le=200)
    AUTH_LINK_GUEST_WINDOW_SEC: int = Field(default=300, ge=1, le=86400)
    AUTH_RATE_LIMIT_MAX_ROWS: int = Field(default=10000, ge=100, le=1000000)
    
    # Production Seeding & Credential Security
    ALLOW_DEFAULT_CREDENTIALS: Union[bool, None] = None
    ALLOW_COUNTER_OVERRIDE: bool = False
    INITIAL_ADMIN_USERNAME: Union[str, None] = None
    INITIAL_ADMIN_PIN: Union[str, None] = None

    @model_validator(mode="after")
    def enforce_counter_override_policy(self) -> "Settings":
        """Enforce production security and valid configuration invariants."""
        if self.INITIAL_ADMIN_USERNAME is not None:
            self.INITIAL_ADMIN_USERNAME = self.INITIAL_ADMIN_USERNAME.strip() or None
        if self.INITIAL_ADMIN_PIN is not None:
            self.INITIAL_ADMIN_PIN = self.INITIAL_ADMIN_PIN.strip() or None
        if self.ENVIRONMENT.lower() in ("production", "prod"):
            if self.ALLOW_COUNTER_OVERRIDE:
                logger.warning("Ignoring ALLOW_COUNTER_OVERRIDE=true because ENVIRONMENT=production.")
                self.ALLOW_COUNTER_OVERRIDE = False
            if self.DEBUG:
                logger.warning("Disabling DEBUG=True because ENVIRONMENT=production.")
                self.DEBUG = False
            if not self.AUTH_RATE_LIMIT_ENABLED:
                logger.warning("Forcing AUTH_RATE_LIMIT_ENABLED=True because ENVIRONMENT=production.")
                self.AUTH_RATE_LIMIT_ENABLED = True
            if self.ALLOW_DEFAULT_CREDENTIALS is True:
                logger.warning("PRODUCTION SECURITY WARNING: ALLOW_DEFAULT_CREDENTIALS=True is enabled in production.")
            if bool(self.INITIAL_ADMIN_USERNAME) != bool(self.INITIAL_ADMIN_PIN):
                logger.warning("PRODUCTION CONFIG WARNING: Both INITIAL_ADMIN_USERNAME and INITIAL_ADMIN_PIN must be set together.")
            if self.INITIAL_ADMIN_PIN and (len(self.INITIAL_ADMIN_PIN) < 6 or self.INITIAL_ADMIN_PIN in {"1234", "333333"}):
                logger.warning("PRODUCTION SECURITY WARNING: INITIAL_ADMIN_PIN is shorter than 6 characters or uses a known default.")
            if "sqlite" in self.DATABASE_URL.lower():
                logger.warning("PRODUCTION DATABASE WARNING: SQLite active under ENVIRONMENT=production; configure PostgreSQL DATABASE_URL for durability.")
        return self

    @property
    def counter_override_enabled(self) -> bool:
        """Allows explicit counter overrides only in development/test environments."""
        return (
            self.ENVIRONMENT.lower() in ("development", "test", "testing")
            and bool(self.ALLOW_COUNTER_OVERRIDE)
        )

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
        "https://fastshop.onrender.com",
        "https://shopfast-wx6m.onrender.com",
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

    @field_validator("TRUSTED_PROXY_IPS", mode="after")
    @classmethod
    def parse_trusted_proxies(cls, v: Any) -> List[str]:
        import ipaddress
        if isinstance(v, str):
            raw = v.strip()
            if raw.startswith("[") and raw.endswith("]"):
                import json
                try:
                    items = [str(x).strip() for x in json.loads(raw) if str(x).strip()]
                except Exception:
                    items = [p.strip() for p in raw.split(",") if p.strip()]
            else:
                items = [p.strip() for p in raw.split(",") if p.strip()]
        elif isinstance(v, (list, tuple)):
            items = [str(x).strip() for x in v if str(x).strip()]
        else:
            items = []
        for entry in items:
            ipaddress.ip_network(entry, strict=False)
        return items
    
    # Store Queue Intelligence & Stage 2 Orchestration Configuration
    BASE_ITEM_SCAN_SECONDS: float = 2.5   # Avg time to scan 1 item
    BASE_PAYMENT_SECONDS: float = 20.0     # Avg time for customer payment
    EXPRESS_LANE_MAX_ITEMS: int = 5        # Express limit
    DEFAULT_COUNTER_MAX_ACTIVE_ORDERS: int = 15
    STOCK_RESERVATION_MINUTES: int = Field(default=15, ge=1, le=1440)
    LOW_STOCK_THRESHOLD: int = Field(default=10, ge=0, le=10000)
    ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS: int = Field(default=300, ge=1, le=86400)
    STAFF_HEARTBEAT_TIMEOUT_SECONDS: int = Field(default=180, ge=1, le=86400)
    SHOPPING_SESSION_EXPIRE_MINUTES: int = Field(default=120, ge=1, le=10080)
    REQUIRE_EXPLICIT_STAFF_HEARTBEAT: bool = False
    QUEUE_AGING_WEIGHT_PER_MIN: float = 2.0
    QUEUE_SMALL_ORDER_BONUS: float = 3.0
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True
    )


settings = Settings()
