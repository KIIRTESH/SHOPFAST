import asyncio
import csv
import io
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.db.session import async_session_maker
from app.main import app
from app.models.counter import Counter
from app.models.order import Order
from app.models.product import Product
from app.models.queue import QueueTicket
from app.services.orchestration_service import expire_stale_reservations


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_aud006_admin_queue_reads_active_orders_not_legacy_queue_tickets(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    barcode = f"S6Q{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        cr = await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": barcode, "name": f"Queue Item {tag}", "price": 20.0, "stock_qty": 20, "category": "General"},
        )
        assert cr.status_code == 201, cr.text

        # Baseline queue count
        base_q = (await c.get("/api/v1/admin/analytics", headers=admin_auth_headers)).json()["active_queue_length"]

        # Inject legacy queue_tickets rows that must NOT inflate active_queue_length
        async with async_session_maker() as db:
            c01 = (await db.execute(select(Counter).where(Counter.counter_number == "01"))).scalars().first()
            for idx in range(3):
                db.add(QueueTicket(
                    ticket_number=f"LEG-{tag}-{idx}",
                    customer_name=f"legacy_{idx}",
                    counter_id=c01.id,
                    status="WAITING",
                ))
            await db.commit()

        after_legacy = (await c.get("/api/v1/admin/analytics", headers=admin_auth_headers)).json()["active_queue_length"]
        assert after_legacy == base_q

        # Unpaid PENDING order must NOT increment active_queue_length
        unpaid = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s6_qu_{tag}",
                "items": [{"product_barcode": barcode, "product_name": "Q", "unit_price": 20.0, "quantity": 1}],
            },
        )
        assert unpaid.status_code == 201
        ord_num = unpaid.json()["order_number"]
        assert (await c.get("/api/v1/admin/analytics", headers=admin_auth_headers)).json()["active_queue_length"] == base_q

        # Settled paid order increments active_queue_length by 1
        pay = await c.post(
            f"/api/v1/orders/{ord_num}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s6_qp_{tag}"},
        )
        assert pay.status_code == 200
        cn = pay.json()["order"]["assigned_counter_number"]
        assert (await c.get("/api/v1/admin/analytics", headers=admin_auth_headers)).json()["active_queue_length"] == base_q + 1

        # Clearing order returns active_queue_length to baseline
        st_tok = (await c.post("/api/v1/auth/login", json={"username": f"staff{cn}", "pin": "1234"})).json()["token"]
        assert (await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": barcode}, headers=_hdr(st_tok))).status_code == 200
        assert (await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(st_tok))).status_code == 200
        assert (await c.get("/api/v1/admin/analytics", headers=admin_auth_headers)).json()["active_queue_length"] == base_q


