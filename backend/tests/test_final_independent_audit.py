import csv
import io
import os
import re
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.main import app


REPO_ROOT = Path(__file__).resolve().parents[2]


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_bug_ind_001_multiworker_web_concurrency_rejected():
    """Startup must reject WEB_CONCURRENCY > 1 or invalid values while WebSockets are in-memory."""
    for bad_val in ("2", "4", "0", "-1", "abc"):
        with patch.dict(os.environ, {"WEB_CONCURRENCY": bad_val}):
            with pytest.raises(RuntimeError, match="Single worker"):
                async with app.router.lifespan_context(app):
                    pass

    with patch.dict(os.environ, {"WEB_CONCURRENCY": "1"}):
        async with app.router.lifespan_context(app):
            pass


@pytest.mark.asyncio
async def test_bug_ind_002_decimal_gst_and_rounding_accuracy(admin_auth_headers, customer_auth_headers):
    """Cart, Order, and Payment must agree to exact paisa using Decimal ROUND_HALF_UP (e.g. 85.30 * 5% = 4.27)."""
    bc = f"DEC{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        prod = await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc, "name": "Decimal Tea Pack", "price": 42.65, "stock_qty": 10},
        )
        assert prod.status_code == 201

        sess = (await c.get("/api/v1/customer/sessions/current", headers=customer_auth_headers)).json()
        cid = sess["cart_id"]
        cart = (
            await c.post(
                f"/api/v1/carts/{cid}/items",
                headers=customer_auth_headers,
                json={"barcode": bc, "quantity": 2},
            )
        ).json()
        # 2 * 42.65 = 85.30 -> exact 5% = 4.265 -> ROUND_HALF_UP = 4.27 -> 85.30 + 4.27 - 15.00 = 74.57
        assert cart["subtotal"] == 85.3
        assert cart["tax_amount"] == 4.27
        assert cart["discount_amount"] == 15.0
        assert cart["total_amount"] == 74.57

        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "cart_id": cid,
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"dec_{bc}",
                "items": [{"product_barcode": bc, "product_name": "Decimal Tea Pack", "unit_price": 42.65, "quantity": 2}],
            },
        )
        assert ord_res.status_code == 201
        o = ord_res.json()
        assert o["subtotal"] == 85.3
        assert o["tax_amount"] == 4.27
        assert o["discount_amount"] == 15.0
        assert o["total_amount"] == 74.57

        pay_res = await c.post(
            f"/api/v1/orders/{o['order_number']}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"decp_{bc}"},
        )
        assert pay_res.status_code == 200
        assert pay_res.json()["payment"]["amount"] == 74.57
        assert (await c.post(f"/api/v1/admin/orders/{o['order_number']}/refund", headers=admin_auth_headers)).status_code == 200


def test_bug_ind_003_no_unescaped_xss_sinks_in_portals():
    """All dynamic user/product/order strings inside HTML innerHTML templates must be escaped."""
    admin_html = (REPO_ROOT / "frontend" / "admin.html").read_text(encoding="utf-8")
    staff_html = (REPO_ROOT / "frontend" / "staff.html").read_text(encoding="utf-8")
    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    # Admin unescaped sinks
    assert "<td>${t.customer_identifier" not in admin_html
    assert "<strong>${order.customer_identifier}</strong>" not in admin_html
    assert "<span>${i.product_name}" not in admin_html
    assert "<td>${c.name}</td>" not in admin_html
    assert ">${s.username}</strong>" not in admin_html
    assert ">${s.display_name || ''}</div>" not in admin_html

    # Staff unescaped sinks
    assert "<td>${t.customer_identifier" not in staff_html
    assert "<strong>${order.customer_identifier}</strong>" not in staff_html
    assert "<span>${i.product_name}" not in staff_html
    assert ">${i.product_name}</span>" not in staff_html

    # Customer unescaped sinks
    assert '<div class="product-img-box">${item.icon' not in index_html
    assert '<div class="error-msg">${e.message}</div>' not in index_html
    assert ">#${order.order_number}</span>" not in index_html


