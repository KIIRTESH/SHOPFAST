"""Persistent database-backed authentication & registration rate limiting."""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import weakref
from typing import Iterable, List, Optional, Tuple

from fastapi import HTTPException, Request, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.core.config import settings
from app.db.session import engine as default_async_engine
from app.models.auth_rate_limit import AuthRateLimit

_sqlite_rl_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_writes_since_prune = 0


def _resolve_async_engine(target) -> AsyncEngine:
    if isinstance(target, AsyncSession):
        target = target.bind
    if isinstance(target, AsyncConnection):
        target = target.engine
    if isinstance(target, AsyncEngine):
        return target
    return default_async_engine


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _rl_lock(bind):
    if "sqlite" not in bind.dialect.name.lower():
        return nullcontext()
    loop = asyncio.get_running_loop()
    lock = _sqlite_rl_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sqlite_rl_locks[loop] = lock
    return lock


def _bucket_hash(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _trusted_proxy_networks() -> List[ipaddress._BaseNetwork]:
    nets: List[ipaddress._BaseNetwork] = []
    for raw in settings.TRUSTED_PROXY_IPS or ():
        try:
            nets.append(ipaddress.ip_network(str(raw).strip(), strict=False))
        except ValueError:
            continue
    return nets


def _parse_ip(raw: Optional[str]) -> Optional[ipaddress._BaseAddress]:
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("[") and "]" in s:
        s = s[1:s.index("]")]
    elif s.count(":") == 1 and "." in s:
        s = s.split(":", 1)[0]
    try:
        return ipaddress.ip_address(s)
    except ValueError:
        return None


def extract_client_ip(request: Optional[Request]) -> str:
    """Resolve client IP without trusting X-Forwarded-For unless peer IP is an explicit trusted proxy."""
    if request is None:
        return "unknown"
    raw_peer = (request.client.host if request.client else "") or "unknown"
    peer_ip = _parse_ip(raw_peer)
    trusted_nets = _trusted_proxy_networks()
    if peer_ip is None or not trusted_nets or not any(peer_ip in net for net in trusted_nets):
        return str(peer_ip) if peer_ip is not None else raw_peer

    xff = request.headers.get("x-forwarded-for") or ""
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        for candidate in reversed(parts):
            cand_ip = _parse_ip(candidate)
            if cand_ip is None:
                continue
            if not any(cand_ip in net for net in trusted_nets):
                return str(cand_ip)
    xri = _parse_ip(request.headers.get("x-real-ip"))
    if xri is not None and not any(xri in net for net in trusted_nets):
        return str(xri)
    return str(peer_ip)


async def prune_expired_rate_limits(db: AsyncSession, force: bool = False) -> int:
    """Delete expired rate-limit buckets and bound table size cleanly."""
    global _writes_since_prune
    _writes_since_prune += 1
    if not force and _writes_since_prune < 25:
        return 0
    _writes_since_prune = 0
    now = _now_naive()
    res = await db.execute(delete(AuthRateLimit).where(AuthRateLimit.expires_at <= now))
    removed = int(res.rowcount or 0)

    total_rows = (await db.execute(select(func.count(AuthRateLimit.id)))).scalar() or 0
    cap = settings.AUTH_RATE_LIMIT_MAX_ROWS
    if total_rows > cap:
        excess = total_rows - cap
        stale_ids = list(
            (
                await db.execute(
                    select(AuthRateLimit.id)
                    .order_by(AuthRateLimit.expires_at.asc(), AuthRateLimit.id.asc())
                    .limit(excess)
                )
            ).scalars().all()
        )
        if stale_ids:
            await db.execute(delete(AuthRateLimit).where(AuthRateLimit.id.in_(stale_ids)))
            removed += len(stale_ids)
    return removed


async def clear_all_rate_limits(db: Optional[AsyncSession] = None) -> None:
    """Clear rate-limit buckets (used cleanly by tests and administrative resets)."""
    async_eng = _resolve_async_engine(db)
    if db is not None:
        async with _rl_lock(async_eng):
            await db.execute(delete(AuthRateLimit))
            await db.commit()
        return
    async with _rl_lock(async_eng):
        async with AsyncSession(bind=async_eng, expire_on_commit=False) as session:
            await session.execute(delete(AuthRateLimit))
            await session.commit()


def _retry_after_seconds(expires_at: datetime, now: datetime) -> int:
    delta = (expires_at - now).total_seconds()
    return max(1, int(delta) + (1 if delta % 1 > 0 else 0))


async def check_rate_limits(
    bind,
    buckets: Iterable[Tuple[str, str, int, int]],
    detail: str,
) -> None:
    """Raise HTTP 429 if any bucket has exhausted its limit within its active window (does not increment)."""
    if not settings.AUTH_RATE_LIMIT_ENABLED and settings.ENVIRONMENT.lower() != "production":
        return
    async_eng = _resolve_async_engine(bind)
    now = _now_naive()
    bucket_list = [(scope, _bucket_hash(raw_key), int(limit), int(window_sec)) for scope, raw_key, limit, window_sec in buckets]
    async with _rl_lock(async_eng):
        async with AsyncSession(bind=async_eng, expire_on_commit=False) as s:
            for scope, kh, limit, _ in bucket_list:
                row = (
                    await s.execute(
                        select(AuthRateLimit).where(
                            AuthRateLimit.scope == scope,
                            AuthRateLimit.key_hash == kh,
                        )
                    )
                ).scalars().first()
                if row and row.expires_at > now and row.attempt_count >= limit:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail=detail,
                        headers={"Retry-After": str(_retry_after_seconds(row.expires_at, now))},
                    )


