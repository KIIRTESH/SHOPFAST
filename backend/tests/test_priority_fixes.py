import asyncio
import json
import logging
import uuid
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from starlette.websockets import WebSocketDisconnect

from app.db.session import async_session_maker
from app.main import app, _TokenRedactionFilter
from app.models.cart import CartItem
from app.models.product import Product
from app.services.websocket_manager import ws_manager


async def _register_customer(client: httpx.AsyncClient, prefix: str = "pf") -> dict:
    username = f"{prefix}_{uuid.uuid4().hex[:8]}"
    resp = await client.post(
        "/api/v1/auth/register",
        json={"username": username, "display_name": f"Test {username}", "pin": "4321"},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return {"username": username, "token": data["token"], "headers": {"Authorization": f"Bearer {data['token']}"}}


async def _login(client: httpx.AsyncClient, username: str, pin: str = "1234", portal: str | None = None) -> dict:
    payload = {"username": username, "pin": pin}
    if portal:
        payload["portal"] = portal
    resp = await client.post("/api/v1/auth/login", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return {"username": username, "token": data["token"], "headers": {"Authorization": f"Bearer {data['token']}"}}


async def _get_stocked_barcodes(client: httpx.AsyncClient, count: int = 5, min_stock: int = 15) -> list[str]:
    resp = await client.get("/api/v1/products", params={"limit": 50})
    assert resp.status_code == 200, resp.text
    barcodes = [p["barcode"] for p in resp.json() if p["stock_qty"] >= min_stock]
    assert len(barcodes) >= count, f"Need at least {count} products with stock >= {min_stock}"
    return barcodes[:count]


# ---------------------------------------------------------------------------
# BUG-001: Concurrent cart updates
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bug001_concurrent_add_same_product_no_lost_updates():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_same")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=15))[0]
        cart_id = f"cart_same_{uuid.uuid4().hex[:8]}"

        responses = await asyncio.gather(*[
            client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 1}, headers=cust["headers"])
            for _ in range(10)
        ])
        assert [r.status_code for r in responses] == [200] * 10

        cart_res = await client.get(f"/api/v1/carts/{cart_id}", headers=cust["headers"])
        assert cart_res.status_code == 200
        items = cart_res.json()["items"]
        assert len(items) == 1
        assert items[0]["product_barcode"] == barcode
        assert items[0]["quantity"] == 10


@pytest.mark.asyncio
async def test_bug001_concurrent_add_different_products():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_diff")
        barcodes = await _get_stocked_barcodes(client, count=5, min_stock=10)
        cart_id = f"cart_diff_{uuid.uuid4().hex[:8]}"

        responses = await asyncio.gather(*[
            client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": bc, "quantity": 1}, headers=cust["headers"])
            for bc in barcodes
        ])
        assert [r.status_code for r in responses] == [200] * 5

        cart_res = await client.get(f"/api/v1/carts/{cart_id}", headers=cust["headers"])
        items = cart_res.json()["items"]
        assert len(items) == 5
        assert {i["product_barcode"]: i["quantity"] for i in items} == {bc: 1 for bc in barcodes}


@pytest.mark.asyncio
async def test_bug001_concurrent_patch_quantity_updates():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_patch")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=15))[0]
        cart_id = f"cart_patch_{uuid.uuid4().hex[:8]}"

        init_res = await client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 1}, headers=cust["headers"])
        assert init_res.status_code == 200

        targets = [2, 3, 4, 5, 6, 7]
        responses = await asyncio.gather(*[
            client.patch(f"/api/v1/carts/{cart_id}/items/{barcode}", json={"quantity": q}, headers=cust["headers"])
            for q in targets
        ])
        assert [r.status_code for r in responses] == [200] * len(targets)

        cart_res = await client.get(f"/api/v1/carts/{cart_id}", headers=cust["headers"])
        items = cart_res.json()["items"]
        assert len(items) == 1
        assert items[0]["quantity"] in targets


