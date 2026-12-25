import pytest
import httpx
from app.main import app
from app.db.init_db import init_db
from app.db.session import async_session_maker
from app.models.user import User
from app.core.auth import create_pin_hash
from sqlalchemy import select, delete


@pytest.mark.asyncio
@pytest.mark.usefixtures("allow_counter_override")
async def test_staff_order_receipt_and_counter_isolation():
    """
    Validates GET /api/v1/staff/orders/{order_number}:
    - Assigned counter staff can view the full itemized receipt.
    - Staff assigned to a different counter is blocked from accessing the receipt.
    """
    await init_db(reset_stock=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Customer logs in and creates order assigned to Counter 01
        cust_login = await client.post("/api/v1/auth/login", json={"username": "customer01", "pin": "1234", "portal": "customer"})
        assert cust_login.status_code == 200
        cust_headers = {"Authorization": f"Bearer {cust_login.json()['token']}"}

        order_res = await client.post("/api/v1/orders", json={
            "customer_identifier": "customer01",
            "payment_method": "UPI",
            "payment_status": "PAID",
            "preferred_counter": "01",
            "items": [{
                "product_barcode": "8901719128608",
                "product_name": "Parle-G Royale",
                "unit_price": 25.0,
                "quantity": 2
            }]
        }, headers=cust_headers)
        assert order_res.status_code == 201
        order_num = order_res.json()["order_number"]

        # Staff 01 login (assigned to Counter 01)
        s1_login = await client.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234", "portal": "staff"})
        assert s1_login.status_code == 200
        s1_headers = {"Authorization": f"Bearer {s1_login.json()['token']}"}

        # Staff 01 can fetch order receipt
        receipt_res = await client.get(f"/api/v1/staff/orders/{order_num}", headers=s1_headers)
        assert receipt_res.status_code == 200
        receipt = receipt_res.json()
        assert receipt["order_number"] == order_num
        assert receipt["assigned_counter_number"] == "01"
        assert len(receipt["items"]) == 1
        assert receipt["items"][0]["product_barcode"] == "8901719128608"
        assert receipt["items"][0]["expected_quantity"] == 2

        # Staff 02 login (assigned to Counter 02)
        s2_login = await client.post("/api/v1/auth/login", json={"username": "staff02", "pin": "1234", "portal": "staff"})
        assert s2_login.status_code == 200
        s2_headers = {"Authorization": f"Bearer {s2_login.json()['token']}"}

        # Staff 02 cannot fetch receipt for Counter 01 order (counter isolation)
        s2_res = await client.get(f"/api/v1/staff/orders/{order_num}", headers=s2_headers)
        assert s2_res.status_code in (400, 403)


@pytest.mark.asyncio
async def test_staff_and_admin_change_pin_endpoints():
    """
    Validates POST /api/v1/staff/change-pin and POST /api/v1/admin/change-pin:
    - Uses dedicated test users to avoid mutating shared demo credentials.
    - Rejects invalid current PIN with 400.
    - Successfully updates PIN when current PIN is verified.
    - Verifies that new PIN works for authentication and old PIN is rejected.
    """
    await init_db(reset_stock=True)

    # Provision isolated test users
    pin_hash, pin_salt = create_pin_hash("1111")
    async with async_session_maker() as session:
        # Clean up any previous test instances
        await session.execute(delete(User).where(User.username.in_(["test_pin_staff", "test_pin_admin"])))
        session.add(User(
            username="test_pin_staff",
            display_name="Test Pin Staff",
            pin_hash=pin_hash,
            pin_salt=pin_salt,
            role="staff",
            counter_number="01",
            is_active=True
        ))
        session.add(User(
            username="test_pin_admin",
            display_name="Test Pin Admin",
            pin_hash=pin_hash,
            pin_salt=pin_salt,
            role="store_admin",
            counter_number=None,
            is_active=True
        ))
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Staff PIN Change
        s_login = await client.post("/api/v1/auth/login", json={"username": "test_pin_staff", "pin": "1111", "portal": "staff"})
        assert s_login.status_code == 200
        s_headers = {"Authorization": f"Bearer {s_login.json()['token']}"}

        # Wrong old PIN
        wrong_res = await client.post("/api/v1/staff/change-pin", json={"current_pin": "9999", "new_pin": "5678"}, headers=s_headers)
        assert wrong_res.status_code == 400

        # Correct old PIN
        ok_res = await client.post("/api/v1/staff/change-pin", json={"current_pin": "1111", "new_pin": "5678"}, headers=s_headers)
        assert ok_res.status_code == 200

        # Verify old PIN no longer works
        old_login = await client.post("/api/v1/auth/login", json={"username": "test_pin_staff", "pin": "1111", "portal": "staff"})
        assert old_login.status_code == 401

        # Verify new PIN works
        new_login = await client.post("/api/v1/auth/login", json={"username": "test_pin_staff", "pin": "5678", "portal": "staff"})
        assert new_login.status_code == 200

        # 2. Admin PIN Change
        a_login = await client.post("/api/v1/auth/login", json={"username": "test_pin_admin", "pin": "1111", "portal": "admin"})
        assert a_login.status_code == 200
        a_headers = {"Authorization": f"Bearer {a_login.json()['token']}"}

        # Wrong old PIN
        a_wrong = await client.post("/api/v1/admin/change-pin", json={"current_pin": "0000", "new_pin": "4321"}, headers=a_headers)
        assert a_wrong.status_code == 400

        # Correct old PIN
        a_ok = await client.post("/api/v1/admin/change-pin", json={"current_pin": "1111", "new_pin": "4321"}, headers=a_headers)
        assert a_ok.status_code == 200

        # Verify new PIN works for admin
        a_new_login = await client.post("/api/v1/auth/login", json={"username": "test_pin_admin", "pin": "4321", "portal": "admin"})
        assert a_new_login.status_code == 200

    # Cleanup test users
    async with async_session_maker() as session:
        await session.execute(delete(User).where(User.username.in_(["test_pin_staff", "test_pin_admin"])))
        await session.commit()


@pytest.mark.asyncio
async def test_admin_refund_alias_and_inventory_restoration():
    """
    Validates POST /api/v1/admin/orders/{order_number}/refund:
    - Atomically refunds the order.
    - Restores inventory quantity in real time.
    """
    await init_db(reset_stock=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Check initial product stock
        prod_res = await client.get("/api/v1/products/barcode/8901719128608")
        assert prod_res.status_code == 200
        initial_stock = prod_res.json()["stock_qty"]

        # Customer creates order for 3 items
        cust_login = await client.post("/api/v1/auth/login", json={"username": "customer01", "pin": "1234", "portal": "customer"})
        assert cust_login.status_code == 200
        cust_headers = {"Authorization": f"Bearer {cust_login.json()['token']}"}

        order_res = await client.post("/api/v1/orders", json={
            "customer_identifier": "customer01",
            "payment_method": "CASH",
            "payment_status": "PAID",
            "preferred_counter": "01",
            "items": [{
                "product_barcode": "8901719128608",
                "product_name": "Parle-G Royale",
                "unit_price": 25.0,
                "quantity": 3
            }]
        }, headers=cust_headers)
        assert order_res.status_code == 201
        order_num = order_res.json()["order_number"]

        # Stock should be decremented by 3
        prod_res_after = await client.get("/api/v1/products/barcode/8901719128608")
        assert prod_res_after.json()["stock_qty"] == initial_stock - 3

        # Admin logs in
        admin_login = await client.post("/api/v1/auth/login", json={"username": "admin", "pin": "1234", "portal": "admin"})
        assert admin_login.status_code == 200
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}

        # Admin executes refund using /api/v1/admin/orders/{order_number}/refund
        refund_res = await client.post(f"/api/v1/admin/orders/{order_num}/refund", headers=admin_headers)
        assert refund_res.status_code == 200
        refund_data = refund_res.json()
        assert refund_data["payment_status"] == "REFUNDED"

        # Stock should be restored to initial_stock
        prod_res_restored = await client.get("/api/v1/products/barcode/8901719128608")
        assert prod_res_restored.json()["stock_qty"] == initial_stock


@pytest.mark.asyncio
@pytest.mark.usefixtures("allow_counter_override")
async def test_created_staff_role_permissions():
    """
    Validates newly provisioned staff accounts (created with role='staff'):
    - Admin creates staff account with role='staff' assigned to Counter 04.
    - Staff logs in successfully.
    - Staff can access assigned counter active orders.
    - Staff can access /orders/{order_number} and /orders/{order_number}/qr-code without 403 IDOR errors.
    """
    await init_db(reset_stock=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Admin creates new staff user
        admin_login = await client.post("/api/v1/auth/login", json={"username": "admin", "pin": "1234", "portal": "admin"})
        assert admin_login.status_code == 200
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}

        # Clean up any leftover test user cashier99
        async with async_session_maker() as session:
            await session.execute(delete(User).where(User.username == "cashier99"))
            await session.commit()

        new_staff_res = await client.post("/api/v1/admin/staff", json={
            "username": "cashier99",
            "display_name": "Cashier Ninety-Nine",
            "pin": "9999",
            "counter_number": "04"
        }, headers=admin_headers)
        assert new_staff_res.status_code == 201
        staff_data = new_staff_res.json()
        assert staff_data["role"] == "staff"
        assert staff_data["counter_number"] == "04"

        # Customer creates order assigned to Counter 04
        cust_login = await client.post("/api/v1/auth/login", json={"username": "customer01", "pin": "1234", "portal": "customer"})
        assert cust_login.status_code == 200
        cust_headers = {"Authorization": f"Bearer {cust_login.json()['token']}"}

        order_res = await client.post("/api/v1/orders", json={
            "customer_identifier": "customer01",
            "payment_method": "UPI",
            "payment_status": "PAID",
            "preferred_counter": "04",
            "items": [{
                "product_barcode": "8901719128608",
                "product_name": "Parle-G Royale",
                "unit_price": 25.0,
                "quantity": 1
            }]
        }, headers=cust_headers)
        assert order_res.status_code == 201
        order_num = order_res.json()["order_number"]

        # Newly created staff logs in via staff portal
        cashier_login = await client.post("/api/v1/auth/login", json={"username": "cashier99", "pin": "9999", "portal": "staff"})
        assert cashier_login.status_code == 200
        cashier_headers = {"Authorization": f"Bearer {cashier_login.json()['token']}"}

        # Staff can fetch order detail via /api/v1/orders/{order_number}
        ord_detail_res = await client.get(f"/api/v1/orders/{order_num}", headers=cashier_headers)
        assert ord_detail_res.status_code == 200
        assert ord_detail_res.json()["order_number"] == order_num

        # Staff can fetch QR code via /api/v1/orders/{order_number}/qr-image
        qr_res = await client.get(f"/api/v1/orders/{order_num}/qr-image", headers=cashier_headers)
        assert qr_res.status_code == 200
        assert qr_res.headers["content-type"] == "image/png"

        # Clean up
        async with async_session_maker() as session:
            await session.execute(delete(User).where(User.username == "cashier99"))
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.usefixtures("allow_counter_override")
async def test_full_cart_verification_flow():
    """
    Validates end-to-end verification workflow:
    - Customer places order.
    - Staff looks up order.
    - Staff scans basket items.
    - Staff completes verification.
    - Order is CLEARED.
    """
    await init_db(reset_stock=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Customer order
        cust_login = await client.post("/api/v1/auth/login", json={"username": "customer01", "pin": "1234", "portal": "customer"})
        assert cust_login.status_code == 200
        cust_headers = {"Authorization": f"Bearer {cust_login.json()['token']}"}

        order_res = await client.post("/api/v1/orders", json={
            "customer_identifier": "customer01",
            "payment_method": "UPI",
            "payment_status": "PAID",
            "preferred_counter": "01",
            "items": [{
                "product_barcode": "8901719128608",
                "product_name": "Parle-G Royale",
                "unit_price": 25.0,
                "quantity": 1
            }]
        }, headers=cust_headers)
        assert order_res.status_code == 201
        order_num = order_res.json()["order_number"]

        # Staff 01 logs in
        s1_login = await client.post("/api/v1/auth/login", json={"username": "staff01", "pin": "1234", "portal": "staff"})
        assert s1_login.status_code == 200
        s1_headers = {"Authorization": f"Bearer {s1_login.json()['token']}"}

        # Staff looks up order
        lookup_res = await client.post("/api/v1/staff/verify/lookup", json={
            "token_or_order_number": order_num,
            "counter_number": "01"
        }, headers=s1_headers)
        assert lookup_res.status_code == 200

        # Staff scans physical barcode
        scan_res = await client.post("/api/v1/staff/verify/scan", json={
            "order_number": order_num,
            "scanned_barcode": "8901719128608",
            "counter_number": "01"
        }, headers=s1_headers)
        assert scan_res.status_code == 200
        scan_data = scan_res.json()
        assert scan_data["is_all_matched"] is True

        # Staff completes verification
        comp_res = await client.post("/api/v1/staff/verify/complete", json={
            "order_number": order_num,
            "counter_number": "01",
            "duration_seconds": 15
        }, headers=s1_headers)
        assert comp_res.status_code == 200
        comp_data = comp_res.json()
        assert comp_data["is_verified_by_cashier"] is True
        assert comp_data["verification_status"] == "CLEARED"

        # Customer checks order status
        cust_check = await client.get(f"/api/v1/orders/{order_num}", headers=cust_headers)
        assert cust_check.status_code == 200
        assert cust_check.json()["is_verified_by_cashier"] is True
        assert cust_check.json()["verification_status"] == "CLEARED"
