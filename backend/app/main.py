import asyncio
from pathlib import Path
from contextlib import asynccontextmanager
import logging
import math
import os
import re
import time
import uuid
from fastapi import FastAPI, status, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from app.core.config import settings
from app.api.v1.router import api_v1_router
from app.db.init_db import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger("fastshop.main")


def get_frontend_dir() -> Path | None:
    candidates = [
        Path(__file__).resolve().parent.parent.parent / "frontend",
        Path(__file__).resolve().parent.parent / "frontend",
        Path.cwd() / "frontend",
    ]
    for p in candidates:
        if p.exists() and (p / "index.html").exists():
            return p
    return None


frontend_dir = get_frontend_dir()


import re

def _sanitize_error_message(err_str: str) -> str:
    """Sanitize error messages to ensure no passwords or connection strings are exposed in logs or API responses."""
    if not err_str:
        return "Unknown database error"
    # Mask password in URLs: ://user:password@ -> ://user:***@
    sanitized = re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", err_str)
    # Mask password=... in query strings or DSNs
    sanitized = re.sub(r"password=([^\s;]+)", "password=***", sanitized, flags=re.IGNORECASE)
    # Mask token/secret
    sanitized = re.sub(r"(token|secret|key)=([^\s;]+)", r"\1=***", sanitized, flags=re.IGNORECASE)
    return sanitized


_QUERY_TOKEN_RE = re.compile(r"([?&](?:token|access_token|secret|key)=)[^&\s\"']+", re.IGNORECASE)


def _redact_log_value(val):
    return _QUERY_TOKEN_RE.sub(r"\1[REDACTED]", val) if isinstance(val, str) else val


class _TokenRedactionFilter(logging.Filter):
    """Scrubs query-string tokens (e.g. WebSocket ?token=...) from server logs."""
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _redact_log_value(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_log_value(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _redact_log_value(v) for k, v in record.args.items()}
        return True


for _log_name in ("uvicorn.access", "uvicorn.error"):
    _target_logger = logging.getLogger(_log_name)
    if not any(isinstance(f, _TokenRedactionFilter) for f in _target_logger.filters):
        _target_logger.addFilter(_TokenRedactionFilter())


async def _orchestration_maintenance_loop():
    """Lightweight in-process recovery loop (PG advisory lock prevents multi-worker collision)."""
    from sqlalchemy import text
    from app.db.session import async_session_maker
    from app.services.orchestration_service import (
        expire_stale_reservations,
        recover_stale_orders,
        recover_unassigned_orders,
    )
    from app.core.rate_limit import prune_expired_rate_limits
    from app.services.shopping_session_service import expire_stale_sessions
    from app.services.payment_events import broadcast_reassignment_events
    from app.schemas.ws import WebSocketMessage
    from app.services.websocket_manager import ws_manager

    while True:
        await asyncio.sleep(60)
        try:
            async with async_session_maker() as db:
                if "postgres" in db.get_bind().dialect.name.lower():
                    got_lock = (await db.execute(text("SELECT pg_try_advisory_xact_lock(73019455)"))).scalar()
                    if not got_lock:
                        continue
                await expire_stale_sessions(db)
                await prune_expired_rate_limits(db, force=True)
                _, stock_updates = await expire_stale_reservations(db)
                stale_changes = await recover_stale_orders(db)
                recovered = await recover_unassigned_orders(db)
                await db.commit()
            if stock_updates:
                await ws_manager.broadcast_global(WebSocketMessage(event="STOCK_UPDATED", data={"products": stock_updates}))
            for ord_obj, old_cn, new_c in stale_changes:
                await broadcast_reassignment_events(
                    ord_obj, old_cn, new_c.counter_number if new_c else "UNASSIGNED",
                    ord_obj.assignment_reason or "Stale order recovery", action="TIMEOUT_RECOVERED",
                )
            for ord_obj, new_c in recovered:
                await broadcast_reassignment_events(
                    ord_obj, None, new_c.counter_number,
                    ord_obj.assignment_reason or "Recovered unassigned order", action="AUTO_ASSIGNED",
                )
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning(f"Orchestration maintenance error: {_sanitize_error_message(str(exc))}")


def _ensure_single_worker() -> None:
    """Reject multi-worker startup while WebSocket rooms live in process memory."""
    raw_concurrency = (os.environ.get("WEB_CONCURRENCY") or "1").strip()
    try:
        concurrency_val = int(raw_concurrency)
    except ValueError as exc:
        raise RuntimeError(
            f"Single worker required: WEB_CONCURRENCY={raw_concurrency!r} is invalid while using process-local WebSockets."
        ) from exc
    if concurrency_val != 1:
        raise RuntimeError(
            f"Single worker required: WEB_CONCURRENCY={concurrency_val} is unsupported with process-local WebSockets."
        )


_ensure_single_worker()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting {settings.PROJECT_NAME} v{settings.VERSION}...")
    _ensure_single_worker()
    app.state.db_ready = False
    app.state.db_error = None
    maint_task = None
    try:
        await init_db()
        app.state.db_ready = True
        logger.info("Database initialized and seeded.")
        if settings.ENVIRONMENT.lower() not in ("test", "testing"):
            maint_task = asyncio.create_task(_orchestration_maintenance_loop())
    except Exception as e:
        safe_error = _sanitize_error_message(str(e))
        app.state.db_error = safe_error
        logger.error(f"DB initialization error: {safe_error}", exc_info=True)
        if settings.ENVIRONMENT.lower() in ("production", "prod"):
            raise
    yield
    if maint_task:
        maint_task.cancel()
        try:
            await maint_task
        except asyncio.CancelledError:
            pass
    logger.info(f"Shutting down {settings.PROJECT_NAME}...")


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="SHOPFAST — Self-Checkout Mall System API",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def safe_validation_exception_handler(request: Request, exc: RequestValidationError):
    # Python json.loads accepts NaN/Infinity; stringify them so FastAPI returns 422 instead of 500.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": jsonable_encoder(_json_safe(exc.errors()))},
    )