@pytest.mark.asyncio
async def test_bug001_integrity_conflict_recovers_with_atomic_increment(monkeypatch):
    """Simulate a unique-constraint race right before CartItem INSERT and verify recovery."""
    import app.api.v1.endpoints.carts as carts_mod

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_int")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=15))[0]
        cart_id = f"cart_int_{uuid.uuid4().hex[:8]}"

        # Ensure cart row exists before triggering insert conflict
        assert (await client.get(f"/api/v1/carts/{cart_id}", headers=cust["headers"])).status_code == 200

        async with async_session_maker() as db:
            prod = (await db.execute(select(Product).where(Product.barcode == barcode))).scalars().first()
            prod_id, prod_name, prod_price, prod_cat, prod_icon = (
                prod.id, prod.name, prod.price, prod.category, prod.icon
            )

        # Pre-insert the conflicting row, then make the first UPDATE and SELECT miss
        # so execution reaches the INSERT savepoint, hits IntegrityError, and retries UPDATE.
        async with async_session_maker() as db:
            db.add(CartItem(
                cart_id=cart_id,
                product_id=prod_id,
                product_barcode=barcode,
                product_name=prod_name,
                unit_price=prod_price,
                quantity=2,
                category=prod_cat,
                icon=prod_icon,
            ))
            await db.commit()

        from sqlalchemy.ext.asyncio import AsyncSession
        orig_execute = AsyncSession.execute
        skipped_update = {"done": False}
        skipped_select = {"done": False}

        class _NullScalarResult:
            def scalar_one_or_none(self):
                return None

        async def flaky_execute(self, statement, *args, **kwargs):
            sql = str(statement)
            if not skipped_update["done"] and sql.lstrip().upper().startswith("UPDATE CART_ITEMS"):
                skipped_update["done"] = True
                return _NullScalarResult()
            if skipped_update["done"] and not skipped_select["done"] and "SELECT cart_items.quantity" in sql:
                skipped_select["done"] = True
                return _NullScalarResult()
            return await orig_execute(self, statement, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "execute", flaky_execute)

        resp = await client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 1}, headers=cust["headers"])
        assert resp.status_code == 200, resp.text
        assert skipped_update["done"] and skipped_select["done"]
        items = resp.json()["items"]
        assert len(items) == 1
        assert items[0]["quantity"] == 3


@pytest.mark.asyncio
async def test_bug001_stock_limit_and_rollback_under_concurrency():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_stk")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=15))[0]
        async with async_session_maker() as db:
            prod = (await db.execute(select(Product).where(Product.barcode == barcode))).scalars().first()
            prod.stock_qty = 3
            await db.commit()

        cart_id = f"cart_stk_{uuid.uuid4().hex[:8]}"
        responses = await asyncio.gather(*[
            client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 1}, headers=cust["headers"])
            for _ in range(5)
        ])
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [200, 200, 200, 400, 400], statuses

        # Exceeding stock rolls back without altering the existing quantity of 3
        over_res = await client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 2}, headers=cust["headers"])
        assert over_res.status_code == 400
        cart_res = await client.get(f"/api/v1/carts/{cart_id}", headers=cust["headers"])
        assert cart_res.json()["items"][0]["quantity"] == 3


@pytest.mark.asyncio
async def test_bug001_sqlalchemy_error_returns_503_and_rolls_back(monkeypatch):
    import app.api.v1.endpoints.carts as carts_mod

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_err")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=10))[0]
        cart_id = f"cart_err_{uuid.uuid4().hex[:8]}"

        async def fail_ensure(db, cid, user):
            raise OperationalError("UPDATE", {}, Exception("database is locked"))

        monkeypatch.setattr(carts_mod, "_ensure_cart_for_mutation", fail_ensure)
        resp = await client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 1}, headers=cust["headers"])
        assert resp.status_code == 503


# ---------------------------------------------------------------------------
# BUG-002: Authorized cart WebSocket endpoint & token log redaction
# ---------------------------------------------------------------------------

