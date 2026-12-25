import asyncio
import secrets
import weakref
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import delete, desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.money import calc_basket_totals
from app.models.cart import Cart, CartItem
from app.models.order import Order
from app.models.payment import Payment, SETTLED_PAYMENT_STATUSES
from app.models.product import Product
from app.models.session import UserSession
from app.models.shopping_session import (
    RECOVERABLE_SESSION_STATUSES,
    SESSION_STATUS_ABANDONED,
    SESSION_STATUS_ACTIVE,
    SESSION_STATUS_CHECKOUT,
    SESSION_STATUS_COMPLETED,
    SESSION_STATUS_EXPIRED,
    ShoppingSession,
)
from app.models.user import User
from app.services.orchestration_service import _to_naive_utc, utc_now_naive

_sqlite_session_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def session_lock(db: AsyncSession):
    if "sqlite" not in db.get_bind().dialect.name.lower():
        return nullcontext()
    loop = asyncio.get_running_loop()
    lock = _sqlite_session_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sqlite_session_locks[loop] = lock
    return lock


def is_guest_account(user: User) -> bool:
    return bool(getattr(user, "is_guest", False) or user.username == "guest" or user.username.startswith("guest_"))


def _new_cart_id() -> str:
    return f"cart_{secrets.token_hex(8)}"


def _new_session_code() -> str:
    return f"SES-{secrets.token_hex(6).upper()}"


def _next_expiry(now: datetime) -> datetime:
    return now + timedelta(minutes=max(1, settings.SHOPPING_SESSION_EXPIRE_MINUTES))


async def _lock_user_pg(db: AsyncSession, user_id: int) -> None:
    if "postgres" in db.get_bind().dialect.name.lower():
        await db.execute(select(User.id).where(User.id == user_id).with_for_update())


async def expire_stale_sessions(db: AsyncSession) -> List[ShoppingSession]:
    """Marks overdue ACTIVE/CHECKOUT sessions EXPIRED without touching completed or paid orders."""
    now = utc_now_naive()
    stmt = select(ShoppingSession).where(
        ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
        ShoppingSession.expires_at.is_not(None),
        ShoppingSession.expires_at <= now,
    )
    stale = list((await db.execute(stmt)).scalars().all())
    for s in stale:
        if s.order_id:
            ord_obj = (await db.execute(select(Order).where(Order.id == s.order_id))).scalars().first()
            if ord_obj and ord_obj.payment_status in SETTLED_PAYMENT_STATUSES:
                s.status = SESSION_STATUS_COMPLETED
                s.completed_at = s.completed_at or now
                s.expires_at = None
                continue
        s.status = SESSION_STATUS_EXPIRED
        if s.cart_id:
            cart = (await db.execute(select(Cart).where(Cart.id == s.cart_id))).scalars().first()
            if cart and cart.status == "ACTIVE":
                cart.status = SESSION_STATUS_EXPIRED
    if stale:
        # autoflush=False requires flushing EXPIRED transitions before subsequent queries in the same session.
        await db.flush()
    return stale


async def get_or_create_active_session(
    db: AsyncSession,
    user: User,
    preferred_cart_id: Optional[str] = None,
    touch: bool = True,
) -> Tuple[ShoppingSession, Cart]:
    """Idempotently recovers the user's unexpired session & cart, or creates one atomically."""
    await _lock_user_pg(db, user.id)
    await expire_stale_sessions(db)
    now = utc_now_naive()

    stmt = (
        select(ShoppingSession)
        .where(
            ShoppingSession.user_id == user.id,
            ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
        )
        .order_by(desc(ShoppingSession.last_activity_at), desc(ShoppingSession.id))
    )
    existing_sessions = list((await db.execute(stmt)).scalars().all())
    chosen: Optional[ShoppingSession] = None
    cart: Optional[Cart] = None

    for sess in existing_sessions:
        if sess.order_id:
            ord_obj = (await db.execute(select(Order).where(Order.id == sess.order_id))).scalars().first()
            if ord_obj and ord_obj.payment_status in SETTLED_PAYMENT_STATUSES:
                sess.status = SESSION_STATUS_COMPLETED
                sess.completed_at = sess.completed_at or now
                sess.expires_at = None
                continue
        if chosen is None:
            chosen = sess
            if sess.cart_id:
                c = (await db.execute(select(Cart).where(Cart.id == sess.cart_id))).scalars().first()
                if c and (c.user_id == user.id or c.customer_identifier == user.username or c.user_id is None):
                    if c.status == "ACTIVE":
                        cart = c
        else:
            # Deduplicate any stray recoverable session rows safely
            sess.status = SESSION_STATUS_ABANDONED
            sess.expires_at = None

    if chosen and cart is None:
        cart = Cart(
            id=_new_cart_id(),
            customer_identifier=user.username,
            user_id=user.id,
            shopping_session_id=chosen.id,
            status="ACTIVE",
        )
        db.add(cart)
        await db.flush()
        chosen.cart_id = cart.id

    if chosen is None:
        if preferred_cart_id:
            cand = (await db.execute(select(Cart).where(Cart.id == preferred_cart_id))).scalars().first()
            if cand and cand.status == "ACTIVE" and (
                cand.user_id == user.id or (cand.user_id is None and (not cand.customer_identifier or cand.customer_identifier == user.username))
            ):
                cart = cand
        if cart is None:
            cart = Cart(
                id=_new_cart_id(),
                customer_identifier=user.username,
                user_id=user.id,
                status="ACTIVE",
            )
            db.add(cart)
            await db.flush()
        chosen = ShoppingSession(
            session_code=_new_session_code(),
            user_id=user.id,
            is_guest=is_guest_account(user),
            cart_id=cart.id,
            status=SESSION_STATUS_ACTIVE,
            started_at=now,
            last_activity_at=now,
            expires_at=_next_expiry(now),
        )
        db.add(chosen)
        await db.flush()
        cart.shopping_session_id = chosen.id
        cart.user_id = user.id
        cart.customer_identifier = user.username

    if touch:
        chosen.last_activity_at = now
        chosen.expires_at = _next_expiry(now)
        user.last_seen_at = now
    if cart.user_id is None:
        cart.user_id = user.id
    if not cart.customer_identifier:
        cart.customer_identifier = user.username
    if cart.shopping_session_id is None:
        cart.shopping_session_id = chosen.id

    await db.flush()
    return chosen, cart


