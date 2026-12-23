"""Tests for remaining Step 0 fixes: EAN-13 cart/order lookup parity and customer auth reuse."""
import inspect
import uuid
import pytest
import httpx

from app.main import app


@pytest.mark.asyncio
async def test_ean13_13digit_barcode_works_in_cart_and_order(customer_auth_headers):
    # Amul Taaza Milk 1L is seeded as 12-digit barcode "890103038384"
    scanned_13 = "8901030383849"
    cart_id = f"cart_ean_{uuid.uuid4().hex[:8]}"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Product lookup already accepts 13-digit EAN-13
        p_res = await client.get(f"/api/v1/products/barcode/{scanned_13}")
        assert p_res.status_code == 200
        assert p_res.json()["barcode"] == "890103038384"
        stock_before = p_res.json()["stock_qty"]

        # Cart add must also resolve the 13-digit barcode to the canonical product
        cart_res = await client.post(
            f"/api/v1/carts/{cart_id}/items",
            json={"barcode": scanned_13, "quantity": 1},
            headers=customer_auth_headers,
        )
        assert cart_res.status_code == 200
        assert cart_res.json()["items"][0]["product_barcode"] == "890103038384"

        # Order creation must also resolve and decrement the canonical product's stock
        order_res = await client.post(
            "/api/v1/orders",
            json={
                "payment_method": "UPI",
                "cart_id": cart_id,
                "items": [
                    {
                        "product_barcode": scanned_13,
                        "product_name": "Amul Taaza Milk 1L",
                        "unit_price": 68.0,
                        "quantity": 1,
                    }
                ],
            },
            headers=customer_auth_headers,
        )
        assert order_res.status_code == 201
        assert order_res.json()["items"][0]["product_barcode"] == "890103038384"

        stock_after = (await client.get("/api/v1/products/barcode/890103038384")).json()["stock_qty"]
        assert stock_after == stock_before - 1


def test_customer_router_reuses_get_current_user():
    from app.api.v1.endpoints import customer
    assert not hasattr(customer, "_resolve_user")
    src = inspect.getsource(customer)
    assert "get_current_user" in src
