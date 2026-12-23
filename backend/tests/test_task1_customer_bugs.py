"""Regression tests for Task 1 customer bugs (Bugs 3, 6, 8, 9) and clean customer UI."""
import uuid
import pytest
import httpx

from app.main import app
from app.services.websocket_manager import ws_manager


@pytest.mark.asyncio
async def test_bug3_each_guest_gets_unique_identity_and_isolated_orders():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        g1 = (await client.post("/api/v1/auth/guest")).json()
        g2 = (await client.post("/api/v1/auth/guest")).json()

        assert g1["user_id"] != g2["user_id"]
        assert g1["username"] != g2["username"]

        g1_headers = {"Authorization": f"Bearer {g1['token']}"}
        g2_headers = {"Authorization": f"Bearer {g2['token']}"}

        order_res = await client.post(
            "/api/v1/orders",
            json={
                "payment_method": "UPI",
                "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 1}],
            },
            headers=g1_headers,
        )
        assert order_res.status_code == 201
        order_num = order_res.json()["order_number"]

        g2_history = await client.get("/api/v1/customer/orders", headers=g2_headers)
        assert g2_history.status_code == 200
        assert all(o["order_number"] != order_num for o in g2_history.json())

        g2_detail = await client.get(f"/api/v1/orders/{order_num}", headers=g2_headers)
        assert g2_detail.status_code == 403

        g2_cust_detail = await client.get(f"/api/v1/customer/orders/{order_num}", headers=g2_headers)
        assert g2_cust_detail.status_code == 403


@pytest.mark.asyncio
async def test_bug3_guest_cannot_change_pin():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        g = (await client.post("/api/v1/auth/guest")).json()
        res = await client.post(
            "/api/v1/auth/change-pin",
            json={"current_pin": "1234", "new_pin": "9999"},
            headers={"Authorization": f"Bearer {g['token']}"},
        )
        assert res.status_code == 403


@pytest.mark.asyncio
async def test_bug6_stock_updated_broadcast_matches_db_stock(admin_auth_headers, customer_auth_headers):
    captured = []
    orig = ws_manager.broadcast_global

    async def spy(msg):
        captured.append(msg)

    ws_manager.broadcast_global = spy
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            await client.put(
                "/api/v1/admin/products/8901719128608",
                json={"name": "Parle-G Royale", "price": 25.0, "stock_qty": 100},
                headers=admin_auth_headers,
            )
            captured.clear()

            res = await client.post(
                "/api/v1/orders",
                json={
                    "payment_method": "UPI",
                    "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 3}],
                },
                headers=customer_auth_headers,
            )
            assert res.status_code == 201

            db_stock = (await client.get("/api/v1/products/barcode/8901719128608")).json()["stock_qty"]
            stock_msgs = [
                p["stock_qty"]
                for m in captured
                if m.event == "STOCK_UPDATED"
                for p in m.data.get("products", [])
                if p.get("barcode") == "8901719128608"
            ]
            assert db_stock == 97
            assert stock_msgs == [97]
    finally:
        ws_manager.broadcast_global = orig


@pytest.mark.asyncio
async def test_bug8_cart_totals_match_server_order_totals(customer_auth_headers):
    cart_id = f"cart_tot_{uuid.uuid4().hex[:8]}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cart_res = await client.post(
            f"/api/v1/carts/{cart_id}/items",
            json={"barcode": "8901719128608", "quantity": 3},
            headers=customer_auth_headers,
        )
        assert cart_res.status_code == 200
        cart = cart_res.json()

        order_res = await client.post(
            "/api/v1/orders",
            json={
                "payment_method": "UPI",
                "cart_id": cart_id,
                "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 3}],
            },
            headers=customer_auth_headers,
        )
        assert order_res.status_code == 201
        order = order_res.json()

        assert cart["subtotal"] == order["subtotal"] == 75.0
        assert cart["tax_amount"] == order["tax_amount"] == 3.75
        assert cart["discount_amount"] == order["discount_amount"] == 15.0
        assert cart["total_amount"] == order["total_amount"] == 63.75


@pytest.mark.asyncio
async def test_bug9_idempotency_key_cannot_leak_another_users_order():
    shared_key = f"idemp_{uuid.uuid4().hex[:10]}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        u1 = (await client.post("/api/v1/auth/register", json={"username": f"u1_{uuid.uuid4().hex[:6]}", "display_name": "User One", "pin": "1234"})).json()
        u2 = (await client.post("/api/v1/auth/register", json={"username": f"u2_{uuid.uuid4().hex[:6]}", "display_name": "User Two", "pin": "5678"})).json()

        res1 = await client.post(
            "/api/v1/orders",
            json={
                "payment_method": "UPI",
                "idempotency_key": shared_key,
                "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 1}],
            },
            headers={"Authorization": f"Bearer {u1['token']}"},
        )
        assert res1.status_code == 201

        res2 = await client.post(
            "/api/v1/orders",
            json={
                "payment_method": "UPI",
                "idempotency_key": shared_key,
                "items": [{"product_barcode": "8901063029255", "product_name": "JimJam", "unit_price": 20.0, "quantity": 1}],
            },
            headers={"Authorization": f"Bearer {u2['token']}"},
        )
        assert res2.status_code == 409


@pytest.mark.asyncio
async def test_customer_ui_cleanliness_and_guards():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        html = (await client.get("/shop")).text

        # Bug 8: must not round GST to whole rupees in frontend JS
        assert "Math.round(subtotal * 0.05)" not in html
        # Bug 9: checkout must send idempotency key
        assert "X-Idempotency-Key" in html
        assert "idempotency_key" in html
        # Demo payment must be clearly labeled
        assert "DEMO PAYMENT" in html.upper() or "Demo Payment" in html
        # Must not put session token in QR image URL query string
        assert "/qr-image${tokenParam}" not in html
        assert "qr-image?token=" not in html
        # No hardcoded fallback overwriting live API failures
        assert "const localItem = DEMO_CATALOG_ITEMS.find" not in html
        # Offline handling present
        assert "online" in html and "offline" in html
        # Demo helper controls hidden by default (only enabled in development mode)
        assert 'class="dev-only"' in html or "dev-only" in html
        assert "environment === 'development'" in html
