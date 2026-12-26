import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.db.session import async_session_maker
from app.main import app
from app.models.order import Order
from app.models.shopping_session import ShoppingSession
from app.services.orchestration_service import expire_stale_reservations

REPO_ROOT = Path(__file__).resolve().parents[2]


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_bug_stab_001_cart_sync_live_product_and_blocks_inactive_patch(admin_auth_headers, customer_auth_headers):
    """BUG-STAB-001: Cart reads must reflect live product price/name and zero stock when deactivated, and PATCH must reject >0 qty for inactive items."""
    tag = uuid.uuid4().hex[:6]
    bc = f"STAB1{tag.upper()}"
    async with _client() as c:
        prod = await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc, "name": "Stab Original Item", "price": 50.0, "stock_qty": 5, "category": "General"},
        )
        assert prod.status_code == 201, prod.text

        sess = (await c.get("/api/v1/customer/sessions/current", headers=customer_auth_headers)).json()
        cid = sess["cart_id"]

        added = await c.post(
            f"/api/v1/carts/{cid}/items",
            headers=customer_auth_headers,
            json={"barcode": bc, "quantity": 1},
        )
        assert added.status_code == 200, added.text

        # Admin edits price & name after item was added to cart
        edited = await c.patch(
            f"/api/v1/admin/products/{bc}",
            headers=admin_auth_headers,
            json={"price": 80.0, "name": "Stab Updated Item"},
        )
        assert edited.status_code == 200, edited.text

        live_cart = await c.get(f"/api/v1/carts/{cid}", headers=customer_auth_headers)
        assert live_cart.status_code == 200
        cart_json = live_cart.json()
        itm = next(i for i in cart_json["items"] if i["product_barcode"] == bc)
        assert itm["unit_price"] == 80.0
        assert itm["product_name"] == "Stab Updated Item"
        assert cart_json["subtotal"] == 80.0
        assert cart_json["tax_amount"] == 4.0

        # Admin deactivates the product
        deact = await c.patch(
            f"/api/v1/admin/products/{bc}",
            headers=admin_auth_headers,
            json={"is_active": False},
        )
        assert deact.status_code == 200, deact.text

        after_deact = (await c.get(f"/api/v1/carts/{cid}", headers=customer_auth_headers)).json()
        itm_after = next(i for i in after_deact["items"] if i["product_barcode"] == bc)
        assert itm_after["stock_qty"] == 0

        # Updating quantity > 0 on a deactivated product must be rejected with 400
        patch_inc = await c.patch(
            f"/api/v1/carts/{cid}/items/{bc}",
            headers=customer_auth_headers,
            json={"quantity": 2},
        )
        assert patch_inc.status_code == 400

        # Removing deactivated item (quantity == 0) must still succeed
        patch_rm = await c.patch(
            f"/api/v1/carts/{cid}/items/{bc}",
            headers=customer_auth_headers,
            json={"quantity": 0},
        )
        assert patch_rm.status_code == 200