async def touch_session_for_cart(db: AsyncSession, user: User, cart: Cart) -> Optional[ShoppingSession]:
    """Updates activity timestamps when a customer mutates their cart (skipping staff reads)."""
    if user.role != "customer":
        return None
    now = utc_now_naive()
    user.last_seen_at = now
    cart.user_id = cart.user_id or user.id
    if cart.status != "ACTIVE":
        return None

    sess = None
    if cart.shopping_session_id:
        sess = (await db.execute(select(ShoppingSession).where(ShoppingSession.id == cart.shopping_session_id))).scalars().first()
    if not sess:
        sess = (
            await db.execute(
                select(ShoppingSession)
                .where(
                    ShoppingSession.user_id == user.id,
                    ShoppingSession.cart_id == cart.id,
                    ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
                )
                .order_by(desc(ShoppingSession.id))
            )
        ).scalars().first()
    if not sess:
        sess = ShoppingSession(
            session_code=_new_session_code(),
            user_id=user.id,
            is_guest=is_guest_account(user),
            cart_id=cart.id,
            status=SESSION_STATUS_ACTIVE,
            started_at=now,
            last_activity_at=now,
            expires_at=_next_expiry(now),
        )
        db.add(sess)
        await db.flush()
        cart.shopping_session_id = sess.id
    elif sess.status in RECOVERABLE_SESSION_STATUSES:
        sess.last_activity_at = now
        sess.expires_at = _next_expiry(now)
    return sess


async def sync_session_on_checkout(db: AsyncSession, user: User, cart_id: Optional[str], order: Order) -> Optional[ShoppingSession]:
    """Links an order to its shopping session and advances status to CHECKOUT or COMPLETED."""
    now = utc_now_naive()
    user.last_seen_at = now
    sess = None
    if cart_id:
        sess = (
            await db.execute(
                select(ShoppingSession)
                .where(ShoppingSession.cart_id == cart_id, ShoppingSession.user_id == user.id)
                .order_by(desc(ShoppingSession.id))
            )
        ).scalars().first()
    if not sess:
        sess = (
            await db.execute(
                select(ShoppingSession)
                .where(
                    ShoppingSession.user_id == user.id,
                    ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
                )
                .order_by(desc(ShoppingSession.id))
            )
        ).scalars().first()
    if not sess:
        sess = ShoppingSession(
            session_code=_new_session_code(),
            user_id=user.id,
            is_guest=is_guest_account(user),
            cart_id=cart_id,
            order_id=order.id,
            status=SESSION_STATUS_CHECKOUT,
            started_at=now,
            last_activity_at=now,
            expires_at=_next_expiry(now),
        )
        db.add(sess)
        await db.flush()

    if sess.status == SESSION_STATUS_COMPLETED:
        return sess
    sess.order_id = order.id
    sess.last_activity_at = now
    if order.payment_status in SETTLED_PAYMENT_STATUSES:
        sess.status = SESSION_STATUS_COMPLETED
        sess.completed_at = sess.completed_at or now
        sess.expires_at = None
    else:
        sess.status = SESSION_STATUS_CHECKOUT
        sess.expires_at = _next_expiry(now)
    return sess


