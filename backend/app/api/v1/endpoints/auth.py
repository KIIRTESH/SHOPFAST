import secrets
from datetime import datetime
import sqlite3
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Header, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, select, delete

from app.core.config import settings
from app.core.rate_limit import (
    check_rate_limits,
    consume_rate_limits,
    extract_client_ip,
    reset_rate_limit_buckets,
)
from app.db.session import get_db
from app.models.user import User
from app.models.session import UserSession
from app.schemas.auth import RegisterRequest, LoginRequest, AuthResponse, UserProfile, ChangePinRequest
from app.services.orchestration_service import utc_now_naive
from app.services.shopping_session_service import (
    is_guest_account,
    link_guest_to_registered_account,
    session_lock,
)
from app.core.auth import (
    create_pin_hash,
    extract_bearer_token,
    verify_pin,
    generate_session_token,
    revoke_other_sessions,
    session_expires_at,
    get_current_user,
)


router = APIRouter(prefix="/auth", tags=["Authentication"])

# Constant-time dummy hash for non-existent usernames on /login so timing matches valid accounts.
_DUMMY_PIN_HASH, _DUMMY_PIN_SALT = create_pin_hash("000000")


def clear_login_rate_limits() -> None:
    """Synchronous test helper clearing persisted rate-limit buckets on local test DBs."""
    if "sqlite" in settings.DATABASE_URL.lower():
        raw = settings.DATABASE_URL.split("///", 1)[-1]
        db_path = "/" + raw.lstrip("/") if settings.DATABASE_URL.startswith("sqlite+aiosqlite:////") else raw
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            con.execute("DELETE FROM auth_rate_limits")
            con.commit()
            con.close()
        except Exception:
            pass


def _login_failure_buckets(client_ip: str, username: str):
    uname = (username or "").strip().lower()
    return [
        ("login_ip_user", f"{client_ip}:{uname}", settings.AUTH_LOGIN_IP_USER_LIMIT, settings.AUTH_LOGIN_IP_USER_WINDOW_SEC),
        ("login_account", uname, settings.AUTH_LOGIN_ACCOUNT_LIMIT, settings.AUTH_LOGIN_ACCOUNT_WINDOW_SEC),
        ("login_ip", client_ip, settings.AUTH_LOGIN_IP_LIMIT, settings.AUTH_LOGIN_IP_WINDOW_SEC),
    ]