def test_bug002_cart_ws_authorization_and_live_updates():
    tc = TestClient(app)

    def reg(prefix: str) -> dict:
        uname = f"{prefix}_{uuid.uuid4().hex[:8]}"
        r = tc.post("/api/v1/auth/register", json={"username": uname, "display_name": uname, "pin": "4321"})
        assert r.status_code == 201, r.text
        tok = r.json()["token"]
        return {"username": uname, "token": tok, "headers": {"Authorization": f"Bearer {tok}"}}

    def login(username: str, portal: str) -> str:
        r = tc.post("/api/v1/auth/login", json={"username": username, "pin": "1234", "portal": portal})
        assert r.status_code == 200, r.text
        return r.json()["token"]

    owner = reg("ws_owner")
    other = reg("ws_other")
    staff_tok = login("staff01", "staff")
    admin_tok = login("admin", "admin")

    barcode = tc.get("/api/v1/products", params={"limit": 10}).json()[0]["barcode"]
    cart_id = f"cart_ws_{uuid.uuid4().hex[:8]}"

    # Nonexistent cart rejected even for authenticated customer
    with pytest.raises(WebSocketDisconnect) as exc:
        with tc.websocket_connect(f"/api/v1/ws/cart/{cart_id}?token={owner['token']}"):
            pass
    assert exc.value.code == 1008

    # Create cart via GET
    assert tc.get(f"/api/v1/carts/{cart_id}", headers=owner["headers"]).status_code == 200

    # Unauthorized connections rejected on both /ws/cart/{cart_id} and /ws?cart_id=...
    denied_urls = [
        f"/api/v1/ws/cart/{cart_id}",
        f"/api/v1/ws/cart/{cart_id}?token=badtoken",
        f"/api/v1/ws/cart/{cart_id}?token={other['token']}",
        f"/api/v1/ws/cart/{cart_id}?token={staff_tok}",
        f"/api/v1/ws?cart_id={cart_id}&token={other['token']}",
        f"/api/v1/ws?cart_id={cart_id}&token={staff_tok}",
    ]
    for url in denied_urls:
        with pytest.raises(WebSocketDisconnect) as exc:
            with tc.websocket_connect(url):
                pass
        assert exc.value.code == 1008, f"Expected 1008 for {url}"

    # store_admin allowed
    with tc.websocket_connect(f"/api/v1/ws/cart/{cart_id}?token={admin_tok}") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == '{"event":"pong"}'

    # Owner receives CART_UPDATED on POST, PATCH, DELETE without duplicate delivery
    channel = f"cart:{cart_id}"
    with tc.websocket_connect(f"/api/v1/ws/cart/{cart_id}?token={owner['token']}") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == '{"event":"pong"}'

        assert tc.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 2}, headers=owner["headers"]).status_code == 200
        ev1 = json.loads(ws.receive_text())
        assert ev1["event"] == "CART_UPDATED"
        assert ev1["data"]["cart_id"] == cart_id
        assert ev1["data"]["items_count"] == 1

        assert tc.patch(f"/api/v1/carts/{cart_id}/items/{barcode}", json={"quantity": 3}, headers=owner["headers"]).status_code == 200
        ev2 = json.loads(ws.receive_text())
        assert ev2["event"] == "CART_UPDATED"
        assert ev2["data"]["cart_id"] == cart_id

        assert tc.delete(f"/api/v1/carts/{cart_id}/items/{barcode}", headers=owner["headers"]).status_code == 200
        ev3 = json.loads(ws.receive_text())
        assert ev3["event"] == "CART_UPDATED"
        assert ev3["data"]["items_count"] == 0

    # Disconnected socket is cleaned up
    assert ws_manager.get_channel_count(channel) == 0

    # Reconnect via unified /ws?cart_id=... receives next update cleanly
    with tc.websocket_connect(f"/api/v1/ws?cart_id={cart_id}&token={owner['token']}") as ws:
        assert tc.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 1}, headers=owner["headers"]).status_code == 200
        ev = json.loads(ws.receive_text())
        assert ev["event"] == "CART_UPDATED"
        assert ev["data"]["items_count"] == 1
    assert ws_manager.get_channel_count(channel) == 0


