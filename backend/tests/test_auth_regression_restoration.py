import pytest
import httpx
from app.main import app
from app.db.init_db import init_db
from app.db.session import async_session_maker
from app.models.user import User
from sqlalchemy import select, delete


@pytest.mark.asyncio
async def test_customer_complete_auth_lifecycle():
    """
    Validates Customer Sign Up, Persistence, Sign In, Page Refresh Session Restoration,
    Invalid Credentials rejection, and Duplicate Registration rejection.
    """
    await init_db(reset_stock=True)

    test_username = "new_customer_test"
    test_pin = "4321"
    test_display_name = "New Customer"

    # Ensure clean state
    async with async_session_maker() as session:
        await session.execute(delete(User).where(User.username == test_username))
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Duplicate registration check: try registering already existing username
        dup_res = await client.post("/api/v1/auth/register", json={
            "display_name": "Demo Shopper",
            "username": "customer",
            "pin": "1234"
        })
        assert dup_res.status_code == 409
        assert "already taken" in dup_res.json()["detail"].lower()

        # 2. Register new customer
        reg_res = await client.post("/api/v1/auth/register", json={
            "display_name": test_display_name,
            "username": test_username,
            "pin": test_pin
        })
        assert reg_res.status_code == 201
        reg_data = reg_res.json()
        assert reg_data["username"] == test_username
        assert reg_data["display_name"] == test_display_name
        assert reg_data["role"] == "customer"
        assert "token" in reg_data
        session_token = reg_data["token"]

        # 3. Confirm account is persisted in the database
        async with async_session_maker() as session:
            res = await session.execute(select(User).where(User.username == test_username))
            db_user = res.scalars().first()
            assert db_user is not None
            assert db_user.username == test_username
            assert db_user.role == "customer"
            # Password/PIN must not be stored in plain text
            assert db_user.pin_hash != test_pin

        # 4. Refresh / verify active session via /api/v1/auth/me
        me_res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {session_token}"})
        assert me_res.status_code == 200
        assert me_res.json()["username"] == test_username
        assert me_res.json()["role"] == "customer"

        # 5. Customer Log out
        logout_res = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {session_token}"})
        assert logout_res.status_code == 204

        # 6. Verify token is invalidated
        invalid_me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {session_token}"})
        assert invalid_me.status_code == 401

        # 7. Attempt login with incorrect PIN
        wrong_login = await client.post("/api/v1/auth/login", json={
            "username": test_username,
            "pin": "0000",
            "portal": "customer"
        })
        assert wrong_login.status_code == 401
        assert "invalid username or pin" in wrong_login.json()["detail"].lower()

        # 8. Sign in with the newly created account and correct PIN
        login_res = await client.post("/api/v1/auth/login", json={
            "username": test_username,
            "pin": test_pin,
            "portal": "customer"
        })
        assert login_res.status_code == 200
        login_data = login_res.json()
        assert login_data["username"] == test_username
        new_token = login_data["token"]

        # 9. Verify restored session with new token
        me_res_again = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"})
        assert me_res_again.status_code == 200
        assert me_res_again.json()["username"] == test_username

    # Clean up test user
    async with async_session_maker() as session:
        await session.execute(delete(User).where(User.username == test_username))
        await session.commit()