@app.exception_handler(Exception)
async def safe_unhandled_exception_handler(request: Request, exc: Exception):
    req_id = getattr(request.state, "request_id", "unknown")
    safe_err = _sanitize_error_message(str(exc))
    logger.error(f"Unhandled error [req={req_id}] {request.method} {request.url.path}: {safe_err}")
    detail = "Internal server error." if settings.ENVIRONMENT.lower() in ("production", "prod") else safe_err
    return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content={"detail": detail, "request_id": req_id})


_REQ_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@app.middleware("http")
async def security_and_camera_headers(request: Request, call_next):
    raw_id = (request.headers.get("x-request-id") or "").strip()
    req_id = raw_id if _REQ_ID_RE.match(raw_id) else uuid.uuid4().hex[:12]
    request.state.request_id = req_id

    # Enforce HTTPS on deployed platforms (Render, Railway, Fly, Heroku, Cloudflare, etc.)
    proto = request.headers.get("x-forwarded-proto")
    if proto == "http" and settings.ENVIRONMENT.lower() != "development":
        url = request.url.replace(scheme="https")
        return RedirectResponse(url=str(url), status_code=status.HTTP_301_MOVED_PERMANENTLY)

    t0 = time.monotonic()
    response = await call_next(request)
    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    if request.url.path.startswith("/api/"):
        logger.info(f"req={req_id} {request.method} {request.url.path} status={response.status_code} ms={elapsed_ms}")

    # Security & camera headers
    response.headers["X-Request-ID"] = req_id
    response.headers["Permissions-Policy"] = "camera=*, microphone=(), geolocation=()"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# API routes — canonical versioned prefix
app.include_router(api_v1_router, prefix=settings.API_V1_STR)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/health/live", tags=["Health"])
async def liveness_check():
    """
    Liveness probe: verifies process responsiveness without requiring database connectivity.
    """
    return {
        "status": "alive",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
    }


@app.get("/health", tags=["Health"])
@app.get("/health/ready", tags=["Health"])
async def health_check():
    """
    Readiness probe for orchestrators (Render, K8s, Docker).
    Probes database readiness and connectivity, returning 503 if unavailable.
    """
    from sqlalchemy import text
    from app.db.session import engine

    db_ready = getattr(app.state, "db_ready", None)
    if db_ready is False:
        raw_error = getattr(app.state, "db_error", "Database initialization not completed")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "database": "uninitialized",
                "detail": _sanitize_error_message(str(raw_error)),
                "service": settings.PROJECT_NAME,
                "version": settings.VERSION,
                "environment": settings.ENVIRONMENT,
            }
        )

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as e:
        safe_error = _sanitize_error_message(str(e))
        logger.warning(f"Health check DB probe failed: {safe_error}")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "database": "unavailable",
                "detail": safe_error,
                "service": settings.PROJECT_NAME,
                "version": settings.VERSION,
                "environment": settings.ENVIRONMENT,
            }
        )

    from app.services.websocket_manager import ws_manager
    return {
        "status": "healthy",
        "database": "connected",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "environment": settings.ENVIRONMENT,
        "ws_active_clients": ws_manager.active_clients_count(),
        "ws_mode": "in_memory_single_worker",
    }


@app.get("/", tags=["Frontend"])
@app.get("/landing", tags=["Frontend"])
@app.get("/landing.html", tags=["Frontend"])
async def root():
    """Startup showcase & product landing page."""
    if frontend_dir and (frontend_dir / "landing.html").exists():
        return FileResponse(frontend_dir / "landing.html", media_type="text/html")
    if frontend_dir and (frontend_dir / "index.html").exists():
        return FileResponse(frontend_dir / "index.html", media_type="text/html")
    return {"message": "SHOPFAST API", "docs": "/docs"}


@app.get("/shop", tags=["Frontend"])
@app.get("/shop.html", tags=["Frontend"])
@app.get("/index.html", tags=["Frontend"])
@app.get("/login", tags=["Frontend"])
@app.get("/register", tags=["Frontend"])
@app.get("/scan", tags=["Frontend"])
@app.get("/cart", tags=["Frontend"])
@app.get("/checkout", tags=["Frontend"])
@app.get("/success", tags=["Frontend"])
@app.get("/history", tags=["Frontend"])
async def customer_app():
    """Customer self-checkout shopping application."""
    if frontend_dir and (frontend_dir / "index.html").exists():
        return FileResponse(frontend_dir / "index.html", media_type="text/html")
    return {"message": "Customer app not found."}


@app.get("/admin", tags=["Frontend"])
@app.get("/admin.html", tags=["Frontend"])
@app.get("/admin/login", tags=["Frontend"])
async def admin_portal():
    """Admin store-wide management portal."""
    if frontend_dir and (frontend_dir / "admin.html").exists():
        return FileResponse(frontend_dir / "admin.html", media_type="text/html")
    return {"message": "Admin terminal not found."}


@app.get("/staff", tags=["Frontend"])
@app.get("/staff.html", tags=["Frontend"])
@app.get("/staff/login", tags=["Frontend"])
async def staff_portal():
    """Staff POS verification terminal."""
    if frontend_dir and (frontend_dir / "staff.html").exists():
        return FileResponse(frontend_dir / "staff.html", media_type="text/html")
    return {"message": "Staff terminal not found."}



# Static file serving
if frontend_dir and frontend_dir.exists():
    app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")