async def consume_rate_limits(
    bind,
    buckets: Iterable[Tuple[str, str, int, int]],
    *,
    enforce: bool = True,
    detail: str = "Too many requests. Please wait and try again.",
) -> None:
    """Atomically increment sliding/fixed DB buckets and optionally enforce HTTP 429 before incrementing above limit."""
    if not settings.AUTH_RATE_LIMIT_ENABLED and settings.ENVIRONMENT.lower() != "production":
        return
    async_eng = _resolve_async_engine(bind)
    now = _now_naive()
    is_pg = "postgres" in async_eng.dialect.name.lower()
    bucket_list = [(scope, _bucket_hash(raw_key), int(limit), int(window_sec)) for scope, raw_key, limit, window_sec in buckets]

    async with _rl_lock(async_eng):
        async with AsyncSession(bind=async_eng, expire_on_commit=False) as s:
            rows_to_update: List[Tuple[AuthRateLimit, int, int]] = []
            for scope, kh, limit, window_sec in bucket_list:
                stmt = select(AuthRateLimit).where(AuthRateLimit.scope == scope, AuthRateLimit.key_hash == kh)
                if is_pg:
                    stmt = stmt.with_for_update()
                row = (await s.execute(stmt)).scalars().first()
                if row is None:
                    try:
                        async with s.begin_nested():
                            row = AuthRateLimit(
                                scope=scope,
                                key_hash=kh,
                                attempt_count=0,
                                window_started_at=now,
                                expires_at=now + timedelta(seconds=window_sec),
                            )
                            s.add(row)
                            await s.flush()
                    except IntegrityError:
                        row = (await s.execute(stmt)).scalars().first()
                elif row.expires_at <= now:
                    row.attempt_count = 0
                    row.window_started_at = now
                    row.expires_at = now + timedelta(seconds=window_sec)

                if enforce and row.attempt_count >= limit:
                    retry_after = str(_retry_after_seconds(row.expires_at, now))
                    await s.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail=detail,
                        headers={"Retry-After": retry_after},
                    )
                rows_to_update.append((row, limit, window_sec))

            for row, _, window_sec in rows_to_update:
                row.attempt_count += 1
                if row.expires_at <= now:
                    row.window_started_at = now
                    row.expires_at = now + timedelta(seconds=window_sec)

            await prune_expired_rate_limits(s)
            await s.commit()


async def reset_rate_limit_buckets(bind, buckets: Iterable[Tuple[str, str]]) -> None:
    """Clear specific buckets after successful authentication/verification."""
    items = [(scope, _bucket_hash(raw_key)) for scope, raw_key in buckets]
    if not items:
        return
    async_eng = _resolve_async_engine(bind)
    async with _rl_lock(async_eng):
        async with AsyncSession(bind=async_eng, expire_on_commit=False) as s:
            for scope, kh in items:
                await s.execute(
                    delete(AuthRateLimit).where(
                        AuthRateLimit.scope == scope,
                        AuthRateLimit.key_hash == kh,
                    )
                )
            await s.commit()