@pytest.mark.asyncio
async def test_bug_ind_004_cors_rejects_arbitrary_onrender_subdomain():
    """Untrusted multi-tenant PaaS subdomains (*.onrender.com) must not receive credentialed CORS allow-origin."""
    async with _client() as c:
        resp = await c.options(
            "/api/v1/products",
            headers={
                "Origin": "https://attacker-evil-app.onrender.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert resp.headers.get("access-control-allow-origin") != "https://attacker-evil-app.onrender.com"


@pytest.mark.asyncio
async def test_bug_ind_005_duplicate_barcodes_merge_and_no_wildcard_lookup(customer_auth_headers, admin_auth_headers):
    """Duplicate OrderCreate barcodes merge cleanly for verification, and lookup rejects wildcard substrings."""
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"dupb_{tag}",
                "items": [
                    {"product_barcode": "8901719128608", "product_name": "Parle-G", "unit_price": 25.0, "quantity": 1},
                    {"product_barcode": "8901719128608", "product_name": "Parle-G", "unit_price": 25.0, "quantity": 1},
                ],
            },
        )
        assert ord_res.status_code == 201
        o = ord_res.json()
        assert len(o["items"]) == 1
        assert o["items"][0]["quantity"] == 2

        pay_res = await c.post(
            f"/api/v1/orders/{o['order_number']}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"dupbp_{tag}"},
        )
        assert pay_res.status_code == 200
        cn = pay_res.json()["order"]["assigned_counter_number"]
        assert cn and cn != "UNASSIGNED"

        st_tok = (await c.post("/api/v1/auth/login", json={"username": f"staff{cn}", "pin": "1234", "portal": "staff"})).json()["token"]
        st_hdr = {"Authorization": f"Bearer {st_tok}"}

        # Ambiguous substring "FS-" must NOT silently match any order!
        wild_lookup = await c.post("/api/v1/staff/verify/lookup", headers=st_hdr, json={"token_or_order_number": "FS-"})
        assert wild_lookup.status_code == 404

        assert (await c.post("/api/v1/staff/verify/lookup", headers=st_hdr, json={"token_or_order_number": o["order_number"]})).status_code == 200
        s1 = await c.post("/api/v1/staff/verify/scan", headers=st_hdr, json={"order_number": o["order_number"], "scanned_barcode": "8901719128608"})
        s2 = await c.post("/api/v1/staff/verify/scan", headers=st_hdr, json={"order_number": o["order_number"], "scanned_barcode": "8901719128608"})
        assert s1.status_code == 200 and s1.json()["status"] == "MATCHED"
        assert s2.status_code == 200 and s2.json()["status"] == "ALL_CLEARED"
        comp = await c.post("/api/v1/staff/verify/complete", headers=st_hdr, json={"order_number": o["order_number"]})
        assert comp.status_code == 200 and comp.json()["verification_status"] == "CLEARED"


@pytest.mark.asyncio
async def test_bug_ind_006_wildcard_barcode_session_revocation_csv_and_staff_role(admin_auth_headers):
    """Verify LIKE wildcard guard, PIN-change session revocation, CSV whitespace injection guard, and strict staff role."""
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        # 1. SQL LIKE wildcard in 12-char barcode fallback must 404
        wild_prod = await c.get("/api/v1/products/barcode/____________")
        assert wild_prod.status_code == 404

        # 2. Leading whitespace before = in CSV export must still be formula-escaped
        bc = f"WSCSV{tag.upper()}"
        assert (
            await c.post(
                "/api/v1/admin/products",
                headers=admin_auth_headers,
                json={"barcode": bc, "name": " =cmd|'/C calc'!A0", "price": 20.0, "stock_qty": 5},
            )
        ).status_code == 201
        exp = await c.get("/api/v1/admin/products/export-csv", headers=admin_auth_headers)
        assert exp.status_code == 200
        rows = [r for r in csv.DictReader(io.StringIO(exp.text)) if r["barcode"] == bc]
        assert len(rows) == 1 and rows[0]["name"].startswith("'")

        # 3. /admin/staff cannot be abused to assign arbitrary or customer roles
        bad_role = await c.post(
            "/api/v1/admin/staff",
            headers=admin_auth_headers,
            json={
                "username": f"badrole_{tag}",
                "display_name": "Bad Role",
                "password": "pass1234",
                "counter_number": "01",
                "role": "customer",
            },
        )
        assert bad_role.status_code == 422

        # 4. Changing PIN revokes OTHER logged-in sessions for that user
        uname = f"pinrev_{tag}"
        assert (await c.post("/api/v1/auth/register", json={"username": uname, "display_name": "Pin Revoke", "pin": "1111"})).status_code == 201
        tok1 = (await c.post("/api/v1/auth/login", json={"username": uname, "pin": "1111"})).json()["token"]
        tok2 = (await c.post("/api/v1/auth/login", json={"username": uname, "pin": "1111"})).json()["token"]
        chg = await c.post("/api/v1/auth/change-pin", headers={"Authorization": f"Bearer {tok1}"}, json={"current_pin": "1111", "new_pin": "2222"})
        assert chg.status_code == 200
        assert (await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"})).status_code == 200
        assert (await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"})).status_code == 401