@pytest.mark.asyncio
async def test_stage6_stock_ledger_idempotency_refund_and_physical_reserved_available(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    barcode = f"S6L{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        # 1. Create product -> INITIAL_STOCK
        cr = await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": barcode, "name": f"Ledger Milk {tag}", "price": 50.0, "stock_qty": 10, "category": "Dairy"},
        )
        assert cr.status_code == 201

        # 2. Idempotent manual adjust
        idem = f"adj-{tag}"
        a1 = await c.post(
            f"/api/v1/admin/products/{barcode}/adjust-stock",
            headers=admin_auth_headers,
            json={"delta": -2, "reason": "Damaged cartons", "idempotency_key": idem},
        )
        assert a1.status_code == 200 and a1.json()["new_stock"] == 8
        a2 = await c.post(
            f"/api/v1/admin/products/{barcode}/adjust-stock",
            headers=admin_auth_headers,
            json={"delta": -2, "reason": "Damaged cartons", "idempotency_key": idem},
        )
        assert a2.status_code == 200 and a2.json().get("idempotent_replay") is True
        assert a2.json()["new_stock"] == 8

        # 3. Deferred order -> RESERVATION_CREATED (available=5, reserved=3, physical=8)
        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s6_lo_{tag}",
                "items": [{"product_barcode": barcode, "product_name": "Milk", "unit_price": 50.0, "quantity": 3}],
            },
        )
        assert ord_res.status_code == 201
        ord_num = ord_res.json()["order_number"]

        inv = (await c.get(f"/api/v1/admin/products/inventory-summary?search={barcode}&reserved_only=true", headers=admin_auth_headers)).json()
        assert len(inv) == 1
        assert inv[0]["available_stock"] == 5
        assert inv[0]["reserved_stock"] == 3
        assert inv[0]["physical_stock"] == 8
        assert inv[0]["needs_reconciliation"] is True

        # 4. Reconciliation blocked (409) while unpaid reservation exists
        rec_blocked = await c.post(
            f"/api/v1/admin/products/{barcode}/reconcile",
            headers=admin_auth_headers,
            json={"observed_physical_stock": 8, "reason": "Cycle count check"},
        )
        assert rec_blocked.status_code == 409

        # 5. Pay order -> SALE_FINALIZED with delta 0 (no double deduction!)
        pay = await c.post(
            f"/api/v1/orders/{ord_num}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s6_lp_{tag}"},
        )
        assert pay.status_code == 200
        # Replay payment must not deduct again
        pay2 = await c.post(
            f"/api/v1/orders/{ord_num}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s6_lp_{tag}"},
        )
        assert pay2.status_code == 200

        inv_paid = (await c.get(f"/api/v1/admin/products/inventory-summary?search={barcode}", headers=admin_auth_headers)).json()[0]
        assert inv_paid["available_stock"] == 5 and inv_paid["reserved_stock"] == 0 and inv_paid["physical_stock"] == 5

        # 6. Refund is idempotent and restores stock ONCE
        rf1 = await c.post(f"/api/v1/admin/orders/{ord_num}/refund", headers=admin_auth_headers)
        assert rf1.status_code == 200, rf1.text
        rf2 = await c.post(f"/api/v1/admin/orders/{ord_num}/refund", headers=admin_auth_headers)
        assert rf2.status_code == 200 and rf2.json()["payment_status"] in ("REFUNDED", "SIMULATED_REFUNDED")
        inv_rf = (await c.get(f"/api/v1/admin/products/inventory-summary?search={barcode}", headers=admin_auth_headers)).json()[0]
        assert inv_rf["available_stock"] == 8 and inv_rf["physical_stock"] == 8

        # 7. Reconciliation stale expected_current_stock rejected (409), valid succeeds (200)
        rec_stale = await c.post(
            f"/api/v1/admin/products/{barcode}/reconcile",
            headers=admin_auth_headers,
            json={"observed_physical_stock": 7, "expected_current_stock": 5, "reason": "Stale count"},
        )
        assert rec_stale.status_code == 409
        rec_ok = await c.post(
            f"/api/v1/admin/products/{barcode}/reconcile",
            headers=admin_auth_headers,
            json={"observed_physical_stock": 7, "expected_current_stock": 8, "reason": "Verified evening shelf count"},
        )
        assert rec_ok.status_code == 200 and rec_ok.json()["discrepancy"] == -1

        # 8. Verify complete movement sequence in /history
        hist = (await c.get(f"/api/v1/admin/products/{barcode}/history", headers=admin_auth_headers)).json()
        types = [m["movement_type"] for m in hist["stock_movements"]]
        for expected in ("INITIAL_STOCK", "MANUAL_DECREASE", "RESERVATION_CREATED", "SALE_FINALIZED", "REFUND_RESTORED", "RECONCILIATION"):
            assert expected in types, f"Missing {expected} in {types}"
        # Only 1 MANUAL_DECREASE and 1 REFUND_RESTORED row despite replays
        assert types.count("MANUAL_DECREASE") == 1
        assert types.count("REFUND_RESTORED") == 1
        finalized = [m for m in hist["stock_movements"] if m["movement_type"] == "SALE_FINALIZED"]
        assert len(finalized) == 1 and finalized[0]["delta"] == 0 and finalized[0]["order_number"] == ord_num