def test_bug002_token_redaction_filter():
    flt = _TokenRedactionFilter()
    secret = "a1b2c3d4e5f6" * 5

    rec_tuple = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:9999", "GET", f"/api/v1/ws/cart/c1?token={secret}&v=1", "1.1", 101),
        None,
    )
    assert flt.filter(rec_tuple) is True
    rendered_tuple = rec_tuple.getMessage()
    assert secret not in rendered_tuple
    assert "token=[REDACTED]&v=1" in rendered_tuple

    rec_msg = logging.LogRecord(
        "uvicorn.error", logging.INFO, "", 0,
        f"connection rejected /api/v1/ws/cart/c1?token={secret}", None, None,
    )
    assert flt.filter(rec_msg) is True
    assert secret not in rec_msg.getMessage()
    assert "token=[REDACTED]" in rec_msg.getMessage()

    rec_dict = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0,
        "path=%(path)s", ({"path": f"/ws?access_token={secret}"},), None,
    )
    assert flt.filter(rec_dict) is True
    assert secret not in rec_dict.getMessage()
    assert "access_token=[REDACTED]" in rec_dict.getMessage()


# ---------------------------------------------------------------------------
# BUG-003: Invalid cart quantities rejected
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bug003_post_cart_rejects_invalid_quantities():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_qty")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=10))[0]
        cart_id = f"cart_qty_{uuid.uuid4().hex[:8]}"

        for bad_qty in (0, -1, -5, 1.5, "2", True, False, None):
            resp = await client.post(
                f"/api/v1/carts/{cart_id}/items",
                json={"barcode": barcode, "quantity": bad_qty},
                headers=cust["headers"],
            )
            assert resp.status_code == 422, f"Expected 422 for qty={bad_qty!r}, got {resp.status_code}: {resp.text}"

        # Cart must still be empty (nothing coerced to +1)
        cart_res = await client.get(f"/api/v1/carts/{cart_id}", headers=cust["headers"])
        assert cart_res.status_code == 200
        assert cart_res.json()["items"] == []

        # Valid positive ints still work
        ok = await client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 2}, headers=cust["headers"])
        assert ok.status_code == 200
        assert ok.json()["items"][0]["quantity"] == 2


@pytest.mark.asyncio
async def test_bug003_patch_cart_rejects_negative_and_invalid_types_allows_zero_delete():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register_customer(client, "c_pqty")
        barcode = (await _get_stocked_barcodes(client, count=1, min_stock=10))[0]
        cart_id = f"cart_pqty_{uuid.uuid4().hex[:8]}"

        assert (await client.post(f"/api/v1/carts/{cart_id}/items", json={"barcode": barcode, "quantity": 2}, headers=cust["headers"])).status_code == 200

        for bad_qty in (-1, -5, 1.5, "2", True, False, None):
            resp = await client.patch(
                f"/api/v1/carts/{cart_id}/items/{barcode}",
                json={"quantity": bad_qty},
                headers=cust["headers"],
            )
            assert resp.status_code == 422, f"Expected 422 for PATCH qty={bad_qty!r}, got {resp.status_code}"

        # Intentional UI delete shorthand: PATCH quantity=0 removes the item
        del_res = await client.patch(
            f"/api/v1/carts/{cart_id}/items/{barcode}",
            json={"quantity": 0},
            headers=cust["headers"],
        )
        assert del_res.status_code == 200
        assert del_res.json()["items"] == []