def _build_auth_response(
    user: User,
    token: str,
    expires_at: datetime,
    guest_link_summary: Optional[dict] = None,
) -> AuthResponse:
    return AuthResponse(
        token=token,
        access_token=token,
        token_type="bearer",
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        phone=user.phone,
        is_guest=is_guest_account(user),
        role=user.role,
        counter_number=user.counter_number,
        expires_at=expires_at.isoformat(),
        guest_link_summary=guest_link_summary,
    )


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register_customer(
    request: Request,
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Customer self-registration. Creates a new customer account and returns a session token.
    Admin accounts are pre-seeded; they cannot be registered via this endpoint.
    """
    client_ip = extract_client_ip(request)
    reg_buckets = [
        ("register_ip", client_ip, settings.AUTH_REGISTER_IP_LIMIT, settings.AUTH_REGISTER_WINDOW_SEC),
        ("register_target", f"{client_ip}:u:{payload.username.strip().lower()}", settings.AUTH_REGISTER_TARGET_LIMIT, settings.AUTH_REGISTER_WINDOW_SEC),
    ]
    if payload.email:
        reg_buckets.append(
            ("register_target", f"{client_ip}:e:{payload.email.strip().lower()}", settings.AUTH_REGISTER_TARGET_LIMIT, settings.AUTH_REGISTER_WINDOW_SEC)
        )
    await consume_rate_limits(
        db.get_bind(),
        reg_buckets,
        enforce=True,
        detail="Too many registration attempts. Please wait a few minutes and try again.",
    )

    dup_detail = "Unable to complete registration: username or email is already taken."

    # Check username & email uniqueness with unified response to avoid account/email enumeration
    res = await db.execute(select(User).where(User.username == payload.username))
    if res.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=dup_detail,
        )
    if payload.email:
        em_res = await db.execute(select(User).where(func.lower(User.email) == payload.email.lower(), User.is_active == True, User.is_guest == False))
        if em_res.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=dup_detail,
            )

    pin_hash, pin_salt = create_pin_hash(payload.pin)
    user = User(
        username=payload.username,
        display_name=payload.display_name,
        email=payload.email,
        phone=payload.phone,
        is_guest=False,
        pin_hash=pin_hash,
        pin_salt=pin_salt,
        role="customer",
        is_active=True,
        last_seen_at=utc_now_naive(),
    )
    db.add(user)
    await db.flush()  # get user.id before creating session

    link_summary = None
    if payload.guest_token:
        link_bucket = [("link_guest", f"{client_ip}:reg:{payload.username.strip().lower()}", settings.AUTH_LINK_GUEST_FAIL_LIMIT, settings.AUTH_LINK_GUEST_WINDOW_SEC)]
        await check_rate_limits(db, link_bucket, "Too many guest-link attempts. Please try again later.")
        try:
            async with session_lock(db):
                link_summary = await link_guest_to_registered_account(db, user, payload.guest_token)
        except HTTPException:
            await db.rollback()
            await consume_rate_limits(db, link_bucket, enforce=False)
            raise

    token = generate_session_token()
    expires = session_expires_at()
    session = UserSession(
        token=token,
        user_id=user.id,
        created_at=utc_now_naive(),
        expires_at=expires,
    )
    db.add(session)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=dup_detail,
        )
    await db.refresh(user)

    return _build_auth_response(user, token, expires, guest_link_summary=link_summary)


@router.post("/login", response_model=AuthResponse)
async def login(
    request: Request,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Login for both customers and admin staff.
    Returns a session token valid for 7 days.
    """
    client_ip = extract_client_ip(request)
    fail_buckets = _login_failure_buckets(client_ip, payload.username)
    await check_rate_limits(
        db.get_bind(),
        fail_buckets,
        detail="Too many failed login attempts. Please wait a few minutes and try again.",
    )

    res = await db.execute(select(User).where(User.username == payload.username))
    user = res.scalars().first()

    # Run dummy PBKDF2 verify when user is absent so response timing stays uniform.
    pin_valid = verify_pin(payload.pin, user.pin_hash, user.pin_salt) if user else verify_pin(payload.pin, _DUMMY_PIN_HASH, _DUMMY_PIN_SALT) and False
    if not user or not pin_valid:
        await db.rollback()
        await consume_rate_limits(db, fail_buckets, enforce=False)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or PIN.",
        )

    await reset_rate_limit_buckets(db, [("login_ip_user", f"{client_ip}:{(payload.username or '').strip().lower()}")])

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive. Contact store management.",
        )

    if payload.portal is not None:
        if payload.portal == "customer" and user.role != "customer":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: Customer portal is for customer accounts only.",
            )
        elif payload.portal == "staff" and user.role not in ("admin", "staff"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: Staff portal is for staff accounts only.",
            )
        elif payload.portal == "admin" and user.role != "store_admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: Admin portal is for store administrator accounts only.",
            )

    link_summary = None
    if payload.guest_token and user.role == "customer":
        link_bucket = [("link_guest", f"{client_ip}:uid:{user.id}", settings.AUTH_LINK_GUEST_FAIL_LIMIT, settings.AUTH_LINK_GUEST_WINDOW_SEC)]
        await check_rate_limits(db, link_bucket, "Too many guest-link attempts. Please try again later.")
        try:
            async with session_lock(db):
                link_summary = await link_guest_to_registered_account(db, user, payload.guest_token)
        except HTTPException:
            await db.rollback()
            await consume_rate_limits(db, link_bucket, enforce=False)
            raise

    user.last_seen_at = utc_now_naive()
    token = generate_session_token()
    expires = session_expires_at()
    session = UserSession(
        token=token,
        user_id=user.id,
        created_at=utc_now_naive(),
        expires_at=expires,
    )
    db.add(session)
    await db.commit()

    return _build_auth_response(user, token, expires, guest_link_summary=link_summary)


