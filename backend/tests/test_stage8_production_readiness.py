import inspect
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select

from app.api.v1.endpoints.auth import clear_login_rate_limits
from app.core.auth import session_expires_at
from app.core.config import Settings, settings
from app.db import init_db as init_db_mod
from app.db.init_db import SEED_PRODUCTS
from app.db.session import async_session_maker
from app.main import app, _orchestration_maintenance_loop
from app.models.session import UserSession

REPO_ROOT = Path(__file__).resolve().parents[2]


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _is_valid_gs1_check_digit(barcode: str) -> bool:
    if not barcode.isdigit() or len(barcode) not in (8, 12, 13, 14):
        return False
    digits = [int(ch) for ch in barcode]
    check = digits[-1]
    body = digits[:-1][::-1]
    total = sum(d * (3 if idx % 2 == 0 else 1) for idx, d in enumerate(body))
    return check == (10 - (total % 10)) % 10


@pytest.mark.asyncio
async def test_s8_login_bruteforce_rate_limit_and_reset():
    clear_login_rate_limits()
    tag = uuid.uuid4().hex[:6]
    uname = f"rl_{tag}"
    other = f"rl_other_{tag}"
    try:
        async with _client() as c:
            assert (await c.post("/api/v1/auth/register", json={"username": uname, "display_name": "RL User", "pin": "4321"})).status_code == 201
            assert (await c.post("/api/v1/auth/register", json={"username": other, "display_name": "Other User", "pin": "4321"})).status_code == 201

            # 15 wrong attempts trigger 429 on 16th attempt
            for _ in range(15):
                r = await c.post("/api/v1/auth/login", json={"username": uname, "pin": "0000"})
                assert r.status_code == 401
            blocked = await c.post("/api/v1/auth/login", json={"username": uname, "pin": "4321"})
            assert blocked.status_code == 429
            assert "Retry-After" in blocked.headers

            # Different username is unaffected
            ok_other = await c.post("/api/v1/auth/login", json={"username": other, "pin": "4321"})
            assert ok_other.status_code == 200
    finally:
        clear_login_rate_limits()


@pytest.mark.asyncio
async def test_s8_postgres_tz_naive_session_timestamps_and_advisory_locks():
    exp = session_expires_at()
    assert exp.tzinfo is None

    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        reg = await c.post("/api/v1/auth/register", json={"username": f"pg_{tag}", "display_name": "PG Naive", "pin": "1234"})
        assert reg.status_code == 201
        tok = reg.json()["token"]
        g = await c.post("/api/v1/auth/guest")
        assert g.status_code == 200
        gtok = g.json()["token"]

    async with async_session_maker() as db:
        for t in (tok, gtok):
            sess = (await db.execute(select(UserSession).where(UserSession.token == t))).scalars().first()
            assert sess is not None
            assert sess.created_at.tzinfo is None
            assert sess.expires_at.tzinfo is None

    init_src = inspect.getsource(init_db_mod._pg_startup_lock)
    maint_src = inspect.getsource(_orchestration_maintenance_loop)
    assert "pg_advisory_lock" in init_src and "pg_advisory_unlock" in init_src
    assert "_pg_startup_lock" in inspect.getsource(init_db_mod.init_db)
    assert "pg_try_advisory_xact_lock" in maint_src


def test_s8_production_settings_hardening_and_seed_checksum_audit():
    prod_s = Settings(
        ENVIRONMENT="production",
        DEBUG=True,
        ALLOW_COUNTER_OVERRIDE=True,
    )
    assert prod_s.DEBUG is False
    assert prod_s.ALLOW_COUNTER_OVERRIDE is False
    assert prod_s.counter_override_enabled is False
    assert prod_s.should_seed_demo_accounts is False

    valid = [p["barcode"] for p in SEED_PRODUCTS if _is_valid_gs1_check_digit(p["barcode"])]
    invalid = [p["barcode"] for p in SEED_PRODUCTS if not _is_valid_gs1_check_digit(p["barcode"])]
    assert len(valid) == 13
    assert len(invalid) == 10


@pytest.mark.asyncio
async def test_s8_security_headers_health_metrics_and_offline_vendor_bundle():
    async with _client() as c:
        h = await c.get("/health", headers={"X-Request-ID": "s8-check-001"})
        assert h.status_code == 200
        assert h.headers.get("x-request-id") == "s8-check-001"
        assert h.headers.get("x-frame-options") == "DENY"
        assert h.headers.get("x-content-type-options") == "nosniff"
        assert h.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
        assert "camera=*" in h.headers.get("permissions-policy", "")
        hdata = h.json()
        assert "ws_active_clients" in hdata and hdata["ws_mode"] == "in_memory_single_worker"

        vendor_js = await c.get("/static/vendor/html5-qrcode.min.js")
        assert vendor_js.status_code == 200
        assert "Html5Qrcode" in vendor_js.text

    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    staff_html = (REPO_ROOT / "frontend" / "staff.html").read_text(encoding="utf-8")
    assert '<script src="/static/vendor/html5-qrcode.min.js"></script>' in index_html
    assert '<script src="/static/vendor/html5-qrcode.min.js"></script>' in staff_html
    assert "<script defer src=" in index_html


@pytest.mark.asyncio
async def test_s8_prod_unhandled_error_hides_stack_and_secret():
    with patch.object(settings, "ENVIRONMENT", "production"):
        with patch("app.api.v1.endpoints.products.find_active_product_by_barcode", side_effect=RuntimeError("secret=topsecret_db_pw crashed")):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as c:
                r = await c.get("/api/v1/products/barcode/8901719128608")
                assert r.status_code == 500
                body = r.json()
                assert body["detail"] == "Internal server error."
                assert "topsecret_db_pw" not in r.text
                assert "request_id" in body
