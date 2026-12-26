import sqlite3
import subprocess
import sys
import tempfile
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import engine
from app.main import app
from app.models.staff_audit_log import StaffAuditLog


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _login(c, username: str, pin: str = "1234"):
    r = await c.post("/api/v1/auth/login", json={"username": username, "pin": pin})
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def _create_paid_order(c, cust_hdr: dict, qty: int = 2, barcode: str = "8901058003765"):
    tag = uuid.uuid4().hex[:8]
    ord_res = await c.post(
        "/api/v1/orders",
        headers=cust_hdr,
        json={
            "payment_method": "DEMO",
            "defer_payment": True,
            "idempotency_key": f"s4_ord_{tag}",
            "items": [{"product_barcode": barcode, "product_name": "Maggi", "unit_price": 56.0, "quantity": qty}],
        },
    )
    assert ord_res.status_code == 201, ord_res.text
    order_num = ord_res.json()["order_number"]
    pay_res = await c.post(
        f"/api/v1/orders/{order_num}/pay",
        headers=cust_hdr,
        json={"payment_method": "DEMO", "idempotency_key": f"s4_pay_{tag}"},
    )
    assert pay_res.status_code == 200, pay_res.text
    return pay_res.json()["order"]


@pytest.mark.asyncio
async def test_stage4_verification_gate_discrepancy_audit_and_duplicate_clearance(admin_auth_headers, customer_auth_headers):
    async with _client() as c:
        order = await _create_paid_order(c, customer_auth_headers, qty=2)
        ord_num = order["order_number"]
        cn = order["assigned_counter_number"]
        assert cn and cn != "UNASSIGNED"
        staff_tok = await _login(c, f"staff{cn}")
        other_cn = "01" if cn != "01" else "02"
        other_staff_tok = await _login(c, f"staff{other_cn}")

        # Customer blocked from staff endpoints; cross-counter staff blocked
        assert (await c.get("/api/v1/staff/metrics", headers=customer_auth_headers)).status_code == 403
        assert (await c.post(f"/api/v1/staff/orders/{ord_num}/accept", headers=_hdr(other_staff_tok))).status_code == 403
        assert (await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(other_staff_tok))).status_code == 400

        # Accept twice by same staff is idempotent and writes only 1 ORDER_ACCEPTED audit row
        a1 = await c.post(f"/api/v1/staff/orders/{ord_num}/accept", headers=_hdr(staff_tok))
        a2 = await c.post(f"/api/v1/staff/orders/{ord_num}/accept", headers=_hdr(staff_tok))
        assert a1.status_code == 200 and a2.status_code == 200
        async with AsyncSession(engine) as db:
            acc_logs = list((await db.execute(select(StaffAuditLog).where(StaffAuditLog.order_number == ord_num, StaffAuditLog.action == "ORDER_ACCEPTED"))).scalars().all())
            assert len(acc_logs) == 1

        # Incomplete verification (0/2 scanned) MUST reject clearance
        inc0 = await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(staff_tok))
        assert inc0.status_code == 400 and "incomplete" in inc0.json()["detail"].lower()

        # Scan 1 of 2 -> must NOT mark both matched
        s1 = await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901058003765"}, headers=_hdr(staff_tok))
        assert s1.status_code == 200
        assert s1.json()["status"] == "MATCHED"
        assert s1.json()["scanned_qty"] == 1 and s1.json()["expected_qty"] == 2
        assert s1.json()["is_all_matched"] is False

        # Incomplete verification (1/2 scanned) MUST still reject clearance
        inc1 = await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(staff_tok))
        assert inc1.status_code == 400

        # Unknown barcode & unexpected catalog item both persist DISCREPANCY_DETECTED
        unk = await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "0000000000000"}, headers=_hdr(staff_tok))
        assert unk.status_code == 200 and unk.json()["status"] == "UNEXPECTED_ITEM"
        assert "unknown barcode" in unk.json()["message"].lower()

        unexp = await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901719128608"}, headers=_hdr(staff_tok))
        assert unexp.status_code == 200 and unexp.json()["status"] == "UNEXPECTED_ITEM"

        # Escalate -> FLAGGED; scan 2nd expected unit -> still FLAGGED and CANNOT clear!
        esc = await c.post(
            "/api/v1/staff/verify/discrepancy-action",
            json={"order_number": ord_num, "scanned_barcode": "8901719128608", "action": "SEND_TO_REGULAR_CHECKOUT", "notes": "Extra biscuit packet"},
            headers=_hdr(staff_tok),
        )
        assert esc.status_code == 200 and esc.json()["verification_status"] == "FLAGGED"

        s2 = await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901058003765"}, headers=_hdr(staff_tok))
        assert s2.status_code == 200 and s2.json()["status"] == "ALL_CLEARED"
        assert s2.json()["order"]["is_verified_by_cashier"] is False
        assert s2.json()["order"]["verification_status"] == "FLAGGED"

        blocked_flag = await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(staff_tok))
        assert blocked_flag.status_code == 400 and "flagged" in blocked_flag.json()["detail"].lower()

        # Over-scan records discrepancy without exceeding verified_quantity
        over = await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901058003765"}, headers=_hdr(staff_tok))
        assert over.status_code == 200 and over.json()["status"] == "OVER_SCANNED"
        assert over.json()["scanned_qty"] == 2

        # Resolve requires reason (>= 3 chars), restores IN_PROGRESS, preserves original DISCREPANCY_DETECTED rows
        bad_res = await c.post(
            "/api/v1/staff/verify/discrepancy-action",
            json={"order_number": ord_num, "scanned_barcode": "8901719128608", "action": "RESOLVE_AND_RESUME", "notes": "x"},
            headers=_hdr(staff_tok),
        )
        assert bad_res.status_code == 400
        good_res = await c.post(
            "/api/v1/staff/verify/discrepancy-action",
            json={"order_number": ord_num, "scanned_barcode": "8901719128608", "action": "RESOLVE_AND_RESUME", "notes": "Customer returned extra items to shelf"},
            headers=_hdr(staff_tok),
        )
        assert good_res.status_code == 200 and good_res.json()["verification_status"] == "IN_PROGRESS"

        # Now clearance succeeds ONCE, and duplicate clearance returns 409 Conflict!
        comp = await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(staff_tok))
        assert comp.status_code == 200
        assert comp.json()["verification_status"] == "CLEARED"
        assert comp.json()["payment_status"] == "SIMULATED_SUCCESS"
        assert comp.json()["verified_by_username"] == f"staff{cn}"

        dup = await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(staff_tok))
        assert dup.status_code == 409

        # Cleared order must not remain in staff active queue
        q = (await c.get("/api/v1/staff/queue", headers=_hdr(staff_tok))).json()
        assert all(x["order_number"] != ord_num for x in q)

        # Audit trail preserved & RBAC enforced on admin monitoring routes
        order_disc = (await c.get(f"/api/v1/staff/orders/{ord_num}/discrepancies", headers=_hdr(staff_tok))).json()
        actions = [x["action"] for x in order_disc]
        assert "ORDER_ACCEPTED" in actions and "ITEM_VERIFIED" in actions and "DISCREPANCY_DETECTED" in actions and "DISCREPANCY_RESOLVED" in actions and "ORDER_CLEARED" in actions
        assert (await c.get(f"/api/v1/staff/orders/{ord_num}/discrepancies", headers=_hdr(other_staff_tok))).status_code == 403

        assert (await c.get("/api/v1/admin/discrepancies", headers=_hdr(staff_tok))).status_code == 403
        assert (await c.get("/api/v1/admin/audit-logs", headers=customer_auth_headers)).status_code == 403
        assert (await c.get("/api/v1/admin/staff/metrics", headers=_hdr(staff_tok))).status_code == 403

        adm_disc = (await c.get("/api/v1/admin/discrepancies", headers=admin_auth_headers)).json()
        assert any(d["order_number"] == ord_num and d["status"] == "RESOLVED" for d in adm_disc)
        adm_metrics = (await c.get("/api/v1/admin/staff/metrics", headers=admin_auth_headers)).json()
        assert any(m["counter_number"] == cn and m["orders_completed"] >= 1 for m in adm_metrics)


