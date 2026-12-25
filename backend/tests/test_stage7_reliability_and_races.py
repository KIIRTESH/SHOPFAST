import asyncio
import inspect
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.db import init_db as init_db_mod
from app.db.session import async_session_maker
from app.main import app
from app.models.order import Order
from app.models.product import Product
from app.services.orchestration_service import expire_stale_reservations

REPO_ROOT = Path(__file__).resolve().parents[2]


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_s7_concurrent_adjust_stock_and_refund_races(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    barcode = f"S7R{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": barcode, "name": f"Race Item {tag}", "price": 40.0, "stock_qty": 10, "category": "General"},
        )).status_code == 201

        # 1. Concurrent manual adjustments on same product (+3 and -1 -> net +2, both logged)
        r1, r2 = await asyncio.gather(
            c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=admin_auth_headers, json={"delta": 3, "reason": "Restock A", "idempotency_key": f"s7a_{tag}"}),
            c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=admin_auth_headers, json={"delta": -1, "reason": "Damage B", "idempotency_key": f"s7b_{tag}"}),
        )
        assert r1.status_code == 200 and r2.status_code == 200
        inv = (await c.get(f"/api/v1/admin/products/inventory-summary?search={barcode}", headers=admin_auth_headers)).json()[0]
        assert inv["available_stock"] == 12

        # 2. Place paid order qty=2, then fire TWO concurrent refund requests -> stock restored ONCE (10 -> 12)
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": False,
                "idempotency_key": f"s7_rf_{tag}",
                "items": [{"product_barcode": barcode, "product_name": "Race", "unit_price": 40.0, "quantity": 2}],
            },
        )
        assert ord_res.status_code == 201
        ord_num = ord_res.json()["order_number"]
        rf1, rf2 = await asyncio.gather(
            c.post(f"/api/v1/admin/orders/{ord_num}/refund", headers=admin_auth_headers),
            c.post(f"/api/v1/admin/orders/{ord_num}/refund", headers=admin_auth_headers),
        )
        assert rf1.status_code == 200 and rf2.status_code == 200
        inv_after = (await c.get(f"/api/v1/admin/products/inventory-summary?search={barcode}", headers=admin_auth_headers)).json()[0]
        assert inv_after["available_stock"] == 12
        hist = (await c.get(f"/api/v1/admin/products/{barcode}/history", headers=admin_auth_headers)).json()
        assert sum(1 for m in hist["stock_movements"] if m["movement_type"] == "REFUND_RESTORED") == 1


@pytest.mark.asyncio
async def test_s7_pay_vs_reservation_expiry_race_and_reconcile_vs_order_race(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    bc_pay = f"S7P{uuid.uuid4().hex[:7].upper()}"
    bc_rec = f"S7C{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        for bc, qty in ((bc_pay, 5), (bc_rec, 5)):
            assert (await c.post(
                "/api/v1/admin/products",
                headers=admin_auth_headers,
                json={"barcode": bc, "name": f"Race {bc}", "price": 30.0, "stock_qty": qty, "category": "General"},
            )).status_code == 201

        # Create deferred order and backdate reservation_expires_at, then race /pay vs expire_stale_reservations
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s7_pe_{tag}",
                "items": [{"product_barcode": bc_pay, "product_name": "PE", "unit_price": 30.0, "quantity": 2}],
            },
        )
        assert ord_res.status_code == 201
        ord_num = ord_res.json()["order_number"]
        past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=15)
        async with async_session_maker() as db:
            o = (await db.execute(select(Order).where(Order.order_number == ord_num))).scalars().first()
            o.reservation_expires_at = past
            await db.commit()

        async def _run_expiry():
            async with async_session_maker() as db:
                out = await expire_stale_reservations(db)
                await db.commit()
                return out

        pay_res, (exp_nums, _) = await asyncio.gather(
            c.post(f"/api/v1/orders/{ord_num}/pay", headers=customer_auth_headers, json={"payment_method": "DEMO", "idempotency_key": f"s7_pep_{tag}"}),
            _run_expiry(),
        )
        async with async_session_maker() as db:
            o_final = (await db.execute(select(Order).where(Order.order_number == ord_num))).scalars().first()
            p_final = (await db.execute(select(Product).where(Product.barcode == bc_pay))).scalars().first()

        # Exactly one outcome: PAID (never expired, stock=3) OR EXPIRED (400 on /pay, CANCELLED, stock=5)
        if pay_res.status_code == 200:
            assert ord_num not in exp_nums
            assert o_final.verification_status != "CANCELLED"
            assert p_final.stock_qty == 3
            assert (await c.post(f"/api/v1/admin/orders/{ord_num}/refund", headers=admin_auth_headers)).status_code == 200
        else:
            assert pay_res.status_code == 400
            assert ord_num in exp_nums
            assert o_final.verification_status == "CANCELLED"
            assert p_final.stock_qty == 5

        # Race reconcile vs deferred reservation order creation on bc_rec
        rec_res, resv_res = await asyncio.gather(
            c.post(f"/api/v1/admin/products/{bc_rec}/reconcile", headers=admin_auth_headers, json={"observed_physical_stock": 4, "expected_current_stock": 5, "reason": "Concurrent audit"}),
            c.post("/api/v1/orders", headers=customer_auth_headers, json={
                "payment_method": "DEMO", "defer_payment": True, "idempotency_key": f"s7_rc_{tag}",
                "items": [{"product_barcode": bc_rec, "product_name": "RC", "unit_price": 30.0, "quantity": 1}],
            }),
        )
        assert resv_res.status_code == 201
        if rec_res.status_code == 200:
            # Reconcile ran first (5 -> 4), then reservation ran (4 -> 3)
            async with async_session_maker() as db:
                assert (await db.execute(select(Product).where(Product.barcode == bc_rec))).scalars().first().stock_qty == 3
        else:
            # Reservation ran first -> reconcile rejected cleanly with 409
            assert rec_res.status_code == 409
            async with async_session_maker() as db:
                assert (await db.execute(select(Product).where(Product.barcode == bc_rec))).scalars().first().stock_qty == 4


