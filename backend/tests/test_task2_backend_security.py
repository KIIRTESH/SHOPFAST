"""Regression tests for Task 2 backend bugs (Bugs 1, 2, 4, 5, 7, 10)."""
import ssl
import uuid
import pytest
import httpx
from unittest.mock import patch
from sqlalchemy import select
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import app
from app.core.config import Settings
from app.db.init_db import init_db
from app.models.product import Product
from app.models.user import User
from app.schemas.ws import WebSocketMessage
from app.services.websocket_manager import ws_manager


def test_bug2_postgres_url_strips_asyncpg_incompatible_params_and_keeps_ssl():
    url = "postgresql://user:pass@ep-cool.neon.tech/neondb?sslmode=require&channel_binding=require"
    s = Settings(DATABASE_URL=url)
    assert s.DATABASE_URL.startswith("postgresql+asyncpg://")
    assert "sslmode=" not in s.DATABASE_URL
    assert "channel_binding=" not in s.DATABASE_URL

    from app.db.session import build_connect_args
    args = build_connect_args(url)
    assert "ssl" in args
    assert isinstance(args["ssl"], ssl.SSLContext) or args["ssl"] == "require"


@pytest.mark.asyncio
async def test_bug1_init_db_skips_redundant_alters_and_has_no_sqlite_datetime():
    import inspect
    from app.db import init_db as init_db_mod
    src = inspect.getsource(init_db_mod.init_db)
    assert "DATETIME" not in src
    assert "begin_nested" in src
    assert "get_columns" in src