async def complete_session_for_order(db: AsyncSession, order: Order) -> Optional[ShoppingSession]:
    """Idempotently marks the order's shopping session COMPLETED after simulated payment succeeds."""
    now = utc_now_naive()
    sess = (
        await db.execute(
            select(ShoppingSession).where(ShoppingSession.order_id == order.id).order_by(desc(ShoppingSession.id))
        )
    ).scalars().first()
    if not sess and order.user_id:
        sess = (
            await db.execute(
                select(ShoppingSession)
                .where(
                    ShoppingSession.user_id == order.user_id,
                    ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
                    ShoppingSession.order_id.is_(None),
                )
                .order_by(desc(ShoppingSession.id))
            )
        ).scalars().first()
    if not sess:
        return None
    sess.order_id = order.id
    sess.status = SESSION_STATUS_COMPLETED
    sess.last_activity_at = now
    sess.completed_at = sess.completed_at or now
    sess.expires_at = None
    return sess


async def abandon_current_session(db: AsyncSession, user: User) -> Optional[ShoppingSession]:
    """Explicitly abandons the current uncompleted shopping session (never affects paid orders)."""
    now = utc_now_naive()
    sess = (
        await db.execute(
            select(ShoppingSession)
            .where(
                ShoppingSession.user_id == user.id,
                ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
            )
            .order_by(desc(ShoppingSession.last_activity_at), desc(ShoppingSession.id))
        )
    ).scalars().first()
    if not sess:
        return None
    if sess.order_id:
        ord_obj = (await db.execute(select(Order).where(Order.id == sess.order_id))).scalars().first()
        if ord_obj and ord_obj.payment_status in SETTLED_PAYMENT_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot abandon a session with a completed paid order.",
            )
    sess.status = SESSION_STATUS_ABANDONED
    sess.last_activity_at = now
    sess.expires_at = None
    if sess.cart_id:
        cart = (await db.execute(select(Cart).where(Cart.id == sess.cart_id))).scalars().first()
        if cart and cart.status == "ACTIVE":
            cart.status = SESSION_STATUS_ABANDONED
    user.last_seen_at = now
    return sess


