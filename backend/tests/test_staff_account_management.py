import pytest
import httpx
from app.main import app
from app.db.init_db import init_db


@pytest.mark.asyncio
async def test_admin_login_success_and_failure():
    """Verify Admin Login with correct credentials, wrong credentials, and portal checks."""
    await init_db()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Correct admin login
        resp = await client.post("/api/v1/auth/login", json={"username": "admin", "password": "pin_is_1234", "portal": "admin"})
        # admin default pin is 1234
        if resp.status_code != 200:
            resp = await client.post("/api/v1/auth/login", json={"username": "admin", "password": "1234", "portal": "admin"})
        assert resp.status_code == 200
        data = resp.json()
        assert "token" in data
        assert data["role"] == "store_admin"

        # 2. Incorrect username
        resp_wrong_user = await client.post("/api/v1/auth/login", json={"username": "nonexistent_admin", "password": "1234", "portal": "admin"})
        assert resp_wrong_user.status_code == 401
        assert "Invalid" in resp_wrong_user.json()["detail"]

        # 3. Incorrect password
        resp_wrong_pw = await client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrongpassword999", "portal": "admin"})
        assert resp_wrong_pw.status_code == 401
        assert "Invalid" in resp_wrong_pw.json()["detail"]

        # 4. Staff credentials attempting Admin login
        resp_staff_to_admin = await client.post("/api/v1/auth/login", json={"username": "staff01", "password": "1234", "portal": "admin"})
        assert resp_staff_to_admin.status_code == 403
        assert "Access denied" in resp_staff_to_admin.json()["detail"]


@pytest.mark.asyncio
async def test_staff_login_success_and_failure():
    """Verify Staff Login with correct credentials, wrong credentials, and portal checks."""
    await init_db()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Correct staff login
        resp = await client.post("/api/v1/auth/login", json={"username": "staff01", "password": "1234", "portal": "staff"})
        assert resp.status_code == 200
        data = resp.json()
        assert "token" in data
        assert data["role"] in ("admin", "staff")
        assert data["counter_number"] == "01"

        # 2. Incorrect password
        resp_wrong_pw = await client.post("/api/v1/auth/login", json={"username": "staff01", "password": "badpassword123", "portal": "staff"})
        assert resp_wrong_pw.status_code == 401
        assert "Invalid" in resp_wrong_pw.json()["detail"]

        # 3. Customer credentials attempting Staff login
        resp_cust_to_staff = await client.post("/api/v1/auth/login", json={"username": "customer01", "password": "1234", "portal": "staff"})
        assert resp_cust_to_staff.status_code == 403


