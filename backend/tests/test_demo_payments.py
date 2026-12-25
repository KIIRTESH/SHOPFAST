import asyncio
import json
import uuid
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from starlette.websockets import WebSocketDisconnect

from app.db.init_db import init_db
from app.db.session import async_session_maker
from app.main import app
from app.models.order import Order, OrderItem
from app.models.payment import Payment
from app.models.product import Product


ITEM = {
    "product_barcode": "8901058003765",  # Maggi 2-Minute Noodles (56.00)
    "product_name": "Maggi 2-Minute Noodles",
    "unit_price": 56.0,
    "quantity": 2,
}


async def _register(client: httpx.AsyncClient, prefix: str = "pay") -> dict:
    uname = f"{prefix}_{uuid.uuid4().hex[:8]}"
    r = await client.post(
        "/api/v1/auth/register",
        json={"username": uname, "display_name": f"User {uname}", "pin": "4321"},
    )
    assert r.status_code == 201, r.text
    tok = r.json()["token"]
    return {"username": uname, "token": tok, "headers": {"Authorization": f"Bearer {tok}"}}


async def _login(client: httpx.AsyncClient, username: str, portal: str) -> dict:
    r = await client.post("/api/v1/auth/login", json={"username": username, "pin": "1234", "portal": portal})
    assert r.status_code == 200, r.text
    tok = r.json()["token"]
    return {"username": username, "token": tok, "headers": {"Authorization": f"Bearer {tok}"}}


