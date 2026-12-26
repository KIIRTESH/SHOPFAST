import asyncio
import sqlite3
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import engine
from app.main import app
from app.models.cart import Cart
from app.models.session import UserSession
from app.models.shopping_session import ShoppingSession
from app.models.user import User


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_customer_register_profile_edit_and_isolation():
    tag = uuid.uuid4().hex[:6]
    email_a = f"alice_{tag}@example.com"
    email_b = f"bob_{tag}@example.com"

    async with _client() as c:
        # Invalid email & phone rejected
        bad_em = await c.post(
            "/api/v1/auth/register",
            json={"username": f"bad_{tag}", "display_name": "Bad", "pin": "1234", "email": "not-an-email"},
        )
        assert bad_em.status_code == 422
        bad_ph = await c.post(
            "/api/v1/auth/register",
            json={"username": f"badp_{tag}", "display_name": "Bad", "pin": "1234", "phone": "12"},
        )
        assert bad_ph.status_code == 422

        ra = await c.post(
            "/api/v1/auth/register",
            json={
                "username": f"alice_{tag}",
                "display_name": "Alice Shopper",
                "pin": "4321",
                "email": email_a,
                "phone": "9876543210",
            },
        )
        assert ra.status_code == 201, ra.text
        tok_a = ra.json()["token"]
        assert ra.json()["email"] == email_a
        assert ra.json()["is_guest"] is False

        # Duplicate email rejected
        dup = await c.post(
            "/api/v1/auth/register",
            json={"username": f"alice2_{tag}", "display_name": "Dup", "pin": "1234", "email": email_a},
        )
        assert dup.status_code == 409

        rb = await c.post(
            "/api/v1/auth/register",
            json={"username": f"bob_{tag}", "display_name": "Bob", "pin": "1234", "email": email_b},
        )
        assert rb.status_code == 201
        tok_b = rb.json()["token"]

        # Profile read & edit; server ignores role/is_guest spoofing
        upd = await c.patch(
            "/api/v1/customer/profile",
            headers=_hdr(tok_a),
            json={"display_name": "Alice Updated", "phone": "9998887776", "role": "store_admin", "is_guest": True},
        )
        assert upd.status_code == 200, upd.text
        prof = upd.json()
        assert prof["display_name"] == "Alice Updated"
        assert prof["phone"] == "9998887776"
        assert prof["role"] == "customer"
        assert prof["is_guest"] is False
        assert prof["last_seen_at"] is not None

        # Cannot steal another customer's email
        clash = await c.patch(
            "/api/v1/customer/profile",
            headers=_hdr(tok_b),
            json={"email": email_a},
        )
        assert clash.status_code == 409

        # Guest cannot edit profile
        gr = await c.post("/api/v1/auth/guest")
        assert gr.status_code == 201 or gr.status_code == 200
        tok_g = gr.json()["token"]
        assert gr.json()["is_guest"] is True
        g_edit = await c.patch("/api/v1/customer/profile", headers=_hdr(tok_g), json={"display_name": "Nope"})
        assert g_edit.status_code == 403

        # Logout revokes token
        lo = await c.post("/api/v1/auth/logout", headers=_hdr(tok_b))
        assert lo.status_code == 204
        me_after = await c.get("/api/v1/auth/me", headers=_hdr(tok_b))
        assert me_after.status_code == 401


