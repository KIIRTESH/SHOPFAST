import asyncio
from datetime import timedelta
import json
import uuid
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from app.db.session import async_session_maker
from app.main import app
from app.models.assignment_log import OrderAssignmentLog
from app.models.counter import Counter
from app.models.order import Order, OrderItem
from app.models.payment import Payment
from app.models.user import User
from app.services.orchestration_service import utc_now_naive

SMALL_ITEM = {"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 1}
LARGE_ITEM = {"product_barcode": "8901719128608", "product_name": "Parle-G Royale", "unit_price": 25.0, "quantity": 6}


async def _reg(client: httpx.AsyncClient, prefix: str = "s2") -> dict:
    uname = f"{prefix}_{uuid.uuid4().hex[:8]}"
    r = await client.post("/api/v1/auth/register", json={"username": uname, "display_name": uname, "pin": "4321"})
    assert r.status_code == 201, r.text
    tok = r.json()["token"]
    return {"username": uname, "token": tok, "headers": {"Authorization": f"Bearer {tok}"}}


async def _login(client: httpx.AsyncClient, username: str, portal: str) -> dict:
    r = await client.post("/api/v1/auth/login", json={"username": username, "pin": "1234", "portal": portal})
    assert r.status_code == 200, r.text
    tok = r.json()["token"]
    return {"username": username, "token": tok, "headers": {"Authorization": f"Bearer {tok}"}}


async def _reset_orders_and_counters():
    async with async_session_maker() as db:
        await db.execute(delete(OrderAssignmentLog))
        await db.execute(delete(Payment))
        await db.execute(delete(OrderItem))
        await db.execute(delete(Order))
        await db.execute(update(Counter).values(is_active=True, operational_status="ACTIVE", max_active_orders=5))
        await db.execute(update(User).where(User.role.in_(["admin", "staff"])).values(availability_status="AVAILABLE"))
        await db.commit()


async def _pay_new_order(client: httpx.AsyncClient, headers: dict, item: dict) -> dict:
    o = await client.post("/api/v1/orders", json={"payment_method": "DEMO", "defer_payment": True, "items": [item]}, headers=headers)
    assert o.status_code == 201, o.text
    num = o.json()["order_number"]
    p = await client.post(f"/api/v1/orders/{num}/pay", json={"payment_method": "DEMO"}, headers=headers)
    assert p.status_code == 200, p.text
    return p.json()["order"]


@pytest.mark.asyncio
async def test_counter_eligibility_statuses_capacity_and_staff_availability():
    await _reset_orders_and_counters()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _reg(client, "s2_el")
        admin = await _login(client, "admin", "admin")
        s03 = await _login(client, "staff03", "staff")

        # Pause 03, set 07 to MAINTENANCE -> small order must fall back to general eligible counter (not 03/07)
        assert (await client.patch("/api/v1/admin/counters/03/status", json={"operational_status": "PAUSED"}, headers=admin["headers"])).status_code == 200
        assert (await client.patch("/api/v1/admin/counters/07/status", json={"operational_status": "MAINTENANCE"}, headers=admin["headers"])).status_code == 200

        o1 = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        assert o1["assigned_counter_number"] in ("01", "02", "04")

        # Re-activate 03 with capacity 1, set 07 OFFLINE, mark staff03 BREAK -> 03 must NOT receive order
        await client.patch("/api/v1/admin/counters/03/status", json={"operational_status": "ACTIVE", "max_active_orders": 1}, headers=admin["headers"])
        await client.patch("/api/v1/admin/counters/07/status", json={"operational_status": "OFFLINE"}, headers=admin["headers"])
        assert (await client.patch("/api/v1/staff/availability", json={"availability_status": "BREAK"}, headers=s03["headers"])).status_code == 200
        # Also mark admin3 BREAK since admin3 also covers Counter 03 in seed data
        async with async_session_maker() as db:
            await db.execute(update(User).where(User.username == "admin3").values(availability_status="BREAK"))
            await db.commit()

        o2 = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        assert o2["assigned_counter_number"] != "03"

        # Bring staff03 AVAILABLE -> first order goes to 03 (fills capacity 1/1), second cannot go to 03
        await client.patch("/api/v1/staff/availability", json={"availability_status": "AVAILABLE"}, headers=s03["headers"])
        o3 = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        assert o3["assigned_counter_number"] == "03"
        o4 = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        assert o4["assigned_counter_number"] != "03"

    await _reset_orders_and_counters()


@pytest.mark.asyncio
async def test_manual_assign_reassign_audit_and_auth_rules():
    await _reset_orders_and_counters()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _reg(client, "s2_man")
        admin = await _login(client, "admin", "admin")
        s01 = await _login(client, "staff01", "staff")

        order = await _pay_new_order(client, cust["headers"], LARGE_ITEM)
        ord_num = order["order_number"]
        orig_cn = order["assigned_counter_number"]
        target_cn = "04" if orig_cn != "04" else "01"

        # Unauthorized reassign blocked for customer and staff
        assert (await client.post(f"/api/v1/admin/orders/{ord_num}/reassign", json={"counter_number": target_cn, "reason": "hack"}, headers=cust["headers"])).status_code == 403
        assert (await client.post(f"/api/v1/admin/orders/{ord_num}/reassign", json={"counter_number": target_cn, "reason": "hack"}, headers=s01["headers"])).status_code == 403

        # Reason required
        assert (await client.post(f"/api/v1/admin/orders/{ord_num}/reassign", json={"counter_number": target_cn, "reason": ""}, headers=admin["headers"])).status_code == 422

        # Reassign succeeds and records audit trail
        rr = await client.post(
            f"/api/v1/admin/orders/{ord_num}/reassign",
            json={"counter_number": target_cn, "reason": "Balancing peak queue"},
            headers=admin["headers"],
        )
        assert rr.status_code == 200, rr.text
        assert rr.json()["from_counter_number"] == orig_cn
        assert rr.json()["assigned_counter_number"] == target_cn

        logs = (await client.get(f"/api/v1/admin/orders/{ord_num}/assignments", headers=admin["headers"])).json()
        assert len(logs) >= 2
        assert logs[0]["action"] == "REASSIGNED"
        assert logs[0]["reason"] == "Balancing peak queue"
        assert logs[0]["performed_by_username"] == "admin"

        # Accept & clear -> cannot reassign CLEARED order
        target_staff = await _login(client, f"staff{target_cn}", "staff")
        acc = await client.post(f"/api/v1/staff/orders/{ord_num}/accept", headers=target_staff["headers"])
        assert acc.status_code == 200
        assert acc.json()["accepted_at"] is not None
        detail = (await client.post("/api/v1/staff/verify/lookup", json={"token_or_order_number": ord_num}, headers=target_staff["headers"])).json()
        for it in detail["items"]:
            for _ in range(it["expected_quantity"]):
                assert (await client.post("/api/v1/staff/verify/scan", json={"order_number": ord_num, "scanned_barcode": it["product_barcode"]}, headers=target_staff["headers"])).status_code == 200
        assert (await client.post("/api/v1/staff/verify/complete", json={"order_number": ord_num}, headers=target_staff["headers"])).status_code == 200
        assert (await client.post(f"/api/v1/admin/orders/{ord_num}/reassign", json={"counter_number": orig_cn, "reason": "too late"}, headers=admin["headers"])).status_code == 400

    await _reset_orders_and_counters()


@pytest.mark.asyncio
async def test_pause_counter_recovers_pending_and_keeps_unassigned_recovery():
    await _reset_orders_and_counters()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _reg(client, "s2_rec")
        admin = await _login(client, "admin", "admin")

        # Close all counters -> order stays UNASSIGNED after payment
        for cn in ("01", "02", "03", "04", "07"):
            await client.patch(f"/api/v1/admin/counters/{cn}/status", json={"operational_status": "OFFLINE"}, headers=admin["headers"])

        unass_order = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        assert unass_order["assigned_counter_number"] == "UNASSIGNED"
        unass_list = (await client.get("/api/v1/admin/orchestration/unassigned", headers=admin["headers"])).json()
        assert any(o["order_number"] == unass_order["order_number"] for o in unass_list)

        # Re-open 03 -> unassigned order is automatically recovered!
        act = await client.patch("/api/v1/admin/counters/03/status", json={"operational_status": "ACTIVE"}, headers=admin["headers"])
        assert act.status_code == 200
        assert unass_order["order_number"] in act.json()["recovered_orders"]

        # Re-open 07, then pause 03 -> unstarted PENDING order migrates safely to 07
        await client.patch("/api/v1/admin/counters/07/status", json={"operational_status": "ACTIVE"}, headers=admin["headers"])
        pause = await client.patch("/api/v1/admin/counters/03/status", json={"operational_status": "PAUSED"}, headers=admin["headers"])
        assert unass_order["order_number"] in pause.json()["reassigned_stale_orders"]
        after = (await client.get(f"/api/v1/orders/{unass_order['order_number']}", headers=cust["headers"])).json()
        assert after["assigned_counter_number"] == "07"

    await _reset_orders_and_counters()


@pytest.mark.asyncio
async def test_stock_reservation_expiry_idempotent_and_paid_never_expires():
    await _reset_orders_and_counters()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _reg(client, "s2_res")
        admin = await _login(client, "admin", "admin")
        bc = SMALL_ITEM["product_barcode"]
        stock_start = (await client.get(f"/api/v1/products/barcode/{bc}")).json()["stock_qty"]

        # Unpaid deferred order reserves 2 units
        o_unpaid = await client.post(
            "/api/v1/orders",
            json={"payment_method": "DEMO", "defer_payment": True, "items": [{**SMALL_ITEM, "quantity": 2}]},
            headers=cust["headers"],
        )
        assert o_unpaid.status_code == 201
        num_unpaid = o_unpaid.json()["order_number"]

        # Paid order consumes 1 unit (must NOT expire!)
        o_paid = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        assert (await client.get(f"/api/v1/products/barcode/{bc}")).json()["stock_qty"] == stock_start - 3

        # Backdate reservation_expires_at on unpaid order past now
        async with async_session_maker() as db:
            row = (await db.execute(select(Order).where(Order.order_number == num_unpaid))).scalars().first()
            row.reservation_expires_at = utc_now_naive() - timedelta(minutes=5)
            await db.commit()

        # Run recovery twice -> stock released ONCE (2 units restored), paid order untouched
        r1 = (await client.post("/api/v1/admin/orchestration/recover", headers=admin["headers"])).json()
        r2 = (await client.post("/api/v1/admin/orchestration/recover", headers=admin["headers"])).json()
        assert num_unpaid in r1["expired_reservations"]
        assert r2["expired_reservations"] == []
        assert (await client.get(f"/api/v1/products/barcode/{bc}")).json()["stock_qty"] == stock_start - 1

        # Expired order cannot be paid; paid order still SIMULATED_SUCCESS
        assert (await client.post(f"/api/v1/orders/{num_unpaid}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])).status_code == 400
        assert (await client.get(f"/api/v1/orders/{o_paid['order_number']}", headers=cust["headers"])).json()["payment_status"] == "SIMULATED_SUCCESS"

    await _reset_orders_and_counters()


@pytest.mark.asyncio
async def test_queue_aging_fairness_and_bug008_cart_validation():
    await _reset_orders_and_counters()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _reg(client, "s2_q")
        admin = await _login(client, "admin", "admin")

        # BUG-008: nonexistent cart_id rejected
        bad = await client.post(
            "/api/v1/orders",
            json={"payment_method": "DEMO", "defer_payment": True, "cart_id": "cart_nonexistent_xyz", "items": [SMALL_ITEM]},
            headers=cust["headers"],
        )
        assert bad.status_code == 400

        # Aging prevents large older order from starving behind a brand-new small order
        o_large = await _pay_new_order(client, cust["headers"], LARGE_ITEM)
        o_small = await _pay_new_order(client, cust["headers"], SMALL_ITEM)
        async with async_session_maker() as db:
            row = (await db.execute(select(Order).where(Order.order_number == o_large["order_number"]))).scalars().first()
            row.assigned_at = utc_now_naive() - timedelta(minutes=10)
            await db.commit()

        q = (await client.get("/api/v1/admin/orchestration/queue", headers=admin["headers"])).json()
        assert q[0]["order_number"] == o_large["order_number"]
        assert q[0]["priority_score"] > q[1]["priority_score"]
        assert "Waiting" in q[0]["priority_reason"]

    await _reset_orders_and_counters()


@pytest.mark.asyncio
async def test_five_concurrent_payments_no_duplicate_assignments():
    await _reset_orders_and_counters()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        customers = [await _reg(client, f"s2_c{i}") for i in range(5)]
        pending = []
        for c in customers:
            r = await client.post("/api/v1/orders", json={"payment_method": "DEMO", "defer_payment": True, "items": [SMALL_ITEM]}, headers=c["headers"])
            assert r.status_code == 201
            pending.append((c, r.json()["order_number"]))

        pay_res = await asyncio.gather(*[
            client.post(f"/api/v1/orders/{on}/pay", json={"payment_method": "DEMO"}, headers=c["headers"])
            for c, on in pending
        ])
        assert all(r.status_code == 200 for r in pay_res)
        seen_refs = {r.json()["payment"]["payment_reference"] for r in pay_res}
        seen_orders = {r.json()["order"]["order_number"] for r in pay_res}
        assert len(seen_refs) == 5
        assert len(seen_orders) == 5
        assigned_counters = [r.json()["order"]["assigned_counter_number"] for r in pay_res]
        assert all(cn in ("01", "02", "03", "04", "07") for cn in assigned_counters)
        assert {"03", "07"}.issubset(set(assigned_counters))
        assert len(set(assigned_counters)) >= 3  # spills past express lanes once busy

    await _reset_orders_and_counters()


def test_reassignment_websocket_notifies_old_and_new_counter():
    tc = TestClient(app)

    def login(u, p):
        r = tc.post("/api/v1/auth/login", json={"username": u, "pin": "1234", "portal": p})
        assert r.status_code == 200
        return r.json()["token"]

    uname = f"s2_ws_{uuid.uuid4().hex[:6]}"
    cr = tc.post("/api/v1/auth/register", json={"username": uname, "display_name": uname, "pin": "4321"})
    cust_tok = cr.json()["token"]
    admin_tok = login("admin", "admin")
    s01_tok = login("staff01", "staff")
    s04_tok = login("staff04", "staff")

    # Reset via admin status
    tc.patch("/api/v1/admin/counters/01/status", json={"operational_status": "ACTIVE"}, headers={"Authorization": f"Bearer {admin_tok}"})
    tc.patch("/api/v1/admin/counters/04/status", json={"operational_status": "ACTIVE"}, headers={"Authorization": f"Bearer {admin_tok}"})

    o = tc.post("/api/v1/orders", json={"payment_method": "DEMO", "defer_payment": True, "items": [LARGE_ITEM]}, headers={"Authorization": f"Bearer {cust_tok}"}).json()
    p = tc.post(f"/api/v1/orders/{o['order_number']}/pay", json={"payment_method": "DEMO"}, headers={"Authorization": f"Bearer {cust_tok}"}).json()
    orig_cn = p["order"]["assigned_counter_number"]
    # Pick 01 or 04 that is not orig_cn
    old_tok = s01_tok if orig_cn == "01" else (s04_tok if orig_cn == "04" else login(f"staff{orig_cn}", "staff"))
    target_cn = "04" if orig_cn != "04" else "01"
    new_tok = s04_tok if target_cn == "04" else s01_tok

    with (
        tc.websocket_connect(f"/api/v1/ws/order/{o['order_number']}?token={cust_tok}") as ws_c,
        tc.websocket_connect(f"/api/v1/ws/counter/{orig_cn}?token={old_tok}") as ws_old,
        tc.websocket_connect(f"/api/v1/ws/counter/{target_cn}?token={new_tok}") as ws_new,
        tc.websocket_connect(f"/api/v1/ws/admin?token={admin_tok}") as ws_a,
    ):
        rr = tc.post(
            f"/api/v1/admin/orders/{o['order_number']}/reassign",
            json={"counter_number": target_cn, "reason": "WS sync test"},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert rr.status_code == 200
        for ws in (ws_c, ws_old, ws_new, ws_a):
            msg = json.loads(ws.receive_text())
            assert msg["event"] == "ORDER_REASSIGNED"
            assert msg["data"]["assigned_counter_number"] == target_cn
            assert msg["data"]["from_counter_number"] == orig_cn