async def _create_pending_order(client: httpx.AsyncClient, headers: dict, item: dict | None = None) -> dict:
    r = await client.post(
        "/api/v1/orders",
        json={
            "payment_method": "DEMO",
            "defer_payment": True,
            "items": [item or ITEM],
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_demo_payment_happy_path_and_separate_verification():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_ok")
        other = await _register(client, "dp_oth")
        admin = await _login(client, "admin", "admin")

        an_init = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
        order = await _create_pending_order(client, cust["headers"])
        order_num = order["order_number"]

        assert order["payment_status"] == "PENDING"
        assert order["payment_mode"] == "DEMO"
        assert order["payment_reference"] is None
        assert order["verification_status"] == "PENDING"
        # Post-payment orchestration: deferred orders stay UNASSIGNED until payment succeeds.
        assert order["assigned_counter_number"] == "UNASSIGNED"

        # Unpaid order must NOT enter staff or admin active queues or be verifiable by staff.
        staff03 = await _login(client, "staff03", "staff")
        staff_active = await client.get("/api/v1/staff/orders/active", headers=staff03["headers"])
        assert all(o["order_number"] != order_num for o in staff_active.json())
        admin_active = await client.get("/api/v1/admin/orders/active?counter_number=03", headers=admin["headers"])
        assert all(o["order_number"] != order_num for o in admin_active.json())
        assert (await client.post("/api/v1/staff/verify/lookup", json={"token_or_order_number": order_num}, headers=staff03["headers"])).status_code == 400
        assert (await client.post("/api/v1/staff/verify/scan", json={"order_number": order_num, "scanned_barcode": ITEM["product_barcode"]}, headers=staff03["headers"])).status_code == 400
        assert (await client.post("/api/v1/staff/verify/complete", json={"order_number": order_num}, headers=staff03["headers"])).status_code == 400

        # Analytics counts unpaid order as pending, NOT in demo_payment_volume.
        an_before = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
        assert an_before["pending_payments_count"] == an_init["pending_payments_count"] + 1
        assert an_before["demo_payment_volume"] == an_init["demo_payment_volume"]
        assert an_before["real_payment_volume"] == 0.0
        assert an_before["checkout_attempts_count"] == an_init["checkout_attempts_count"] + 1

        # Customer confirms demo payment.
        pay_res = await client.post(
            f"/api/v1/orders/{order_num}/pay",
            json={"payment_method": "DEMO"},
            headers=cust["headers"],
        )
        assert pay_res.status_code == 200, pay_res.text
        data = pay_res.json()
        payment = data["payment"]
        paid_order = data["order"]

        counter_num = paid_order["assigned_counter_number"]
        assert counter_num and counter_num != "UNASSIGNED"
        staff = await _login(client, f"staff{counter_num}", "staff")
        other_counter = "01" if counter_num != "01" else "02"
        other_staff = await _login(client, f"staff{other_counter}", "staff")

        assert data["demo_mode"] is True
        assert payment["payment_mode"] == "DEMO"
        assert payment["payment_status"] == "SIMULATED_SUCCESS"
        assert payment["payment_reference"].startswith("DEMO-")
        assert payment["amount"] == order["total_amount"]
        assert payment["currency"] == "INR"
        assert paid_order["payment_status"] == "SIMULATED_SUCCESS"
        assert paid_order["payment_reference"] == payment["payment_reference"]
        assert paid_order["assigned_counter_number"] == counter_num
        # CRITICAL: payment success must NOT auto-clear verification.
        assert paid_order["verification_status"] == "PENDING"
        assert paid_order["is_verified_by_cashier"] is False

        # GET /payment access control: owner, assigned staff, store_admin allowed; others 403.
        assert (await client.get(f"/api/v1/orders/{order_num}/payment", headers=cust["headers"])).status_code == 200
        assert (await client.get(f"/api/v1/orders/{order_num}/payment", headers=staff["headers"])).status_code == 200
        assert (await client.get(f"/api/v1/orders/{order_num}/payment", headers=admin["headers"])).status_code == 200
        assert (await client.get(f"/api/v1/orders/{order_num}/payment", headers=other["headers"])).status_code == 403
        assert (await client.get(f"/api/v1/orders/{order_num}/payment", headers=other_staff["headers"])).status_code == 403

        # Paid order now appears in assigned counter queue with DEMO metadata.
        staff_active_after = (await client.get("/api/v1/staff/orders/active", headers=staff["headers"])).json()
        matched = [o for o in staff_active_after if o["order_number"] == order_num]
        assert len(matched) == 1
        assert matched[0]["payment_mode"] == "DEMO"
        assert matched[0]["payment_status"] == "SIMULATED_SUCCESS"
        assert matched[0]["payment_reference"] == payment["payment_reference"]

        # Staff scans all expected items, then completes; payment_status stays SIMULATED_SUCCESS.
        look = await client.post("/api/v1/staff/verify/lookup", json={"token_or_order_number": order_num}, headers=staff["headers"])
        assert look.status_code == 200
        for it in look.json()["items"]:
            for _ in range(it["expected_quantity"]):
                sc = await client.post("/api/v1/staff/verify/scan", json={"order_number": order_num, "scanned_barcode": it["product_barcode"]}, headers=staff["headers"])
                assert sc.status_code == 200
        comp = await client.post("/api/v1/staff/verify/complete", json={"order_number": order_num, "duration_seconds": 10}, headers=staff["headers"])
        assert comp.status_code == 200
        assert comp.json()["verification_status"] == "CLEARED"
        assert comp.json()["payment_status"] == "SIMULATED_SUCCESS"

        # Admin analytics separates demo volume from real payments (0.0).
        an_after = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
        assert an_after["demo_payment_volume"] == round(an_init["demo_payment_volume"] + order["total_amount"], 2)
        assert an_after["real_payment_volume"] == 0.0
        assert an_after["pending_payments_count"] == an_init["pending_payments_count"]


@pytest.mark.asyncio
async def test_demo_payment_negative_security_and_state_rules():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_sec")
        other = await _register(client, "dp_bad")
        admin = await _login(client, "admin", "admin")

        order = await _create_pending_order(client, cust["headers"])
        order_num = order["order_number"]
        staff = await _login(client, "staff03", "staff")

        # Unauthenticated, nonexistent, wrong customer, staff paying
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"})).status_code == 401
        assert (await client.post("/api/v1/orders/FS-NOPE00/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])).status_code == 404
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"}, headers=other["headers"])).status_code == 403
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"}, headers=staff["headers"])).status_code == 403

        # Invalid payment_method
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "UPI"}, headers=cust["headers"])).status_code == 422
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "BITCOIN"}, headers=cust["headers"])).status_code == 422

        # Cannot refund unpaid order
        assert (await client.post(f"/api/v1/admin/orders/{order_num}/refund", headers=admin["headers"])).status_code == 400

        # Client-forged amount, payment_status, payment_reference are ignored.
        forged_res = await client.post(
            f"/api/v1/orders/{order_num}/pay",
            json={
                "payment_method": "DEMO",
                "amount": 0.01,
                "payment_status": "REAL_PAID",
                "payment_reference": "FAKE-REF-999",
            },
            headers=cust["headers"],
        )
        assert forged_res.status_code == 200
        fp = forged_res.json()["payment"]
        assert fp["amount"] == order["total_amount"]
        assert fp["payment_status"] == "SIMULATED_SUCCESS"
        assert fp["payment_reference"] != "FAKE-REF-999"
        assert fp["payment_reference"].startswith("DEMO-")

        # Already-paid order cannot be paid again
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])).status_code == 409

        # Cancelled order cannot be paid
        cancelled = await _create_pending_order(client, cust["headers"])
        async with async_session_maker() as db:
            ord_obj = (await db.execute(select(Order).where(Order.order_number == cancelled["order_number"]))).scalars().first()
            ord_obj.verification_status = "CANCELLED"
            await db.commit()
        assert (await client.post(f"/api/v1/orders/{cancelled['order_number']}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])).status_code == 400

        # Zero-total order rejected
        zero_num = f"FS-ZERO{uuid.uuid4().hex[:4].upper()}"
        async with async_session_maker() as db:
            cust_user_id = ord_obj.user_id
            zord = Order(
                order_number=zero_num,
                customer_identifier=cust["username"],
                user_id=cust_user_id,
                subtotal=0.0,
                tax_amount=0.0,
                discount_amount=0.0,
                total_amount=0.0,
                payment_status="PENDING",
                payment_method="DEMO",
                payment_mode="DEMO",
                assigned_counter_number="01",
                qr_token=zero_num,
                verification_status="PENDING",
            )
            db.add(zord)
            await db.flush()
            db.add(OrderItem(
                order_id=zord.id,
                product_barcode=ITEM["product_barcode"],
                product_name="Zero Item",
                unit_price=0.0,
                quantity=1,
                total_price=0.0,
            ))
            await db.commit()
        assert (await client.post(f"/api/v1/orders/{zero_num}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])).status_code == 400


@pytest.mark.asyncio
async def test_demo_payment_idempotency_and_concurrency():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_idem")
        other = await _register(client, "dp_idem2")
        order = await _create_pending_order(client, cust["headers"])
        order_num = order["order_number"]
        key = f"payk_{uuid.uuid4().hex[:10]}"

        r1 = await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO", "idempotency_key": key}, headers=cust["headers"])
        r2 = await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO", "idempotency_key": key}, headers=cust["headers"])
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json()["payment"]["payment_reference"] == r2.json()["payment"]["payment_reference"]

        # Another customer reusing key gets 409
        other_ord = await _create_pending_order(client, other["headers"])
        assert (await client.post(f"/api/v1/orders/{other_ord['order_number']}/pay", json={"payment_method": "DEMO", "idempotency_key": key}, headers=other["headers"])).status_code == 409

        # 6 concurrent payment attempts with distinct keys -> exactly 1 succeeds, 5 get 409
        conc_ord = await _create_pending_order(client, cust["headers"])
        conc_res = await asyncio.gather(*[
            client.post(
                f"/api/v1/orders/{conc_ord['order_number']}/pay",
                json={"payment_method": "DEMO", "idempotency_key": f"ck_{idx}_{uuid.uuid4().hex[:6]}"},
                headers=cust["headers"],
            )
            for idx in range(6)
        ])
        assert sorted(r.status_code for r in conc_res) == [200, 409, 409, 409, 409, 409]
        async with async_session_maker() as db:
            rows = (await db.execute(select(Payment).where(Payment.order_id == conc_ord["id"]))).scalars().all()
            assert len(rows) == 1
            assert rows[0].payment_status == "SIMULATED_SUCCESS"


@pytest.mark.asyncio
async def test_demo_payment_db_failure_rolls_back_atomically(monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_rb")
        order = await _create_pending_order(client, cust["headers"])
        order_num = order["order_number"]

        from sqlalchemy.ext.asyncio import AsyncSession
        orig_commit = AsyncSession.commit
        failed_once = {"done": False}

        async def boom_commit(self):
            if not failed_once["done"]:
                failed_once["done"] = True
                raise OperationalError("COMMIT", {}, Exception("simulated db failure"))
            return await orig_commit(self)

        monkeypatch.setattr(AsyncSession, "commit", boom_commit)
        resp = await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])
        assert resp.status_code == 503
        assert failed_once["done"] is True

        async with async_session_maker() as db:
            ord_after = (await db.execute(select(Order).where(Order.order_number == order_num))).scalars().first()
            pays = (await db.execute(select(Payment).where(Payment.order_id == order["id"]))).scalars().all()
            assert ord_after.payment_status == "PENDING"
            assert ord_after.payment_reference is None
            assert pays == []


@pytest.mark.asyncio
async def test_demo_payment_simulated_refund_and_idempotency():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_ref")
        admin = await _login(client, "admin", "admin")

        an_before = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
        stock_before = (await client.get(f"/api/v1/products/barcode/{ITEM['product_barcode']}")).json()["stock_qty"]
        order = await _create_pending_order(client, cust["headers"])
        order_num = order["order_number"]
        assert (await client.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])).status_code == 200

        stock_after_pay = (await client.get(f"/api/v1/products/barcode/{ITEM['product_barcode']}")).json()["stock_qty"]
        assert stock_after_pay == stock_before - ITEM["quantity"]

        # First simulated refund restores stock and marks SIMULATED_REFUNDED.
        ref1 = await client.post(f"/api/v1/admin/orders/{order_num}/refund", headers=admin["headers"])
        assert ref1.status_code == 200
        assert ref1.json()["payment_status"] == "SIMULATED_REFUNDED"
        assert ref1.json()["verification_status"] == "CANCELLED"
        assert ref1.json()["payment_mode"] == "DEMO"

        # Repeated refund does NOT double-restore stock.
        ref2 = await client.post(f"/api/v1/admin/orders/{order_num}/refund", headers=admin["headers"])
        assert ref2.status_code == 200
        assert ref2.json()["payment_status"] == "SIMULATED_REFUNDED"
        stock_after_ref = (await client.get(f"/api/v1/products/barcode/{ITEM['product_barcode']}")).json()["stock_qty"]
        assert stock_after_ref == stock_before

        async with async_session_maker() as db:
            pay = (await db.execute(select(Payment).where(Payment.order_id == order["id"]))).scalars().first()
            assert pay.payment_status == "SIMULATED_REFUNDED"

        an = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
        assert an["demo_payment_volume"] == an_before["demo_payment_volume"]
        assert an["real_payment_volume"] == 0.0
        assert an["refunded_payments_count"] == an_before["refunded_payments_count"] + 1
        assert an["refunded_payments_volume"] == round(an_before["refunded_payments_volume"] + order["total_amount"], 2)


def test_demo_payment_websocket_sync_and_recovery():
    tc = TestClient(app)

    def reg(prefix: str) -> dict:
        uname = f"{prefix}_{uuid.uuid4().hex[:8]}"
        r = tc.post("/api/v1/auth/register", json={"username": uname, "display_name": uname, "pin": "4321"})
        assert r.status_code == 201
        tok = r.json()["token"]
        return {"token": tok, "headers": {"Authorization": f"Bearer {tok}"}}

    def login(username: str, portal: str) -> str:
        r = tc.post("/api/v1/auth/login", json={"username": username, "pin": "1234", "portal": portal})
        assert r.status_code == 200
        return r.json()["token"]

    cust = reg("ws_pay_c")
    other = reg("ws_pay_o")
    admin_tok = login("admin", "admin")

    ord_res = tc.post("/api/v1/orders", json={"payment_method": "DEMO", "defer_payment": True, "items": [ITEM]}, headers=cust["headers"])
    assert ord_res.status_code == 201
    order = ord_res.json()
    order_num = order["order_number"]
    assert order["assigned_counter_number"] == "UNASSIGNED"
    staff_tokens = {cn: login(f"staff{cn}", "staff") for cn in ("01", "02", "03", "04", "07")}

    # Unauthorized user rejected from order WS
    with pytest.raises(WebSocketDisconnect) as exc:
        with tc.websocket_connect(f"/api/v1/ws/order/{order_num}?token={other['token']}"):
            pass
    assert exc.value.code == 1008

    with (
        tc.websocket_connect(f"/api/v1/ws/order/{order_num}?token={cust['token']}") as ws_cust,
        tc.websocket_connect(f"/api/v1/ws/counter/01?token={staff_tokens['01']}") as ws_s01,
        tc.websocket_connect(f"/api/v1/ws/counter/02?token={staff_tokens['02']}") as ws_s02,
        tc.websocket_connect(f"/api/v1/ws/counter/03?token={staff_tokens['03']}") as ws_s03,
        tc.websocket_connect(f"/api/v1/ws/counter/04?token={staff_tokens['04']}") as ws_s04,
        tc.websocket_connect(f"/api/v1/ws/counter/07?token={staff_tokens['07']}") as ws_s07,
        tc.websocket_connect(f"/api/v1/ws/admin?token={admin_tok}") as ws_admin,
        tc.websocket_connect(f"/api/v1/ws/store-overview?token={other['token']}") as ws_global,
    ):
        ws_by_counter = {"01": ws_s01, "02": ws_s02, "03": ws_s03, "04": ws_s04, "07": ws_s07}
        pay_res = tc.post(f"/api/v1/orders/{order_num}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])
        assert pay_res.status_code == 200
        pay_ref = pay_res.json()["payment"]["payment_reference"]
        cntr = pay_res.json()["order"]["assigned_counter_number"]
        assert cntr in ws_by_counter
        ws_staff = ws_by_counter[cntr]

        cust_events = [json.loads(ws_cust.receive_text()) for _ in range(7)]
        staff_events = [json.loads(ws_staff.receive_text()) for _ in range(9)]
        admin_events = [json.loads(ws_admin.receive_text()) for _ in range(8)]

        for evs in (cust_events, staff_events, admin_events):
            names = {e["event"] for e in evs}
            assert {"PAYMENT_CREATED", "PAYMENT_SUCCEEDED", "ORDER_PAYMENT_UPDATED", "COUNTER_ASSIGNED", "ORDER_ASSIGNED", "ORDER_QUEUED", "NEW_ORDER_ASSIGNED"}.issubset(names)
            pay_ev = next(e for e in evs if e["event"] == "PAYMENT_SUCCEEDED")
            assert pay_ev["data"]["payment_reference"] == pay_ref
            assert pay_ev["data"]["payment_mode"] == "DEMO"
            assert pay_ev["data"]["payment_status"] == "SIMULATED_SUCCESS"

        assert "NEW_ORDER" in {e["event"] for e in staff_events}
        assert "NEW_TRANSACTION" in {e["event"] for e in admin_events}

        # Verify global channel never received private payment events (ping responds directly).
        ws_global.send_text("ping")
        assert ws_global.receive_text() == '{"event":"pong"}'

    # After disconnect/reconnect, REST recovery returns exact payment state.
    rec = tc.get(f"/api/v1/orders/{order_num}/payment", headers=cust["headers"])
    assert rec.status_code == 200
    assert rec.json()["payment_reference"] == pay_ref
    assert rec.json()["payment_status"] == "SIMULATED_SUCCESS"


@pytest.mark.asyncio
async def test_legacy_order_creates_traceable_payment_record_and_migration_idempotent():
    await init_db()
    await init_db()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_leg")
        res = await client.post("/api/v1/orders", json={"payment_method": "UPI", "items": [ITEM]}, headers=cust["headers"])
        assert res.status_code == 201
        order = res.json()
        assert order["payment_status"] == "PAID"
        assert order["payment_mode"] == "DEMO"
        assert order["payment_reference"] and order["payment_reference"].startswith("DEMO-")

        pay_res = await client.get(f"/api/v1/orders/{order['order_number']}/payment", headers=cust["headers"])
        assert pay_res.status_code == 200
        assert pay_res.json()["payment_status"] == "SIMULATED_SUCCESS"
        assert pay_res.json()["payment_mode"] == "DEMO"
        assert pay_res.json()["payment_reference"] == order["payment_reference"]


@pytest.mark.asyncio
async def test_no_active_counters_keeps_paid_order_unassigned_for_admin():
    from sqlalchemy import update
    from app.models.counter import Counter

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_unass")
        admin = await _login(client, "admin", "admin")
        an_before = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()

        order = await _create_pending_order(client, cust["headers"])
        async with async_session_maker() as db:
            await db.execute(update(Counter).values(is_active=False))
            await db.commit()
        try:
            pay_res = await client.post(
                f"/api/v1/orders/{order['order_number']}/pay",
                json={"payment_method": "DEMO"},
                headers=cust["headers"],
            )
            assert pay_res.status_code == 200, pay_res.text
            assert pay_res.json()["payment"]["payment_status"] == "SIMULATED_SUCCESS"
            assert pay_res.json()["order"]["assigned_counter_number"] == "UNASSIGNED"

            an_after = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
            assert an_after["unassigned_orders_count"] == an_before["unassigned_orders_count"] + 1
        finally:
            async with async_session_maker() as db:
                await db.execute(update(Counter).values(is_active=True))
                await db.commit()


@pytest.mark.asyncio
async def test_discrepancy_flag_persists_and_shows_in_analytics():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        cust = await _register(client, "dp_flag")
        admin = await _login(client, "admin", "admin")
        an_before = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()

        order = await _create_pending_order(client, cust["headers"])
        pay = await client.post(f"/api/v1/orders/{order['order_number']}/pay", json={"payment_method": "DEMO"}, headers=cust["headers"])
        assert pay.status_code == 200
        cntr = pay.json()["order"]["assigned_counter_number"]
        staff = await _login(client, f"staff{cntr}", "staff")

        # Unexpected item -> SEND_TO_REGULAR_CHECKOUT persists FLAGGED.
        disc = await client.post(
            "/api/v1/staff/verify/discrepancy-action",
            json={
                "order_number": order["order_number"],
                "scanned_barcode": "8901719128608",
                "action": "SEND_TO_REGULAR_CHECKOUT",
                "counter_number": cntr,
            },
            headers=staff["headers"],
        )
        assert disc.status_code == 200
        assert disc.json()["verification_status"] == "FLAGGED"

        an_after = (await client.get("/api/v1/admin/analytics", headers=admin["headers"])).json()
        assert an_after["flagged_discrepancies_count"] == an_before["flagged_discrepancies_count"] + 1
        assert an_after["total_customers_count"] >= 1
        assert an_after["simulated_payments_count"] >= an_before["simulated_payments_count"] + 1