@pytest.mark.asyncio
async def test_s7_csv_import_overlapping_adjust_stock_preserves_audit_integrity(admin_auth_headers):
    tag = uuid.uuid4().hex[:6]
    barcode = f"S7M{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": barcode, "name": f"CSV Race {tag}", "price": 20.0, "stock_qty": 10, "category": "General"},
        )).status_code == 201

        csv_text = f"barcode,name,price,stock_qty,category\n{barcode},CSV Race Updated {tag},25.00,15,General\n"
        r_csv, r_adj = await asyncio.gather(
            c.post("/api/v1/admin/products/import-csv", headers=admin_auth_headers, json={"csv_text": csv_text, "confirm_updates": True}),
            c.post(f"/api/v1/admin/products/{barcode}/adjust-stock", headers=admin_auth_headers, json={"delta": -2, "reason": "Overlap check", "idempotency_key": f"s7_ov_{tag}"}),
        )
        assert r_csv.status_code == 200 and r_adj.status_code == 200
        hist = (await c.get(f"/api/v1/admin/products/{barcode}/history", headers=admin_auth_headers)).json()
        # Final stock must equal the last stock movement's new_stock (complete audit chain, zero lost updates)
        inv = (await c.get(f"/api/v1/admin/products/inventory-summary?search={barcode}", headers=admin_auth_headers)).json()[0]
        assert hist["stock_movements"][0]["new_stock"] == inv["available_stock"]
        assert inv["available_stock"] >= 0
        types = {m["movement_type"] for m in hist["stock_movements"]}
        assert {"INITIAL_STOCK", "CSV_IMPORT", "MANUAL_DECREASE"}.issubset(types)


def test_s7_postgres_ddl_and_aud007_ui_regressions():
    src = inspect.getsource(init_db_mod.init_db)
    assert "DATETIME" not in src
    assert "uq_inventory_audit_idempotency_key" in src
    assert "uq_users_active_registered_email_lower" in src

    admin_html = (REPO_ROOT / "frontend" / "admin.html").read_text(encoding="utf-8")
    staff_html = (REPO_ROOT / "frontend" / "staff.html").read_text(encoding="utf-8")
    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    # BUG-011 vertical toast stack + XSS escaping
    assert "#toastContainer {" in admin_html and "flex-direction: column;" in admin_html and "escHtml(msg)" in admin_html
    assert "#toastContainer {" in staff_html and "flex-direction: column;" in staff_html and "escHtml(msg)" in staff_html
    # Badge wrap + placeholder truncation
    assert "white-space: nowrap;" in admin_html
    assert "Search name or barcode..." in admin_html
    # BUG-013 singular/plural Item label
    assert 'id="scannerBarItemLabel"' in index_html and "t.count === 1 ? 'Item' : 'Items'" in index_html
    # Staff camera cleanup lifecycle
    assert "function stopStaffCamera()" in staff_html and "visibilitychange" in staff_html and "pagehide" in staff_html
    assert "playsinline" in staff_html
