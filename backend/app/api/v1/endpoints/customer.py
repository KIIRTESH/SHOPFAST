from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, select, desc

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.money import ZERO_MONEY, round_money
from app.core.rate_limit import (
    check_rate_limits,
    consume_rate_limits,
    extract_client_ip,
    reset_rate_limit_buckets,
)
from app.db.session import get_db
from app.models.order import Order
from app.models.payment import Payment, SETTLED_PAYMENT_STATUSES
from app.models.shopping_session import ShoppingSession
from app.models.user import User
from app.schemas.customer import (
    CustomerProfileRead,
    CustomerProfileUpdate,
    GuestLinkRequest,
    GuestLinkResponse,
    ShoppingSessionRead,
)
from app.schemas.order import OrderRead
from app.schemas.payment import PaymentRead
from app.schemas.ws import WebSocketMessage
from app.services.orchestration_service import utc_now_naive
from app.services.qr_service import qr_service
from app.services.shopping_session_service import (
    abandon_current_session,
    get_or_create_active_session,
    is_guest_account,
    link_guest_to_registered_account,
    serialize_shopping_session,
    session_lock,
)
from app.services.websocket_manager import ws_manager

router = APIRouter(prefix="/customer", tags=["Customer"])


async def _build_profile_read(db: AsyncSession, user: User) -> CustomerProfileRead:
    ord_cnt = (await db.execute(select(func.count(Order.id)).where(Order.user_id == user.id))).scalar() or 0
    sess_cnt = (await db.execute(select(func.count(ShoppingSession.id)).where(ShoppingSession.user_id == user.id))).scalar() or 0
    spend = (
        await db.execute(
            select(func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)).where(
                Order.user_id == user.id,
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
                Order.verification_status != "CANCELLED",
            )
        )
    ).scalar() or 0.0
    return CustomerProfileRead(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        phone=user.phone,
        role=user.role,
        is_guest=is_guest_account(user),
        is_active=user.is_active,
        created_at=user.created_at,
        last_seen_at=user.last_seen_at,
        total_orders=int(ord_cnt),
        total_sessions=int(sess_cnt),
        total_demo_spend=round_money(spend),
    )


@router.get("/profile", response_model=CustomerProfileRead)
async def get_customer_profile(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _build_profile_read(db, user)


@router.patch("/profile", response_model=CustomerProfileRead)
async def update_customer_profile(
    payload: CustomerProfileUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if is_guest_account(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot edit a profile. Please create or sign in to an account.",
        )
    if payload.email is not None:
        prof_bucket = [("profile_email", f"uid:{user.id}", settings.AUTH_LINK_GUEST_FAIL_LIMIT, settings.AUTH_LINK_GUEST_WINDOW_SEC)]
        await check_rate_limits(db, prof_bucket, "Too many email update conflicts. Please wait before trying again.")
        clash = (
            await db.execute(
                select(User).where(
                    func.lower(User.email) == payload.email.lower(),
                    User.id != user.id,
                    User.is_active == True,
                    User.is_guest == False,
                )
            )
        ).scalars().first()
        if clash:
            await db.rollback()
            await consume_rate_limits(db, prof_bucket, enforce=False)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This email address is already linked to another account.",
            )
        user.email = payload.email
    if "email" in payload.model_fields_set and payload.email is None:
        user.email = None
    if "phone" in payload.model_fields_set:
        user.phone = payload.phone
    if payload.display_name is not None:
        user.display_name = payload.display_name
    user.last_seen_at = utc_now_naive()
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This email address is already linked to another account.",
        )
    await db.refresh(user)
    return await _build_profile_read(db, user)