@pytest.mark.asyncio
async def test_stage6_concurrent_reservations_prevent_overselling_and_expiry_runs_once(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    barcode = f"S6C{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": barcode, "name": f"Scarce Item {tag}", "price": 99.0, "stock_qty": 2, "category": "Limited"},
        )).status_code == 201

        async def _try_reserve(i: int):
            return await c.post(
                "/api/v1/orders",
                headers=customer_auth_headers,
                json={
                    "payment_method": "DEMO",
                    "defer_payment": True,
                    "idempotency_key": f"s6_cr_{tag}_{i}",
                    "items": [{"product_barcode": barcode, "product_name": "Scarce", "unit_price": 99.0, "quantity": 1}],
                },
            )

        results = await asyncio.gather(*[_try_reserve(i) for i in range(5)])
        codes = [r.status_code for r in results]
        assert codes.count(201) == 2, f"Expected 2 reserved, got {codes}: {[r.text for r in results]}"
        assert codes.count(400) == 3, f"Expected 3 rejected, got {codes}"

        won = [r.json()["order_number"] for r in results if r.status_code == 201]
        paid_ord, expired_ord = won[0], won[1]

        # Pay first order; backdate BOTH payment_expires_at into the past
        assert (await c.post(
            f"/api/v1/orders/{paid_ord}/pay",
            headers=customer_auth_headers,
            json={"payment_method": "DEMO", "idempotency_key": f"s6_cp_{tag}"},
        )).status_code == 200

        past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=30)
        async with async_session_maker() as db:
            for onum in (paid_ord, expired_ord):
                o = (await db.execute(select(Order).where(Order.order_number == onum))).scalars().first()
                o.reservation_expires_at = past
            await db.commit()

        # Run expiry twice — only unpaid order expires, stock released ONCE (0 -> 1)
        async with async_session_maker() as db:
            exp1, _ = await expire_stale_reservations(db)
            await db.commit()
        async with async_session_maker() as db:
            exp2, _ = await expire_stale_reservations(db)
            await db.commit()

        assert expired_ord in exp1 and paid_ord not in exp1
        assert expired_ord not in exp2 and paid_ord not in exp2

        async with async_session_maker() as db:
            p = (await db.execute(select(Product).where(Product.barcode == barcode))).scalars().first()
            assert p.stock_qty == 1
            po = (await db.execute(select(Order).where(Order.order_number == paid_ord))).scalars().first()
            assert po.verification_status != "CANCELLED"

        hist = (await c.get(f"/api/v1/admin/products/{barcode}/history", headers=admin_auth_headers)).json()
        exp_logs = [m for m in hist["stock_movements"] if m["movement_type"] == "RESERVATION_EXPIRED"]
        assert len(exp_logs) == 1 and exp_logs[0]["order_number"] == expired_ord and exp_logs[0]["delta"] == 1

        # Clean up paid order so shared counter pool stays balanced for subsequent tests
        assert (await c.post(f"/api/v1/admin/orders/{paid_ord}/refund", headers=admin_auth_headers)).status_code == 200


@pytest.mark.asyncio
async def test_stage6_price_history_csv_import_export_and_rbac(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    bc_formula = f"S6F{uuid.uuid4().hex[:7].upper()}"
    bc_new = f"S6N{uuid.uuid4().hex[:7].upper()}"
    async with _client() as c:
        st_tok = (await c.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234"})).json()["token"]

        # RBAC: customer and staff blocked (403) on all Stage 6 admin endpoints
        for method, path, body in [
            ("GET", "/api/v1/admin/products/inventory-summary", None),
            ("GET", "/api/v1/admin/products/export-csv", None),
            ("POST", "/api/v1/admin/products/import-csv", {"csv_text": "barcode,name,price,stock_qty\nA1,Test,10,1"}),
            ("POST", f"/api/v1/admin/products/{bc_formula}/reconcile", {"observed_physical_stock": 1, "reason": "No auth"}),
            ("GET", f"/api/v1/admin/products/{bc_formula}/history", None),
        ]:
            for hdrs in (customer_auth_headers, _hdr(st_tok)):
                resp = await c.request(method, path, headers=hdrs, json=body)
                assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}"

        # Create product with formula-like name, place order at 30.00, change price to 45.00
        assert (await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc_formula, "name": "=SUM(1,1) Juice", "price": 30.0, "stock_qty": 10, "category": "Beverages"},
        )).status_code == 201

        ord_res = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": False,
                "idempotency_key": f"s6_ph_{tag}",
                "items": [{"product_barcode": bc_formula, "product_name": "Juice", "unit_price": 30.0, "quantity": 1}],
            },
        )
        assert ord_res.status_code == 201
        ord_num = ord_res.json()["order_number"]

        assert (await c.patch(
            f"/api/v1/admin/products/{bc_formula}",
            headers=admin_auth_headers,
            json={"price": 45.0},
        )).status_code == 200

        # Historical order price untouched
        order_detail = (await c.get(f"/api/v1/admin/orders/{ord_num}", headers=admin_auth_headers)).json()
        assert order_detail["items"][0]["unit_price"] == 30.0

        # Export CSV: formula-prefixed with ', contains physical/reserved/available, no secrets
        exp = await c.get("/api/v1/admin/products/export-csv", headers=admin_auth_headers)
        assert exp.status_code == 200 and "text/csv" in exp.headers.get("content-type", "")
        assert "pin_hash" not in exp.text and "password" not in exp.text
        rows = list(csv.DictReader(io.StringIO(exp.text)))
        match = [r for r in rows if r["barcode"] == bc_formula][0]
        assert match["name"].startswith("'=SUM(1,1)")
        assert match["physical_stock"] == "9" and match["reserved_stock"] == "0" and match["available_stock"] == "9"

        # Invalid CSV fails atomically with row-level errors (nothing written)
        bad_csv = f"barcode,name,price,stock_qty\n{bc_new},Valid Item,25.00,5\nBAD!,X,-5,1.5\n"
        bad_res = await c.post("/api/v1/admin/products/import-csv", headers=admin_auth_headers, json={"csv_text": bad_csv})
        assert bad_res.status_code == 400
        assert len(bad_res.json()["detail"]["errors"]) >= 1
        assert (await c.get(f"/api/v1/admin/products/inventory-summary?search={bc_new}", headers=admin_auth_headers)).json() == []

        # Existing barcode without confirm_updates=true returns 409
        upd_csv = f"barcode,name,price,stock_qty,category\n{bc_formula},Juice Updated,55.00,12,Beverages\n{bc_new},Imported Bread,40.00,6,Bakery\n"
        c409 = await c.post("/api/v1/admin/products/import-csv", headers=admin_auth_headers, json={"csv_text": upd_csv, "confirm_updates": False})
        assert c409.status_code == 409
        assert bc_formula in c409.json()["detail"]["existing_barcodes"]

        # Confirmed import creates + updates and records price history & CSV_IMPORT movement
        c_ok = await c.post("/api/v1/admin/products/import-csv", headers=admin_auth_headers, json={"csv_text": upd_csv, "confirm_updates": True})
        assert c_ok.status_code == 200 and c_ok.json()["created"] == 1 and c_ok.json()["updated"] == 1

        hist = (await c.get(f"/api/v1/admin/products/{bc_formula}/history", headers=admin_auth_headers)).json()
        assert any(m["movement_type"] == "CSV_IMPORT" for m in hist["stock_movements"])
        assert [(p["previous_price"], p["new_price"]) for p in hist["price_history"]][:2] == [(45.0, 55.0), (30.0, 45.0)]

        # Round-trip import accepting available_stock column works too
        rt_bc = f"S6R{uuid.uuid4().hex[:7].upper()}"
        rt_csv = f"barcode,name,price,available_stock,category\n{rt_bc},Round Trip Tea,120.00,4,Beverages\n"
        rt_ok = await c.post("/api/v1/admin/products/import-csv", headers=admin_auth_headers, json={"csv_text": rt_csv})
        assert rt_ok.status_code == 200 and rt_ok.json()["created"] == 1

        # Clean up paid order so shared counter pool stays balanced for subsequent tests
        assert (await c.post(f"/api/v1/admin/orders/{ord_num}/refund", headers=admin_auth_headers)).status_code == 200