@pytest.mark.asyncio
async def test_bug_stab_002_admin_pending_filter_excludes_cancelled_and_refund_concurrent_with_adjust(admin_auth_headers, customer_auth_headers):
    """BUG-STAB-002: PENDING transaction filter must exclude CANCELLED/FAILED orders, and /refund + /adjust-stock races must serialize cleanly."""
    tag = uuid.uuid4().hex[:6]
    bc = f"STAB2{tag.upper()}"
    async with _client() as c:
        prod = await c.post(
            "/api/v1/admin/products",
            headers=admin_auth_headers,
            json={"barcode": bc, "name": "Stab Refund Race Item", "price": 60.0, "stock_qty": 10, "category": "General"},
        )
        assert prod.status_code == 201, prod.text

        # Create deferred order and expire its reservation so payment_status becomes CANCELLED
        def_ord = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"stab2_exp_{tag}",
                "items": [{"product_barcode": bc, "product_name": "Race", "unit_price": 60.0, "quantity": 2}],
            },
        )
        assert def_ord.status_code == 201, def_ord.text
        cancelled_num = def_ord.json()["order_number"]

        past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=20)
        async with async_session_maker() as db:
            row = (await db.execute(select(Order).where(Order.order_number == cancelled_num))).scalars().first()
            row.reservation_expires_at = past
            await db.commit()
        async with async_session_maker() as db:
            await expire_stale_reservations(db)
            await db.commit()

        # Also verify FAILED order is excluded from status_filter=PENDING
        fail_ord = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"stab2_fail_{tag}",
                "items": [{"product_barcode": bc, "product_name": "Race", "unit_price": 60.0, "quantity": 1}],
            },
        )
        assert fail_ord.status_code == 201
        failed_num = fail_ord.json()["order_number"]
        async with async_session_maker() as db:
            row_f = (await db.execute(select(Order).where(Order.order_number == failed_num))).scalars().first()
            row_f.payment_status = "FAILED"
            await db.commit()

        pending_tx = (await c.get("/api/v1/admin/transactions?status=PENDING&limit=200", headers=admin_auth_headers)).json()
        pending_nums = {t["order_number"] for t in pending_tx}
        assert cancelled_num not in pending_nums
        assert failed_num not in pending_nums

        # Now place a PAID order qty=3 and race /refund with /adjust-stock on the same product
        inv_before = (await c.get(f"/api/v1/admin/products/inventory-summary?search={bc}", headers=admin_auth_headers)).json()[0]
        start_avail = inv_before["available_stock"]

        paid_ord = await c.post(
            "/api/v1/orders",
            headers=customer_auth_headers,
            json={
                "payment_method": "DEMO",
                "defer_payment": False,
                "idempotency_key": f"stab2_paid_{tag}",
                "items": [{"product_barcode": bc, "product_name": "Race", "unit_price": 60.0, "quantity": 3}],
            },
        )
        assert paid_ord.status_code == 201, paid_ord.text
        paid_num = paid_ord.json()["order_number"]

        rf, adj = await asyncio.gather(
            c.post(f"/api/v1/admin/orders/{paid_num}/refund", headers=admin_auth_headers),
            c.post(
                f"/api/v1/admin/products/{bc}/adjust-stock",
                headers=admin_auth_headers,
                json={"delta": 5, "reason": "Concurrent restock", "idempotency_key": f"stab2_adj_{tag}"},
            ),
        )
        assert rf.status_code == 200, rf.text
        assert adj.status_code == 200, adj.text
        inv_after = (await c.get(f"/api/v1/admin/products/inventory-summary?search={bc}", headers=admin_auth_headers)).json()[0]
        assert inv_after["available_stock"] == start_avail + 5


@pytest.mark.asyncio
async def test_bug_stab_003_admin_get_endpoints_do_not_mutate_sessions(admin_auth_headers, customer_auth_headers):
    """BUG-STAB-003: GET /admin/customers, /sessions, and /carts must be strictly read-only and never commit EXPIRED writes."""
    async with _client() as c:
        sess = (await c.get("/api/v1/customer/sessions/current", headers=customer_auth_headers)).json()
        code = sess["session_code"]

        stale_dt = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=240)
        async with async_session_maker() as db:
            row = (await db.execute(select(ShoppingSession).where(ShoppingSession.session_code == code))).scalars().first()
            assert row is not None
            row.last_activity_at = stale_dt
            row.expires_at = stale_dt
            row.status = "ACTIVE"
            await db.commit()

        assert (await c.get("/api/v1/admin/customers", headers=admin_auth_headers)).status_code == 200
        assert (await c.get("/api/v1/admin/sessions", headers=admin_auth_headers)).status_code == 200
        assert (await c.get("/api/v1/admin/carts", headers=admin_auth_headers)).status_code == 200

        async with async_session_maker() as db:
            row_after = (await db.execute(select(ShoppingSession).where(ShoppingSession.session_code == code))).scalars().first()
            assert row_after.status == "ACTIVE"


def test_bug_stab_004_customer_checkout_and_cart_concurrency_guards():
    """BUG-STAB-004: Checkout must clear stale pendingPaymentOrder on 400/404/409, and cart mutations must serialize cleanly."""
    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "_enqueueCartOp" in index_html
    assert "state.pendingPaymentOrder = null" in index_html
    assert "[400, 404, 409]" in index_html or "status === 400 || status === 404 || status === 409" in index_html


def test_bug_stab_005_staff_and_admin_portal_cleanup_and_guards():
    """BUG-STAB-005: Staff logout/reassignment/camera cleanup and Admin WS timer cleanup + refund guard must exist."""
    staff_html = (REPO_ROOT / "frontend" / "staff.html").read_text(encoding="utf-8")
    admin_html = (REPO_ROOT / "frontend" / "admin.html").read_text(encoding="utf-8")

    assert "typeof switchTab === 'function'" not in staff_html
    assert "switchStaffTab('tab-verify')" in staff_html
    assert "finishAndResetVerification()" in staff_html
    assert "if (!state.cameraActive)" in staff_html

    assert "clearTimeout(adminWsTimer)" in admin_html
    assert "adminWsStatus" in admin_html
    assert "refundInFlight" in admin_html