@pytest.mark.asyncio
async def test_session_recovery_multitab_expiry_abandon_and_completion():
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        r = await c.post(
            "/api/v1/auth/register",
            json={"username": f"sess_{tag}", "display_name": "Session User", "pin": "1234"},
        )
        assert r.status_code == 201
        tok = r.json()["token"]

        # Repeated calls return exact same session_code and cart_id (no duplicates on refresh)
        s1 = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(tok))).json()
        s2 = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(tok))).json()
        assert s1["session_code"] == s2["session_code"]
        assert s1["cart_id"] == s2["cart_id"]
        assert s1["status"] == "ACTIVE"

        # 5 concurrent multi-tab calls serialize to the same single session/cart
        multi = await asyncio.gather(
            *[c.get("/api/v1/customer/sessions/current", headers=_hdr(tok)) for _ in range(5)]
        )
        codes = {resp.json()["session_code"] for resp in multi}
        carts = {resp.json()["cart_id"] for resp in multi}
        assert len(codes) == 1 and len(carts) == 1

        cart_id = s1["cart_id"]
        add = await c.post(
            f"/api/v1/carts/{cart_id}/items",
            headers=_hdr(tok),
            json={"barcode": "8901058003765", "quantity": 1},
        )
        assert add.status_code == 200, add.text

        # Explicit abandon transitions session & cart to ABANDONED; next call creates fresh trip
        ab = await c.post("/api/v1/customer/sessions/abandon", headers=_hdr(tok))
        assert ab.status_code == 200
        assert ab.json()["status"] == "ABANDONED"

        s3 = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(tok))).json()
        assert s3["session_code"] != s1["session_code"]
        assert s3["cart_id"] != cart_id
        assert s3["status"] == "ACTIVE"

        # Expiry: backdate expires_at in DB, confirm session flips to EXPIRED without touching orders
        async with AsyncSession(engine) as db:
            await db.execute(
                update(ShoppingSession)
                .where(ShoppingSession.session_code == s3["session_code"])
                .values(expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5))
            )
            await db.commit()

        s4 = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(tok))).json()
        assert s4["session_code"] != s3["session_code"]
        async with AsyncSession(engine) as db:
            old_s3 = (await db.execute(select(ShoppingSession).where(ShoppingSession.session_code == s3["session_code"]))).scalars().first()
            assert old_s3.status == "EXPIRED"

        # Checkout -> CHECKOUT -> Pay -> COMPLETED -> cart immutable (409) -> new trip never reopens old order
        cart4 = s4["cart_id"]
        add4 = await c.post(
            f"/api/v1/carts/{cart4}/items",
            headers=_hdr(tok),
            json={"barcode": "8901058003765", "quantity": 2},
        )
        assert add4.status_code == 200
        ord_res = await c.post(
            "/api/v1/orders",
            headers=_hdr(tok),
            json={
                "cart_id": cart4,
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s3_ord_{tag}",
                "items": [{"product_barcode": "8901058003765", "product_name": "Maggi", "unit_price": 0.01, "quantity": 2}],
            },
        )
        assert ord_res.status_code == 201, ord_res.text
        order_num = ord_res.json()["order_number"]

        mid_s = (await c.get("/api/v1/customer/sessions", headers=_hdr(tok))).json()
        s4_mid = next(x for x in mid_s if x["session_code"] == s4["session_code"])
        assert s4_mid["status"] == "CHECKOUT"
        assert s4_mid["order_number"] == order_num

        # Mutating COMPLETED cart is rejected
        mut_done = await c.post(
            f"/api/v1/carts/{cart4}/items",
            headers=_hdr(tok),
            json={"barcode": "8901719128608", "quantity": 1},
        )
        assert mut_done.status_code == 409

        # Pay completes session
        pay_res = await c.post(
            f"/api/v1/orders/{order_num}/pay",
            headers=_hdr(tok),
            json={"payment_method": "DEMO", "idempotency_key": f"s3_pay_{tag}"},
        )
        assert pay_res.status_code == 200, pay_res.text

        done_s = (await c.get("/api/v1/customer/sessions", headers=_hdr(tok))).json()
        s4_done = next(x for x in done_s if x["session_code"] == s4["session_code"])
        assert s4_done["status"] == "COMPLETED"
        assert s4_done["completed_at"] is not None

        # Payment history scoped to owner
        pays = (await c.get("/api/v1/customer/payments", headers=_hdr(tok))).json()
        assert len(pays) == 1 and pays[0]["order_number"] == order_num
        assert pays[0]["payment_mode"] == "DEMO" and pays[0]["payment_status"] == "SIMULATED_SUCCESS"

        # Next /sessions/current yields a fresh session and never reopens completed order
        s5 = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(tok))).json()
        assert s5["session_code"] != s4["session_code"]
        assert s5["order_id"] is None and s5["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_guest_to_account_linking_and_negative_checks():
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        # Guest 1 shops, completes one order, AND leaves one active item in a new cart
        g1 = (await c.post("/api/v1/auth/guest")).json()
        gtok = g1["token"]
        gs = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(gtok))).json()
        await c.post(
            f"/api/v1/carts/{gs['cart_id']}/items",
            headers=_hdr(gtok),
            json={"barcode": "8901719128608", "quantity": 1},
        )
        ord_res = await c.post(
            "/api/v1/orders",
            headers=_hdr(gtok),
            json={
                "cart_id": gs["cart_id"],
                "payment_method": "DEMO",
                "defer_payment": True,
                "idempotency_key": f"s3_g_{tag}",
                "items": [{"product_barcode": "8901719128608", "product_name": "Parle-G", "unit_price": 25.0, "quantity": 1}],
            },
        )
        assert ord_res.status_code == 201
        g_order_num = ord_res.json()["order_number"]
        await c.post(
            f"/api/v1/orders/{g_order_num}/pay",
            headers=_hdr(gtok),
            json={"payment_method": "DEMO", "idempotency_key": f"s3_gp_{tag}"},
        )
        gs2 = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(gtok))).json()
        await c.post(
            f"/api/v1/carts/{gs2['cart_id']}/items",
            headers=_hdr(gtok),
            json={"barcode": "8902519009807", "quantity": 2},
        )

        # Register real customer and link guest history inline via guest_token
        reg = await c.post(
            "/api/v1/auth/register",
            json={
                "username": f"linked_{tag}",
                "display_name": "Linked User",
                "pin": "5678",
                "email": f"linked_{tag}@example.com",
                "guest_token": gtok,
            },
        )
        assert reg.status_code == 201, reg.text
        ltok = reg.json()["token"]
        lsum = reg.json()["guest_link_summary"]
        assert lsum["linked_orders"] == 1
        assert lsum["linked_payments"] == 1
        assert lsum["linked_sessions"] >= 2

        # Old guest token is permanently revoked (cannot be reused or replayed)
        assert (await c.get("/api/v1/auth/me", headers=_hdr(gtok))).status_code == 401
        assert (await c.post("/api/v1/customer/link-guest", headers=_hdr(ltok), json={"guest_token": gtok})).status_code == 401

        # Registered user now owns the order, payment, and active cart items with zero duplicates
        orders = (await c.get("/api/v1/customer/orders", headers=_hdr(ltok))).json()
        assert [o["order_number"] for o in orders] == [g_order_num]
        pays = (await c.get("/api/v1/customer/payments", headers=_hdr(ltok))).json()
        assert len(pays) == 1
        cur = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(ltok))).json()
        cart_read = (await c.get(f"/api/v1/carts/{cur['cart_id']}", headers=_hdr(ltok))).json()
        assert any(i["product_barcode"] == "8902519009807" and i["quantity"] == 2 for i in cart_read["items"])

        # Active cart merge case: second guest adds overlapping item and links into existing account
        g2 = (await c.post("/api/v1/auth/guest")).json()
        g2tok = g2["token"]
        g2s = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(g2tok))).json()
        await c.post(
            f"/api/v1/carts/{g2s['cart_id']}/items",
            headers=_hdr(g2tok),
            json={"barcode": "8902519009807", "quantity": 1},
        )
        m_res = await c.post("/api/v1/customer/link-guest", headers=_hdr(ltok), json={"guest_token": g2tok})
        assert m_res.status_code == 200, m_res.text
        assert m_res.json()["merged_items"] == 1
        merged_cart = (await c.get(f"/api/v1/carts/{cur['cart_id']}", headers=_hdr(ltok))).json()
        nb = [i for i in merged_cart["items"] if i["product_barcode"] == "8902519009807"]
        assert len(nb) == 1 and nb[0]["quantity"] == 3

        # Negative security checks
        # 1) Cannot link a registered user's token
        other = (await c.post("/api/v1/auth/register", json={"username": f"oth_{tag}", "display_name": "Other", "pin": "1234"})).json()
        assert (await c.post("/api/v1/customer/link-guest", headers=_hdr(ltok), json={"guest_token": other["token"]})).status_code == 403
        # 2) Self-link rejected
        assert (await c.post("/api/v1/customer/link-guest", headers=_hdr(ltok), json={"guest_token": ltok})).status_code == 400
        # 3) Guest cannot link another guest
        g3 = (await c.post("/api/v1/auth/guest")).json()
        g4 = (await c.post("/api/v1/auth/guest")).json()
        assert (await c.post("/api/v1/customer/link-guest", headers=_hdr(g3["token"]), json={"guest_token": g4["token"]})).status_code == 400
        # 4) Expired guest token rejected
        async with AsyncSession(engine) as db:
            await db.execute(
                update(UserSession)
                .where(UserSession.token == g4["token"])
                .values(expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2))
            )
            await db.commit()
        assert (await c.post("/api/v1/customer/link-guest", headers=_hdr(ltok), json={"guest_token": g4["token"]})).status_code == 401


