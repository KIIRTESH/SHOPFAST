import ssl
from typing import AsyncGenerator, Optional
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine
)
from app.core.config import settings, normalize_async_database_url


def build_connect_args(database_url: str, ssl_mode: Optional[str] = None) -> dict:
    """Build driver connect_args while keeping TLS enabled when sslmode requires it."""
    if "sqlite" in database_url:
        return {"check_same_thread": False, "timeout": 30}
    _, parsed_ssl = normalize_async_database_url(database_url)
    effective_ssl = (ssl_mode or parsed_ssl or "").lower()
    if effective_ssl in ("require", "verify-ca", "verify-full"):
        return {"ssl": ssl.create_default_context()}
    return {}


# Engine configuration with connection pooling optimizations
is_sqlite = "sqlite" in settings.DATABASE_URL

connect_args = build_connect_args(settings.DATABASE_URL, settings.DB_SSL_MODE)
pool_kwargs = {} if is_sqlite else {
    "pool_size": 20,
    "max_overflow": 10,
    "pool_timeout": 30,
    "pool_recycle": 1800,
    "pool_pre_ping": True,
}

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    connect_args=connect_args,
    **pool_kwargs
)

async_session_maker = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency that yields an async database session
    and guarantees proper session lifecycle and resource cleanup.
    """
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