@router.post("/guest", response_model=AuthResponse)
async def guest_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Creates an isolated guest account and session token per walk-in shopper so
    each guest gets separate carts, order history, and ownership boundaries.
    """
    client_ip = extract_client_ip(request)
    await consume_rate_limits(
        db.get_bind(),
        [("guest_ip", client_ip, settings.AUTH_GUEST_IP_LIMIT, settings.AUTH_GUEST_WINDOW_SEC)],
        enforce=True,
        detail="Too many guest sessions created from this network. Please wait a moment and try again.",
    )

    guest_username = f"guest_{secrets.token_hex(6)}"
    pin_hash, pin_salt = create_pin_hash(secrets.token_urlsafe(24))
    user = User(
        username=guest_username,
        display_name="Guest Shopper",
        is_guest=True,
        pin_hash=pin_hash,
        pin_salt=pin_salt,
        role="customer",
        is_active=True,
        last_seen_at=utc_now_naive(),
    )
    db.add(user)
    await db.flush()

    token = generate_session_token()
    expires = session_expires_at()
    session = UserSession(
        token=token,
        user_id=user.id,
        created_at=utc_now_naive(),
        expires_at=expires,
    )
    db.add(session)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this username or email already exists.",
        )
    await db.refresh(user)

    return _build_auth_response(user, token, expires)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    authorization: Optional[str] = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Invalidates the current session token."""
    if not authorization or not authorization.startswith("Bearer "):
        return  # Already logged out

    token = authorization.removeprefix("Bearer ").strip()
    await db.execute(delete(UserSession).where(UserSession.token == token))
    await db.commit()


@router.get("/me", response_model=UserProfile)
async def get_current_user_profile(
    current_user: User = Depends(get_current_user),
):
    """
    Returns the authenticated user's profile.
    Frontend calls this on load to restore session state.
    """
    return UserProfile(
        user_id=current_user.id,
        username=current_user.username,
        display_name=current_user.display_name,
        email=current_user.email,
        phone=current_user.phone,
        is_guest=is_guest_account(current_user),
        role=current_user.role,
        counter_number=current_user.counter_number,
        created_at=current_user.created_at,
        last_seen_at=current_user.last_seen_at,
    )


@router.post("/change-pin")
async def change_pin(
    payload: ChangePinRequest,
    authorization: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Secure PIN change for authenticated non-guest users."""
    if is_guest_account(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot change a PIN. Please create an account.",
        )
    pin_bucket = [("pin_verify", f"user:{current_user.id}", settings.AUTH_PIN_VERIFY_LIMIT, settings.AUTH_PIN_VERIFY_WINDOW_SEC)]
    await check_rate_limits(
        db.get_bind(),
        pin_bucket,
        detail="Too many incorrect PIN attempts. Please wait before trying again.",
    )
    if not verify_pin(payload.current_pin, current_user.pin_hash, current_user.pin_salt):
        await db.rollback()
        await consume_rate_limits(db, pin_bucket, enforce=False)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current PIN is incorrect."
        )
    await reset_rate_limit_buckets(db, [("pin_verify", f"user:{current_user.id}")])

    new_hash, new_salt = create_pin_hash(payload.new_pin)
    current_user.pin_hash = new_hash
    current_user.pin_salt = new_salt
    await revoke_other_sessions(db, current_user.id, keep_token=extract_bearer_token(authorization))
    await db.commit()
    return {"message": "PIN updated successfully."}