# ---------------------------------------------------------------------------
# BUG-004: Zero, negative, missing, and malformed product prices rejected
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bug004_admin_create_and_update_reject_invalid_prices():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        admin = await _login(client, "admin", portal="admin")
        bad_prices = [0, 0.0, -0.01, -50.0, "abc", True, False, None]
        raw_bad_payloads = [
            '{"barcode":"999000999001","name":"NaN Item","price":NaN,"stock_qty":5}',
            '{"barcode":"999000999002","name":"Inf Item","price":Infinity,"stock_qty":5}',
            '{"barcode":"999000999003","name":"Missing Price","stock_qty":5}',
        ]

        for idx, bad_price in enumerate(bad_prices):
            bc = f"999000888{idx:03d}"
            resp = await client.post(
                "/api/v1/admin/products",
                json={"barcode": bc, "name": "Bad Price", "price": bad_price, "stock_qty": 5},
                headers=admin["headers"],
            )
            assert resp.status_code == 422, f"Expected 422 for create price={bad_price!r}, got {resp.status_code}: {resp.text}"

        for raw in raw_bad_payloads:
            resp = await client.post(
                "/api/v1/admin/products",
                content=raw,
                headers={**admin["headers"], "Content-Type": "application/json"},
            )
            assert resp.status_code == 422, f"Expected 422 for raw={raw}, got {resp.status_code}"

        # Confirm none were stored
        async with async_session_maker() as db:
            stored = (await db.execute(select(Product).where(Product.barcode.like("999000%")))).scalars().all()
            assert stored == []

        # Valid create succeeds
        valid_bc = f"999111{uuid.uuid4().hex[:6]}"
        ok = await client.post(
            "/api/v1/admin/products",
            json={"barcode": valid_bc, "name": "Valid Item", "price": 19.50, "stock_qty": 5},
            headers=admin["headers"],
        )
        assert ok.status_code == 201, ok.text
        assert ok.json()["price"] == 19.50

        # Invalid updates rejected and keep original price
        for bad_price in (0, 0.0, -5.0, "abc", True, False):
            r_upd = await client.put(
                f"/api/v1/admin/products/{valid_bc}",
                json={"price": bad_price},
                headers=admin["headers"],
            )
            assert r_upd.status_code == 422, f"Expected 422 for update price={bad_price!r}, got {r_upd.status_code}"

        r_upd_nan = await client.put(
            f"/api/v1/admin/products/{valid_bc}",
            content='{"price":NaN}',
            headers={**admin["headers"], "Content-Type": "application/json"},
        )
        assert r_upd_nan.status_code == 422

        r_upd_ok = await client.put(
            f"/api/v1/admin/products/{valid_bc}",
            json={"price": 22.75},
            headers=admin["headers"],
        )
        assert r_upd_ok.status_code == 200
        assert r_upd_ok.json()["price"] == 22.75


@pytest.mark.asyncio
async def test_bug004_products_post_rejects_invalid_prices():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        admin = await _login(client, "admin", portal="admin")
        for idx, bad_price in enumerate((0, 0.0, -1.0, "abc", True, False, None)):
            resp = await client.post(
                "/api/v1/products",
                json={"barcode": f"999222777{idx:03d}", "name": "Bad", "price": bad_price, "stock_qty": 5},
                headers=admin["headers"],
            )
            assert resp.status_code == 422, f"Expected 422 for POST /products price={bad_price!r}, got {resp.status_code}"

        for raw in (
            '{"barcode":"999222777901","name":"NaN","price":NaN,"stock_qty":5}',
            '{"barcode":"999222777902","name":"Inf","price":Infinity,"stock_qty":5}',
            '{"barcode":"999222777903","name":"Missing","stock_qty":5}',
        ):
            resp = await client.post(
                "/api/v1/products",
                content=raw,
                headers={**admin["headers"], "Content-Type": "application/json"},
            )
            assert resp.status_code == 422

        valid_bc = f"999333{uuid.uuid4().hex[:6]}"
        ok = await client.post(
            "/api/v1/products",
            json={"barcode": valid_bc, "name": "Good", "price": 15.0, "stock_qty": 5},
            headers=admin["headers"],
        )
        assert ok.status_code == 201
        assert ok.json()["price"] == 15.0
