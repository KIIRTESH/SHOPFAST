import sqlite3
import subprocess
import sys
import tempfile
import uuid

import httpx
import pytest

from app.main import app


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_audit_email_case_insensitive_unique_and_spoofed_duration_ignored(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        # Case-insensitive email uniqueness for registered accounts; multiple NULL-email guests allowed
        r1 = await c.post(
            "/api/v1/auth/register",
            json={"username": f"em1_{tag}", "display_name": "Em One", "pin": "1234", "email": f"Mixed_{tag}@Example.com"},
        )
        assert r1.status_code == 201, r1.text
        r2 = await c.post(
            "/api/v1/auth/register",
            json={"username": f"em2_{tag}", "display_name": "Em Two", "pin": "1234", "email": f"mixed_{tag}@example.com"},
        )
        assert r2.status_code == 409
        g1 = await c.post("/api/v1/auth/guest")
        g2 = await c.post("/api/v1/auth/guest")
        assert g1.status_code == 200 and g2.status_code == 200

        # Read-only GET /admin/orders/{n} must NOT transition PENDING -> IN_PROGRESS
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s5_ro_{tag}",
                "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G", "unit_price": 25.0, "quantity": 1}],
            },
        )
        assert ord_res.status_code == 201
        ord_num = ord_res.json()["order_number"]
        pay_res = await c.post(
            f"/api/v1/orders/{ord_num}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s5_rop_{tag}"},
        )
        assert pay_res.status_code == 200
        cn = pay_res.json()["order"]["assigned_counter_number"]

        get_ord = await c.get(f"/api/v1/admin/orders/{ord_num}", headers=admin_auth_headers)
        assert get_ord.status_code == 200
        assert get_ord.json()["verification_status"] == "PENDING"

        # Spoofed client duration_seconds=9999 MUST be ignored in favor of server timestamps
        st_tok = (await c.post("/api/v1/auth/login", json={"username": f"staff{cn}", "pin": "1234"})).json()["token"]
        assert (await c.post("/api/v1/staff/verify/lookup", json={"token_or_order_number": ord_num}, headers=_hdr(st_tok))).status_code == 200
        assert (await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901719128608"}, headers=_hdr(st_tok))).status_code == 200
        comp = await c.post(
            "/api/v1/staff/verify/complete",
            json={"order_number": ord_num, "duration_seconds": 9999},
            headers=_hdr(st_tok),
        )
        assert comp.status_code == 200
        assert comp.json()["verification_duration_seconds"] < 60


@pytest.mark.asyncio
async def test_stage5_catalog_patch_price_snapshot_stock_adjust_and_analytics(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    barcode = f"99900{uuid.uuid4().hex[:8].upper()}"
    async with _client() as c:
        st_tok = (await c.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234"})).json()["token"]

        # Create product via Admin API
        cr = await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": barcode, "name": f"S5 Test Item {tag}", "price": 50.0, "stock_qty": 8, "category": "Snacks"},
        )
        assert cr.status_code == 201, cr.text

        # Place order capturing historical unit_price = 50.0
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s5_hist_{tag}",
                "items": [{"product_barcode": barcode, "product_name": "Test", "unit_price": 50.0, "quantity": 1}],
            },
        )
        assert ord_res.status_code == 201
        ord_num = ord_res.json()["order_number"]
        pay_res = await c.post(
            f"/api/v1/orders/{ord_num}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s5_histp_{tag}"},
        )
        assert pay_res.status_code == 200
        cn = pay_res.json()["order"]["assigned_counter_number"]
        assert pay_res.json()["order"]["items"][0]["unit_price"] == 50.0

        # PATCH /admin/products/{barcode} (fixes Admin UI 405!) updates price to 80.0
        pt = await c.patch(
            f"/api/v1/admin/products/{barcode}",
            headers=admin_auth_headers,
            json={"price": 80.0, "stock_qty": 12},
        )
        assert pt.status_code == 200, pt.text
        assert pt.json()["price"] == 80.0 and pt.json()["stock_qty"] == 12

        # Historical order MUST keep unit_price = 50.0
        hist = (await c.get(f"/api/v1/admin/orders/{ord_num}", headers=admin_auth_headers)).json()
        assert hist["items"][0]["unit_price"] == 50.0

        # Clear order so shared pool stays clean
        cst = (await c.post("/api/v1/auth/login", json={"username": f"staff{cn}", "pin": "1234"})).json()["token"]
        await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": barcode}, headers=_hdr(cst))
        await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(cst))

        # Stock adjust RBAC + validation + audit log
        assert (await c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=customer_auth_headers, json={"new_stock": 5, "reason": "No auth"})).status_code == 403
        assert (await c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=_hdr(st_tok), json={"new_stock": 5, "reason": "No auth"})).status_code == 403
        assert (await c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=admin_auth_headers, json={"delta": -999, "reason": "Too low"})).status_code == 400
        assert (await c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=admin_auth_headers, json={"new_stock": 0, "reason": "x"})).status_code == 422

        adj = await c.post(
            f"/api/v1/admin/products/{barcode}/adjust-stock",
            headers=admin_auth_headers,
            json={"new_stock": 0, "reason": "Clearance damaged batch"},
        )
        assert adj.status_code == 200, adj.text
        assert adj.json()["previous_stock"] == 12 and adj.json()["delta"] == -12 and adj.json()["new_stock"] == 0

        # out_of_stock filter shows the product
        oos = (await c.get(f"/api/v1/admin/products?out_of_stock=true&search={barcode}", headers=admin_auth_headers)).json()
        assert len(oos) == 1 and oos[0]["barcode"] == barcode

        # Inventory audit log includes BOTH direct catalog edit and explicit adjust-stock
        logs = (await c.get(f"/api/v1/admin/inventory/audit-logs?barcode={barcode}", headers=admin_auth_headers)).json()
        assert len(logs) >= 2
        assert logs[0]["reason"] == "Clearance damaged batch"
        assert logs[0]["actor_username"] == "admin"
        assert (await c.get("/api/v1/admin/inventory/audit-logs", headers=_hdr(st_tok))).status_code == 403

        # Business analytics RBAC + accuracy (DEMO separate from real == 0.0)
        assert (await c.get("/api/v1/admin/business-analytics", headers=customer_auth_headers)).status_code == 403
        assert (await c.get("/api/v1/admin/business-analytics", headers=_hdr(st_tok))).status_code == 403
        ba = (await c.get("/api/v1/admin/business-analytics", headers=admin_auth_headers)).json()
        assert ba["real_payment_volume"] == 0.0
        assert ba["cleared_orders_count"] >= 1
        assert ba["inventory_alerts"]["out_of_stock_count"] >= 1
        assert any(p["barcode"] == barcode and p["units_sold"] >= 1 for p in ba["top_products"])
        assert ba["average_basket_value"] is not None and ba["average_basket_value"] > 0