@pytest.mark.asyncio
async def test_admin_customers_sessions_carts_and_rbac(admin_auth_headers, customer_auth_headers):
    tag = uuid.uuid4().hex[:6]
    async with _client() as c:
        # Staff login (counter 01) must be denied admin customer/session/cart views
        st = await c.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234", "portal": "staff"})
        assert st.status_code == 200
        staff_hdr = _hdr(st.json()["token"])

        for path in ("/api/v1/admin/customers", "/api/v1/admin/sessions", "/api/v1/admin/carts"):
            assert (await c.get(path, headers=customer_auth_headers)).status_code == 403
            assert (await c.get(path, headers=staff_hdr)).status_code == 403
            assert (await c.get(path)).status_code == 401

        # Create customer + session + active cart + completed order
        reg = (await c.post(
            "/api/v1/auth/register",
            json={"username": f"dir_{tag}", "display_name": f"Directory {tag}", "pin": "1234", "email": f"dir_{tag}@example.com"},
        )).json()
        utok = reg["token"]
        uid = reg["user_id"]
        sess = (await c.get("/api/v1/customer/sessions/current", headers=_hdr(utok))).json()
        await c.post(
            f"/api/v1/carts/{sess['cart_id']}/items",
            headers=_hdr(utok),
            json={"barcode": "8901058003765", "quantity": 1},
        )

        # Admin searches & inspects directory without exposing secrets
        clist = await c.get(f"/api/v1/admin/customers?type=registered&search={tag}", headers=admin_auth_headers)
        assert clist.status_code == 200, clist.text
        rows = clist.json()
        assert len(rows) == 1
        assert rows[0]["username"] == f"dir_{tag}"
        assert rows[0]["active_cart_items"] == 1
        assert "pin_hash" not in rows[0] and "pin_salt" not in rows[0] and "token" not in rows[0]

        # Active carts monitor shows the unsubmitted cart
        carts = (await c.get("/api/v1/admin/carts?status=ACTIVE", headers=admin_auth_headers)).json()
        assert any(ct["cart_id"] == sess["cart_id"] and ct["item_count"] == 1 for ct in carts)

        # Sessions listing shows ACTIVE session
        sessions = (await c.get(f"/api/v1/admin/sessions?status=ACTIVE&search={tag}", headers=admin_auth_headers)).json()
        assert any(s["session_code"] == sess["session_code"] for s in sessions)

        # Customer detail returns real stored timeline events only
        det = await c.get(f"/api/v1/admin/customers/{uid}", headers=admin_auth_headers)
        assert det.status_code == 200, det.text
        payload = det.json()
        ev_types = [e["event_type"] for e in payload["timeline"]]
        assert "CUSTOMER_CREATED" in ev_types
        assert "SESSION_STARTED" in ev_types
        assert "CART_UPDATED" in ev_types
        assert (await c.get(f"/api/v1/admin/customers/{uid}", headers=customer_auth_headers)).status_code == 403
        assert (await c.get(f"/api/v1/admin/customers/{uid}", headers=staff_hdr)).status_code == 403