async def link_guest_to_registered_account(
    db: AsyncSession,
    registered_user: User,
    guest_token: str,
) -> Dict[str, Any]:
    """Atomically transfers a verified guest session's carts, sessions, orders, and payments."""
    if is_guest_account(registered_user):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please sign in with a registered customer account to link a guest session.",
        )

    clean_token = guest_token.strip().removeprefix("Bearer ").strip()
    if not clean_token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Guest session token is required.")

    await _lock_user_pg(db, registered_user.id)
    gs_row = (await db.execute(select(UserSession).where(UserSession.token == clean_token))).scalars().first()
    if not gs_row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid guest session token.")

    exp = gs_row.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Guest session token has expired.")

    guest_user = (await db.execute(select(User).where(User.id == gs_row.user_id))).scalars().first()
    if not guest_user or not guest_user.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Guest session is no longer active.")
    if guest_user.id == registered_user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Guest session already belongs to this account.")
    if not is_guest_account(guest_user) or guest_user.role != "customer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only temporary guest shopper sessions can be linked to an account.",
        )

    await _lock_user_pg(db, guest_user.id)

    guest_orders = list((await db.execute(select(Order).where(Order.user_id == guest_user.id))).scalars().all())
    for ord_obj in guest_orders:
        ord_obj.user_id = registered_user.id
        if ord_obj.customer_identifier in ("Guest", "Guest Shopper", guest_user.username):
            ord_obj.customer_identifier = registered_user.display_name

    guest_payments = list((await db.execute(select(Payment).where(Payment.customer_id == guest_user.id))).scalars().all())
    for pay_obj in guest_payments:
        pay_obj.customer_id = registered_user.id

    guest_carts = list(
        (await db.execute(select(Cart).where((Cart.user_id == guest_user.id) | (Cart.customer_identifier == guest_user.username)))).scalars().all()
    )
    reg_active_cart = (
        await db.execute(
            select(Cart)
            .where(
                ((Cart.user_id == registered_user.id) | (Cart.customer_identifier == registered_user.username)),
                Cart.status == "ACTIVE",
            )
            .order_by(desc(Cart.updated_at))
        )
    ).scalars().first()

    merged_items = 0
    active_cart_id = reg_active_cart.id if reg_active_cart else None

    for g_cart in guest_carts:
        g_items = list((await db.execute(select(CartItem).where(CartItem.cart_id == g_cart.id))).scalars().all())
        if g_cart.status == "ACTIVE" and g_items:
            if reg_active_cart and reg_active_cart.id != g_cart.id:
                reg_items = list((await db.execute(select(CartItem).where(CartItem.cart_id == reg_active_cart.id))).scalars().all())
                if reg_items:
                    # Merge guest items into registered user's active cart capped at live stock
                    reg_by_bc = {i.product_barcode: i for i in reg_items}
                    for gi in g_items:
                        prod = (await db.execute(select(Product).where(Product.barcode == gi.product_barcode))).scalars().first()
                        max_stock = prod.stock_qty if prod else gi.quantity
                        if gi.product_barcode in reg_by_bc:
                            target = reg_by_bc[gi.product_barcode]
                            target.quantity = min(max_stock, target.quantity + gi.quantity) if max_stock > 0 else target.quantity
                            target.unit_price = prod.price if prod else gi.unit_price
                            merged_items += gi.quantity
                            await db.delete(gi)
                        else:
                            gi.cart_id = reg_active_cart.id
                            gi.quantity = min(max_stock, gi.quantity) if max_stock > 0 else gi.quantity
                            merged_items += gi.quantity
                    g_cart.status = SESSION_STATUS_ABANDONED
                    g_cart.user_id = registered_user.id
                    g_cart.customer_identifier = registered_user.username
                    continue
                else:
                    # Registered cart is empty — replace it with guest's populated cart
                    reg_active_cart.status = SESSION_STATUS_ABANDONED
            g_cart.user_id = registered_user.id
            g_cart.customer_identifier = registered_user.username
            active_cart_id = g_cart.id
            reg_active_cart = g_cart
        else:
            g_cart.user_id = registered_user.id
            g_cart.customer_identifier = registered_user.username
            if not active_cart_id and g_cart.status == "ACTIVE":
                active_cart_id = g_cart.id
                reg_active_cart = g_cart

    guest_sessions = list((await db.execute(select(ShoppingSession).where(ShoppingSession.user_id == guest_user.id))).scalars().all())
    reg_has_recoverable = (
        await db.execute(
            select(ShoppingSession.id).where(
                ShoppingSession.user_id == registered_user.id,
                ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
            )
        )
    ).first() is not None

    for gs in guest_sessions:
        gs.user_id = registered_user.id
        if gs.status in RECOVERABLE_SESSION_STATUSES:
            linked_cart = next((c for c in guest_carts if c.id == gs.cart_id), None)
            if linked_cart and linked_cart.status != "ACTIVE":
                gs.status = SESSION_STATUS_ABANDONED
                gs.expires_at = None
            elif reg_has_recoverable and active_cart_id != gs.cart_id:
                gs.status = SESSION_STATUS_ABANDONED
                gs.expires_at = None
            else:
                reg_has_recoverable = True

    # Retire the guest user and revoke all guest bearer tokens so the link cannot be replayed
    await db.execute(delete(UserSession).where(UserSession.user_id == guest_user.id))
    guest_user.is_active = False
    registered_user.last_seen_at = utc_now_naive()
    await db.flush()

    return {
        "linked_orders": len(guest_orders),
        "linked_payments": len(guest_payments),
        "linked_sessions": len(guest_sessions),
        "linked_carts": len(guest_carts),
        "merged_items": merged_items,
        "active_cart_id": active_cart_id,
    }


async def serialize_shopping_session(db: AsyncSession, sess: ShoppingSession) -> Dict[str, Any]:
    order_number = order_status = order_payment_status = None
    order_total = None
    if sess.order_id:
        ord_obj = (await db.execute(select(Order).where(Order.id == sess.order_id))).scalars().first()
        if ord_obj:
            order_number = ord_obj.order_number
            order_status = ord_obj.verification_status
            order_payment_status = ord_obj.payment_status
            order_total = ord_obj.total_amount

    cart_item_count = 0
    cart_total = 0.0
    if sess.cart_id:
        items = list((await db.execute(select(CartItem).where(CartItem.cart_id == sess.cart_id))).scalars().all())
        cart_item_count = sum(i.quantity for i in items)
        _, _, _, cart_total = calc_basket_totals((i.unit_price, i.quantity) for i in items) if cart_item_count > 0 else (0.0, 0.0, 0.0, 0.0)

    return {
        "id": sess.id,
        "session_code": sess.session_code,
        "user_id": sess.user_id,
        "is_guest": bool(sess.is_guest),
        "cart_id": sess.cart_id,
        "order_id": sess.order_id,
        "order_number": order_number,
        "order_status": order_status,
        "order_payment_status": order_payment_status,
        "order_total": order_total,
        "cart_item_count": cart_item_count,
        "cart_total": cart_total,
        "status": sess.status,
        "started_at": _to_naive_utc(sess.started_at),
        "last_activity_at": _to_naive_utc(sess.last_activity_at),
        "expires_at": _to_naive_utc(sess.expires_at),
        "completed_at": _to_naive_utc(sess.completed_at),
    }