@pytest.mark.asyncio
async def test_bug4_websockets_require_auth_and_enforce_role_and_ownership(customer_auth_headers):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Create two customers + one order for customer 1 at Counter 02
        u1 = (await client.post("/api/v1/auth/register", json={"username": f"ws_u1_{uuid.uuid4().hex[:6]}", "display_name": "WS One", "pin": "1234"})).json()
        u2 = (await client.post("/api/v1/auth/register", json={"username": f"ws_u2_{uuid.uuid4().hex[:6]}", "display_name": "WS Two", "pin": "1234"})).json()
        ord_res = await client.post(
            "/api/v1/orders",
            json={
                "payment_method": "UPI",
                "preferred_counter": "02",
                "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 1}],
            },
            headers={"Authorization": f"Bearer {u1['token']}"},
        )
        assert ord_res.status_code == 201
        order_num = ord_res.json()["order_number"]
        staff01 = (await client.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234"})).json()["token"]

    tc = TestClient(app)

    # Anonymous rejected on all channels
    for path in ["/api/v1/ws/store-overview", f"/api/v1/ws/order/{order_num}", "/api/v1/ws/counter/01", "/api/v1/ws"]:
        with pytest.raises(WebSocketDisconnect) as exc:
            with tc.websocket_connect(path):
                pass
        assert exc.value.code == 1008, f"Expected 1008 for anonymous {path}"

    # Customer rejected on counter channel
    with pytest.raises(WebSocketDisconnect) as exc:
        with tc.websocket_connect(f"/api/v1/ws/counter/01?token={u1['token']}"):
            pass
    assert exc.value.code == 1008

    # Customer 2 rejected on Customer 1's order channel
    with pytest.raises(WebSocketDisconnect) as exc:
        with tc.websocket_connect(f"/api/v1/ws/order/{order_num}?token={u2['token']}"):
            pass
    assert exc.value.code == 1008

    # Staff01 rejected on Counter 02 order channel
    with pytest.raises(WebSocketDisconnect) as exc:
        with tc.websocket_connect(f"/api/v1/ws/order/{order_num}?token={staff01}"):
            pass
    assert exc.value.code == 1008

    # Customer 1 allowed on store-overview and own order channel
    with tc.websocket_connect(f"/api/v1/ws/store-overview?token={u1['token']}") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == '{"event":"pong"}'

    with tc.websocket_connect(f"/api/v1/ws/order/{order_num}?token={u1['token']}") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == '{"event":"pong"}'


@pytest.mark.asyncio
async def test_bug4_order_events_never_broadcast_to_global():
    sent_channels = []
    orig = ws_manager.broadcast_to_channel

    async def spy(channel, message):
        sent_channels.append(channel)

    ws_manager.broadcast_to_channel = spy
    try:
        await ws_manager.broadcast_order_event(
            order_number="FS-TEST01",
            counter_number="01",
            message=WebSocketMessage(event="NEW_ORDER_ASSIGNED", counter_number="01", data={"order_number": "FS-TEST01"}),
        )
        assert "global" not in sent_channels
        assert "admin" in sent_channels
        assert "counter:01" in sent_channels
        assert "order:FS-TEST01" in sent_channels
    finally:
        ws_manager.broadcast_to_channel = orig


@pytest.mark.asyncio
async def test_bug5_staff_cannot_create_or_reprice_products():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        staff01 = (await client.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234"})).json()["token"]
        admin = (await client.post("/api/v1/auth/login", json={"username": "admin", "pin": "1234"})).json()["token"]

        before = (await client.get("/api/v1/products/barcode/8901719128608")).json()["price"]
        denied = await client.post(
            "/api/v1/products",
            json={"barcode": "8901719128608", "name": "HACKED", "price": 1.0, "stock_qty": 999},
            headers={"Authorization": f"Bearer {staff01}"},
        )
        assert denied.status_code == 403
        after = (await client.get("/api/v1/products/barcode/8901719128608")).json()["price"]
        assert after == before

        allowed = await client.post(
            "/api/v1/products",
            json={"barcode": "8901719128608", "name": "Parle-G Royale", "price": 25.0, "stock_qty": 100},
            headers={"Authorization": f"Bearer {admin}"},
        )
        assert allowed.status_code == 201


@pytest.mark.asyncio
async def test_bug7_restart_preserves_admin_product_and_staff_edits(admin_auth_headers):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        upd = await client.put(
            "/api/v1/admin/products/8901063029255",
            json={"name": "Custom JimJam", "price": 99.0, "is_active": False},
            headers=admin_auth_headers,
        )
        assert upd.status_code == 200

        staff_list = (await client.get("/api/v1/admin/staff", headers=admin_auth_headers)).json()
        staff04 = next(s for s in staff_list if s["username"] == "staff04")
        await client.patch(
            f"/api/v1/admin/staff/{staff04['id']}",
            json={"display_name": "Updated Staff 04", "is_active": False},
            headers=admin_auth_headers,
        )

        # Simulate app restart
        await init_db(reset_stock=False)

        prod_after = (await client.get("/api/v1/admin/products?search=8901063029255", headers=admin_auth_headers)).json()[0]
        assert prod_after["name"] == "Custom JimJam"
        assert prod_after["price"] == 99.0
        assert prod_after["is_active"] is False

        staff_after = next(s for s in (await client.get("/api/v1/admin/staff", headers=admin_auth_headers)).json() if s["username"] == "staff04")
        assert staff_after["display_name"] == "Updated Staff 04"
        assert staff_after["is_active"] is False

        # Restore fixtures for subsequent tests
        await client.put(
            "/api/v1/admin/products/8901063029255",
            json={"name": "JimJam", "price": 20.0, "is_active": True},
            headers=admin_auth_headers,
        )
        await client.patch(
            f"/api/v1/admin/staff/{staff04['id']}",
            json={"display_name": "Counter 04 Staff", "is_active": True},
            headers=admin_auth_headers,
        )


@pytest.mark.asyncio
async def test_bug10_counters_and_queue_require_proper_auth(admin_auth_headers, customer_auth_headers):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Anonymous requests must be rejected
        assert (await client.get("/api/v1/counters")).status_code == 401
        assert (await client.get("/api/v1/counters/01/metrics")).status_code == 401
        assert (await client.post("/api/v1/queue/allocate", json={"customer_name": "Anon", "items_count": 2})).status_code == 401
        assert (await client.get("/api/v1/queue/counter/01")).status_code == 401

        # Customer can list counters, but revenue must be masked (0.0)
        cust_counters = await client.get("/api/v1/counters", headers=customer_auth_headers)
        assert cust_counters.status_code == 200
        assert all(c["counter_revenue"] == 0.0 for c in cust_counters.json())

        # Customer cannot view staff counter metrics or queue tickets
        assert (await client.get("/api/v1/counters/01/metrics", headers=customer_auth_headers)).status_code == 403
        assert (await client.get("/api/v1/queue/counter/01", headers=customer_auth_headers)).status_code == 403

        # Staff01 cannot view Counter 02 metrics/queue, can view Counter 01
        staff01 = (await client.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234"})).json()["token"]
        s1_h = {"Authorization": f"Bearer {staff01}"}
        assert (await client.get("/api/v1/counters/02/metrics", headers=s1_h)).status_code == 403
        assert (await client.get("/api/v1/queue/counter/02", headers=s1_h)).status_code == 403
        assert (await client.get("/api/v1/counters/01/metrics", headers=s1_h)).status_code == 200
        assert (await client.get("/api/v1/queue/counter/01", headers=s1_h)).status_code == 200

        # Authenticated customer can allocate queue ticket
        alloc = await client.post("/api/v1/queue/allocate", json={"customer_name": "Shopper", "items_count": 2}, headers=customer_auth_headers)
        assert alloc.status_code == 200
        # Admin can view counters with revenue
        adm_counters = await client.get("/api/v1/counters", headers=admin_auth_headers)
        assert adm_counters.status_code == 200