def test_additive_migration_on_legacy_sqlite_schema():
    """Creates a minimal pre-Stage-3 SQLite DB and verifies additive migration preserves rows."""
    import subprocess
    import sys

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
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    con.execute("""
        CREATE TABLE carts (
            id VARCHAR(64) PRIMARY KEY,
            customer_identifier VARCHAR(255),
            status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    con.execute(
        "INSERT INTO users (username, display_name, pin_hash, pin_salt, role, is_active) VALUES ('guest_legacy99', 'Guest Shopper', 'h', 's', 'customer', 1)"
    )
    con.execute(
        "INSERT INTO carts (id, customer_identifier, status) VALUES ('cart_legacy99', 'guest_legacy99', 'ACTIVE')"
    )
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
    user_cols = {row[1] for row in con.execute("PRAGMA table_info(users)").fetchall()}
    cart_cols = {row[1] for row in con.execute("PRAGMA table_info(carts)").fetchall()}
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    guest_row = con.execute("SELECT username, is_guest FROM users WHERE username='guest_legacy99'").fetchone()
    cart_row = con.execute("SELECT id, customer_identifier FROM carts WHERE id='cart_legacy99'").fetchone()
    con.close()

    assert {"email", "phone", "is_guest", "availability_status", "last_seen_at"} <= user_cols
    assert {"user_id", "shopping_session_id"} <= cart_cols
    assert "shopping_sessions" in tables
    assert guest_row == ("guest_legacy99", 1)
    assert cart_row == ("cart_legacy99", "guest_legacy99")