def test_email_partial_unique_index_skips_cleanly_on_dirty_legacy_db():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    con = sqlite3.connect(db_path)
    con.execute("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username VARCHAR(64) UNIQUE NOT NULL,
            display_name VARCHAR(128) NOT NULL,
            pin_hash VARCHAR(256) NOT NULL,
            pin_salt VARCHAR(64) NOT NULL,
            role VARCHAR(16) NOT NULL DEFAULT 'customer',
            counter_number VARCHAR(8),
            is_active BOOLEAN NOT NULL DEFAULT 1,
            email VARCHAR(255),
            phone VARCHAR(32),
            is_guest BOOLEAN NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    con.execute("INSERT INTO users (username, display_name, pin_hash, pin_salt, role, is_active, email, is_guest) VALUES ('d1', 'D1', 'h', 's', 'customer', 1, 'dup@example.com', 0)")
    con.execute("INSERT INTO users (username, display_name, pin_hash, pin_salt, role, is_active, email, is_guest) VALUES ('d2', 'D2', 'h', 's', 'customer', 1, 'DUP@example.com', 0)")
    con.commit()
    con.close()

    code = (
        "import asyncio, os; "
        f"os.environ['DATABASE_URL']='sqlite+aiosqlite:////{db_path.lstrip('/')}'; "
        "from app.db.init_db import init_db; "
        "asyncio.run(init_db())"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    con = sqlite3.connect(db_path)
    cnt = con.execute("SELECT COUNT(*) FROM users WHERE username IN ('d1', 'd2')").fetchone()[0]
    con.close()
    assert cnt == 2