def test_stage6_legacy_sqlite_migration():
    """Confirm init_db adds Stage 6 columns, unique partial index, and price history table cleanly."""
    with tempfile.NamedTemporaryFile(suffix=".db") as tf:
        con = sqlite3.connect(tf.name)
        con.execute("""
            CREATE TABLE inventory_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER,
                barcode VARCHAR(64) NOT NULL,
                product_name VARCHAR(255) NOT NULL,
                previous_stock INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                new_stock INTEGER NOT NULL,
                reason VARCHAR(255) NOT NULL,
                actor_user_id INTEGER,
                actor_username VARCHAR(64) NOT NULL,
                created_at DATETIME NOT NULL
            )
        """)
        con.execute("""
            INSERT INTO inventory_audit_logs
            (barcode, product_name, previous_stock, delta, new_stock, reason, actor_username, created_at)
            VALUES ('LEGACY1', 'Old Item', 10, -2, 8, 'Pre-S6 adjust', 'admin', '2026-01-01 00:00:00')
        """)
        con.commit()
        con.close()

        env = {"DATABASE_URL": f"sqlite+aiosqlite:///{tf.name}", "PATH": ""}
        import os
        run_env = os.environ.copy()
        run_env["DATABASE_URL"] = env["DATABASE_URL"]
        proc = subprocess.run(
            [sys.executable, "-c", "import asyncio; from app.db.init_db import init_db; asyncio.run(init_db())"],
            cwd="/home/kiirtesh/SHOPFAST/shopfast/backend",
            env=run_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert proc.returncode == 0

        con = sqlite3.connect(tf.name)
        cols = {r[1] for r in con.execute("PRAGMA table_info(inventory_audit_logs)").fetchall()}
        assert {"movement_type", "order_number", "idempotency_key"}.issubset(cols)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "product_price_history" in tables
        idxs = {r[1] for r in con.execute("PRAGMA index_list(inventory_audit_logs)").fetchall()}
        assert "uq_inventory_audit_idempotency_key" in idxs
        row = con.execute("SELECT barcode, new_stock FROM inventory_audit_logs WHERE barcode='LEGACY1'").fetchone()
        assert row == ("LEGACY1", 8)
        con.close()