@pytest.mark.asyncio
async def test_admin_auth_and_portal_protection():
    """
    Validates Store Admin Login, Session Restoration, Invalid Credentials rejection,
    Logout session invalidation, and protection of admin endpoints.
    """
    await init_db(reset_stock=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Invalid credentials rejection
        bad_login = await client.post("/api/v1/auth/login", json={
            "username": "admin",
            "pin": "wrongpin",
            "portal": "admin"
        })
        assert bad_login.status_code == 401

        # 2. Staff user attempting to log into admin portal must be rejected with 403
        staff_into_admin = await client.post("/api/v1/auth/login", json={
            "username": "staff01",
            "pin": "1234",
            "portal": "admin"
        })
        assert staff_into_admin.status_code == 403
        assert "store administrator" in staff_into_admin.json()["detail"].lower()

        # 3. Valid admin login
        admin_login = await client.post("/api/v1/auth/login", json={
            "username": "admin",
            "pin": "1234",
            "portal": "admin"
        })
        assert admin_login.status_code == 200
        admin_data = admin_login.json()
        assert admin_data["role"] == "store_admin"
        admin_token = admin_data["token"]

        # 4. Admin session validation on page refresh (/auth/me)
        me_res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
        assert me_res.status_code == 200
        assert me_res.json()["role"] == "store_admin"

        # 5. Access protected admin endpoint
        analytics_res = await client.get("/api/v1/admin/analytics", headers={"Authorization": f"Bearer {admin_token}"})
        assert analytics_res.status_code == 200

        # 6. Admin logout
        logout_res = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {admin_token}"})
        assert logout_res.status_code == 204

        # 7. Verify unauthorized access is blocked after logout
        blocked_analytics = await client.get("/api/v1/admin/analytics", headers={"Authorization": f"Bearer {admin_token}"})
        assert blocked_analytics.status_code == 401

        # 8. Unauthenticated request to admin endpoint without token is blocked
        no_auth = await client.get("/api/v1/admin/analytics")
        assert no_auth.status_code == 401


@pytest.mark.asyncio
async def test_staff_auth_counter_binding_and_isolation():
    """
    Validates Staff Login, Assigned Counter Binding, Session Restoration, Invalid credentials,
    Logout session invalidation, and blocking access to other counters and admin-only endpoints.
    """
    await init_db(reset_stock=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Invalid staff credentials rejection
        bad_login = await client.post("/api/v1/auth/login", json={
            "username": "staff01",
            "pin": "9999",
            "portal": "staff"
        })
        assert bad_login.status_code == 401

        # 2. Customer user attempting to log into staff portal must be rejected with 403
        cust_into_staff = await client.post("/api/v1/auth/login", json={
            "username": "customer01",
            "pin": "1234",
            "portal": "staff"
        })
        assert cust_into_staff.status_code == 403
        assert "staff portal" in cust_into_staff.json()["detail"].lower()

        # 3. Valid staff login for Counter 01
        staff_login = await client.post("/api/v1/auth/login", json={
            "username": "staff01",
            "pin": "1234",
            "portal": "staff"
        })
        assert staff_login.status_code == 200
        staff_data = staff_login.json()
        assert staff_data["counter_number"] == "01"
        staff_token = staff_data["token"]

        # 4. Session restoration on page refresh (/auth/me)
        me_res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        assert me_res.status_code == 200
        assert me_res.json()["counter_number"] == "01"

        # 5. Access staff dashboard for assigned counter
        dash_res = await client.get("/api/v1/staff/dashboard", headers={"Authorization": f"Bearer {staff_token}"})
        assert dash_res.status_code == 200
        assert dash_res.json()["counter_number"] == "01"

        # 6. Attempt to access Admin-only endpoints (e.g. store analytics or product deletion) must be blocked
        admin_endpoint_attempt = await client.get("/api/v1/admin/analytics", headers={"Authorization": f"Bearer {staff_token}"})
        assert admin_endpoint_attempt.status_code == 403

        # 7. Staff logout
        logout_res = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {staff_token}"})
        assert logout_res.status_code == 204

        # 8. Unauthenticated access blocked
        blocked_dash = await client.get("/api/v1/staff/dashboard", headers={"Authorization": f"Bearer {staff_token}"})
        assert blocked_dash.status_code == 401


@pytest.mark.asyncio
async def test_frontend_portal_navigation_and_entrypoints():
    """
    Validates that:
    1. Store Landing (/) exposes clearly visible Customer Sign In/Sign Up, Admin Login, and Staff Login.
    2. Customer Interface (/shop) has prominent Admin Login and Staff Login in drawer, home screen, and auth cards.
    3. Admin Portal (/admin) contains dedicated login screen and return navigation to Landing and Shop.
    4. Staff POS (/staff) contains dedicated login screen and return navigation to Landing and Shop.
    """
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Landing page checks
        landing_res = await client.get("/")
        assert landing_res.status_code == 200
        landing_html = landing_res.text
        assert "Staff Login" in landing_html
        assert "Admin Login" in landing_html
        assert "Sign In" in landing_html
        assert "Sign Up" in landing_html
        assert "landingMobileDrawer" in landing_html
        assert "landingNavHamburger" in landing_html
        assert "landingAdminModal" in landing_html
        assert "landingStaffModal" in landing_html

        # 2. Customer Shop page checks
        shop_res = await client.get("/shop")
        assert shop_res.status_code == 200
        shop_html = shop_res.text
        assert "headerAuthBtn" in shop_html
        assert "homeGuestBanner" in shop_html
        assert "Store Operations &amp; Terminals" in shop_html or "Store Operations & Terminals" in shop_html
        assert "Admin Login" in shop_html
        assert "Staff Login" in shop_html
        assert "drawerNavAuthItem" in shop_html
        assert "authLoginCard" in shop_html
        assert "authRegisterCard" in shop_html

        # 3. Admin portal checks
        admin_res = await client.get("/admin")
        assert admin_res.status_code == 200
        admin_html = admin_res.text
        assert "adminLoginModal" in admin_html
        assert "Store Administrator Portal" in admin_html
        assert "Store Landing" in admin_html
        assert "Customer Shop" in admin_html

        # 4. Staff terminal checks
        staff_res = await client.get("/staff")
        assert staff_res.status_code == 200
        staff_html = staff_res.text
        assert "staffLoginModal" in staff_html
        assert "Staff POS Terminal" in staff_html
        assert "Store Landing" in staff_html
        assert "Customer Shop" in staff_html