@pytest.mark.asyncio
async def test_staff_account_management_lifecycle(admin_auth_headers):
    """Store Admin: Provision staff account, update username, reset password, toggle active, and verify session revocation."""
    import uuid
    uid = uuid.uuid4().hex[:6]
    test_username = f"cashier_{uid}"
    new_username = f"cashier_renamed_{uid}"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Provision new staff member
        create_resp = await client.post(
            "/api/v1/admin/staff",
            json={
                "username": test_username,
                "display_name": f"Test Cashier {uid}",
                "password": "init_password_123",
                "counter_number": "02",
                "is_active": True
            },
            headers=admin_auth_headers
        )
        assert create_resp.status_code == 201
        staff_data = create_resp.json()
        staff_id = staff_data["id"]
        assert staff_data["username"] == test_username
        assert staff_data["counter_number"] == "02"

        # Duplicate username should be rejected
        dup_resp = await client.post(
            "/api/v1/admin/staff",
            json={
                "username": test_username,
                "display_name": "Duplicate Cashier",
                "password": "password123",
                "counter_number": "03"
            },
            headers=admin_auth_headers
        )
        assert dup_resp.status_code == 400

        # Invalid counter should be rejected
        invalid_counter_resp = await client.post(
            "/api/v1/admin/staff",
            json={
                "username": f"bad_counter_{uid}",
                "display_name": "Bad Counter",
                "password": "password123",
                "counter_number": "99"
            },
            headers=admin_auth_headers
        )
        assert invalid_counter_resp.status_code == 400

        # 2. Staff logs in with initial password
        staff_login = await client.post(
            "/api/v1/auth/login",
            json={"username": test_username, "password": "init_password_123", "portal": "staff"}
        )
        assert staff_login.status_code == 200
        staff_token_1 = staff_login.json()["token"]

        # 3. Admin updates username
        update_user_resp = await client.put(
            f"/api/v1/admin/staff/{staff_id}",
            json={"username": new_username},
            headers=admin_auth_headers
        )
        assert update_user_resp.status_code == 200
        assert update_user_resp.json()["username"] == new_username

        # Old session token should be invalidated because username changed
        old_sess_check = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token_1}"})
        assert old_sess_check.status_code == 401

        # Login with old username should fail
        old_login = await client.post(
            "/api/v1/auth/login",
            json={"username": test_username, "password": "init_password_123", "portal": "staff"}
        )
        assert old_login.status_code == 401

        # Login with new username succeeds
        new_login = await client.post(
            "/api/v1/auth/login",
            json={"username": new_username, "password": "init_password_123", "portal": "staff"}
        )
        assert new_login.status_code == 200
        staff_token_2 = new_login.json()["token"]

        # 4. Admin resets password
        reset_resp = await client.post(
            f"/api/v1/admin/staff/{staff_id}/reset-password",
            json={"new_password": "super_secret_pw_999"},
            headers=admin_auth_headers
        )
        assert reset_resp.status_code == 200

        # Old session token must be invalidated
        revoked_sess_check = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token_2}"})
        assert revoked_sess_check.status_code == 401

        # Old password must no longer work
        old_pw_login = await client.post(
            "/api/v1/auth/login",
            json={"username": new_username, "password": "init_password_123", "portal": "staff"}
        )
        assert old_pw_login.status_code == 401

        # New password works
        new_pw_login = await client.post(
            "/api/v1/auth/login",
            json={"username": new_username, "password": "super_secret_pw_999", "portal": "staff"}
        )
        assert new_pw_login.status_code == 200
        staff_token_3 = new_pw_login.json()["token"]

        # 5. Admin deactivates staff account
        deactivate_resp = await client.patch(
            f"/api/v1/admin/staff/{staff_id}",
            json={"is_active": False},
            headers=admin_auth_headers
        )
        assert deactivate_resp.status_code == 200
        assert deactivate_resp.json()["is_active"] is False

        # Active session must be revoked immediately
        deact_sess_check = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token_3}"})
        assert deact_sess_check.status_code in (401, 403)

        # Deactivated staff cannot log in
        deact_login = await client.post(
            "/api/v1/auth/login",
            json={"username": new_username, "password": "super_secret_pw_999", "portal": "staff"}
        )
        assert deact_login.status_code == 403

        # 6. Admin reactivates staff account
        reactivate_resp = await client.put(
            f"/api/v1/admin/staff/{staff_id}",
            json={"is_active": True},
            headers=admin_auth_headers
        )
        assert reactivate_resp.status_code == 200
        assert reactivate_resp.json()["is_active"] is True

        # Staff can log in again
        react_login = await client.post(
            "/api/v1/auth/login",
            json={"username": new_username, "password": "super_secret_pw_999", "portal": "staff"}
        )
        assert react_login.status_code == 200


@pytest.mark.asyncio
async def test_staff_cannot_access_admin_apis():
    """Verify Staff token cannot access Store Admin endpoints."""
    await init_db()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        staff_login = await client.post("/api/v1/auth/login", json={"username": "staff01", "password": "1234", "portal": "staff"})
        assert staff_login.status_code == 200
        token = staff_login.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Staff calling admin analytics
        analytics_resp = await client.get("/api/v1/admin/analytics", headers=headers)
        assert analytics_resp.status_code == 403

        # Staff calling staff management
        staff_mgmt_resp = await client.get("/api/v1/admin/staff", headers=headers)
        assert staff_mgmt_resp.status_code == 403