@pytest.mark.asyncio
async def test_stage4_block_silent_takeover_and_availability_safety(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:5]
    async with _client() as c:
        order = await _create_paid_order(c, customer_auth_headers, qty=1)
        ord_num = order["order_number"]
        cn = order["assigned_counter_number"]

        # Create a second cashier on the SAME counter
        s2_user = f"co_{tag}"
        create_s2 = await c.post(
            "/api/v1/admin/staff",
            headers=admin_auth_headers,
            json={"username": s2_user, "display_name": "Co Cashier", "pin": "1234", "counter_number": cn, "role": "staff"},
        )
        assert create_s2.status_code in (200, 201), create_s2.text
        s1_tok = await _login(c, f"staff{cn}")
        s2_tok = await _login(c, s2_user)

        # Cashier 1 accepts -> Cashier 2 CANNOT silently take over accept/scan/complete (409)
        assert (await c.post(f"/api/v1/staff/orders/{ord_num}/accept", headers=_hdr(s1_tok))).status_code == 200
        assert (await c.post(f"/api/v1/staff/orders/{ord_num}/accept", headers=_hdr(s2_tok))).status_code == 409
        assert (await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901058003765"}, headers=_hdr(s2_tok))).status_code == 409

        # Switching availability to BREAK must NOT interrupt active verification
        assert (await c.post("/api/v1/staff/verify/lookup", json={"token_or_order_number": ord_num}, headers=_hdr(s1_tok))).status_code == 200
        av = await c.patch("/api/v1/staff/availability", json={"availability_status": "BREAK"}, headers=_hdr(s1_tok))
        assert av.status_code == 200
        chk = (await c.get(f"/api/v1/staff/orders/{ord_num}", headers=_hdr(s1_tok))).json()
        assert chk["verification_status"] == "IN_PROGRESS"
        # Restore AVAILABLE and finish order so subsequent shared-DB tests see clean counter load
        await c.patch("/api/v1/staff/availability", json={"availability_status": "AVAILABLE"}, headers=_hdr(s1_tok))
        assert (await c.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": "8901058003765"}, headers=_hdr(s1_tok))).status_code == 200
        assert (await c.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=_hdr(s1_tok))).status_code == 200


def test_stage4_additive_migration_on_legacy_sqlite():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    con = sqlite3.connect(db_path)
    con.execute("""
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number VARCHAR(32) UNIQUE NOT NULL,
            customer_identifier VARCHAR(100) NOT NULL DEFAULT 'Guest',
            subtotal FLOAT NOT NULL DEFAULT 10.0,
            tax_amount FLOAT NOT NULL DEFAULT 0.5,
            discount_amount FLOAT NOT NULL DEFAULT 0.0,
            total_amount FLOAT NOT NULL DEFAULT 10.5,
            payment_status VARCHAR(32) NOT NULL DEFAULT 'PAID',
            payment_method VARCHAR(32) NOT NULL DEFAULT 'DEMO',
            is_verified_by_cashier BOOLEAN NOT NULL DEFAULT 0,
            qr_token TEXT NOT NULL DEFAULT 'FS-LEG',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    con.execute("INSERT INTO orders (order_number, customer_identifier, qr_token) VALUES ('FS-LEG1', 'Legacy', 'FS-LEG1')")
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
    cols = {row[1] for row in con.execute("PRAGMA table_info(orders)").fetchall()}
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    row = con.execute("SELECT order_number, customer_identifier FROM orders WHERE order_number='FS-LEG1'").fetchone()
    con.close()

    assert {"accepted_by_username", "verification_started_at", "verified_by_username"} <= cols
    assert "staff_audit_logs" in tables
    assert row == ("FS-LEG1", "Legacy")