@router.get("/sessions/current", response_model=ShoppingSessionRead)
async def get_or_recover_current_session(
    preferred_cart_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Idempotently recovers the active/checkout shopping session & cart, or starts one."""
    if user.role != "customer":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Customer account required.")
    async with session_lock(db):
        sess, _ = await get_or_create_active_session(db, user, preferred_cart_id=preferred_cart_id)
        await db.commit()
        await db.refresh(sess)
    return ShoppingSessionRead(**(await serialize_shopping_session(db, sess)))


@router.post("/sessions/abandon", response_model=ShoppingSessionRead)
async def abandon_customer_session(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Explicitly marks the current uncompleted shopping session ABANDONED."""
    async with session_lock(db):
        sess = await abandon_current_session(db, user)
        if not sess:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active shopping session to abandon.")
        await db.commit()
        await db.refresh(sess)
    data = await serialize_shopping_session(db, sess)
    if sess.cart_id:
        await ws_manager.broadcast_to_channel(
            f"cart:{sess.cart_id}",
            WebSocketMessage(event="SESSION_UPDATED", data={"session_code": sess.session_code, "status": sess.status, "cart_id": sess.cart_id}),
        )
    return ShoppingSessionRead(**data)


@router.get("/sessions", response_model=List[ShoppingSessionRead])
async def get_customer_sessions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    skip: int = 0,
    limit: int = 50,
):
    rows = list(
        (
            await db.execute(
                select(ShoppingSession)
                .where(ShoppingSession.user_id == user.id)
                .order_by(desc(ShoppingSession.started_at), desc(ShoppingSession.id))
                .offset(skip)
                .limit(min(limit, 100))
            )
        ).scalars().all()
    )
    return [ShoppingSessionRead(**(await serialize_shopping_session(db, s))) for s in rows]


@router.get("/payments", response_model=List[PaymentRead])
async def get_customer_payments(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    skip: int = 0,
    limit: int = 50,
):
    rows = (
        await db.execute(
            select(Payment, Order.order_number)
            .join(Order, Order.id == Payment.order_id)
            .where(Order.user_id == user.id)
            .order_by(desc(Payment.created_at), desc(Payment.id))
            .offset(skip)
            .limit(min(limit, 100))
        )
    ).all()
    return [
        PaymentRead(
            id=p.id,
            order_id=p.order_id,
            order_number=ord_num,
            customer_id=p.customer_id,
            payment_reference=p.payment_reference,
            payment_method=p.payment_method,
            payment_mode=p.payment_mode,
            amount=p.amount,
            currency=p.currency,
            payment_status=p.payment_status,
            idempotency_key=p.idempotency_key,
            created_at=p.created_at,
            updated_at=p.updated_at,
        )
        for p, ord_num in rows
    ]


@router.post("/link-guest", response_model=GuestLinkResponse)
async def link_guest_session(
    request: Request,
    payload: GuestLinkRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Safely transfers an authenticated guest session's data into this registered account."""
    client_ip = extract_client_ip(request)
    link_bucket = [("link_guest", f"{client_ip}:uid:{user.id}", settings.AUTH_LINK_GUEST_FAIL_LIMIT, settings.AUTH_LINK_GUEST_WINDOW_SEC)]
    await check_rate_limits(
        db.get_bind(),
        link_bucket,
        detail="Too many failed guest-link attempts. Please wait before retrying.",
    )
    async with session_lock(db):
        try:
            summary = await link_guest_to_registered_account(db, user, payload.guest_token)
            await db.commit()
        except HTTPException:
            await db.rollback()
            await consume_rate_limits(db, link_bucket, enforce=False)
            raise
    await reset_rate_limit_buckets(db, [("link_guest", f"{client_ip}:uid:{user.id}")])
    return GuestLinkResponse(
        **summary,
        message="Guest shopping history linked to your account without duplicates.",
    )


@router.get("/orders", response_model=List[OrderRead])
async def get_customer_order_history(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    skip: int = 0,
    limit: int = 50,
):
    """
    Returns the authenticated customer's order history, newest first.
    A customer can only access their own orders.
    """
    stmt = (
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(desc(Order.created_at))
        .offset(skip)
        .limit(limit)
    )
    res = await db.execute(stmt)
    orders = res.scalars().all()
    return orders


@router.get("/orders/{order_number}", response_model=OrderRead)
async def get_customer_order_detail(
    order_number: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns a specific order's details including all items.
    Enforces ownership — customers can only view their own orders.
    """
    stmt = select(Order).where(Order.order_number == order_number)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    # Ownership check — critical security boundary
    if order.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. This order does not belong to your account.",
        )

    return order


@router.get("/orders/{order_number}/qr-image")
async def get_customer_order_qr(
    order_number: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns the QR image PNG for a specific order.
    Enforces ownership — only the order's customer can retrieve it.
    """
    stmt = select(Order).where(Order.order_number == order_number)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    if order.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied.",
        )

    png_bytes = await qr_service.generate_qr_bytes(order.qr_token)
    return Response(content=png_bytes, media_type="image/png")
