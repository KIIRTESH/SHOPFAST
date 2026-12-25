import asyncio
import uuid
import weakref
from contextlib import nullcontext
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Header, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update, delete, text
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.money import calc_basket_totals_decimal, calc_line_total_decimal, quantize_money, round_money
from app.db.session import get_db
from app.models.order import Order, OrderItem
from app.models.payment import (
    PAYMENT_MODE_DEMO,
    PAYMENT_STATUS_PENDING,
    PAYMENT_STATUS_SIMULATED_SUCCESS,
    REFUNDED_PAYMENT_STATUSES,
    SETTLED_PAYMENT_STATUSES,
    Payment,
)
from app.models.counter import Counter
from app.models.product import Product
from app.models.user import User
from app.core.auth import get_current_user, require_admin, is_store_admin, validate_counter_access
from app.api.v1.endpoints.products import find_active_product_by_barcode
from app.schemas.order import (
    OrderCreate,
    OrderRead,
    QRVerificationRequest,
    QRVerificationResponse,
)
from app.schemas.ws import WebSocketMessage
from datetime import timedelta
from app.services.orchestration_service import (
    assign_order_auto,
    record_assignment_log,
    select_best_counter,
    utc_now_naive,
)
from app.services.payment_events import broadcast_paid_order_events
from app.services.inventory_service import record_stock_movement
from app.services.shopping_session_service import sync_session_on_checkout
from app.services.qr_service import qr_service
from app.services.websocket_manager import ws_manager

router = APIRouter(prefix="/orders", tags=["Orders"])


# Serializes SQLite counter allocation + order commit per event loop within this process.
# PostgreSQL uses transaction-scoped advisory locks so serialization works across workers.
_sqlite_counter_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_COUNTER_ASSIGN_ADVISORY_LOCK_ID = 73019421


def get_counter_lock(db: AsyncSession):
    if "sqlite" not in db.get_bind().dialect.name.lower():
        return nullcontext()
    loop = asyncio.get_running_loop()
    lock = _sqlite_counter_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sqlite_counter_locks[loop] = lock
    return lock


async def _assign_counter(db: AsyncSession, total_item_units: int) -> Counter:
    """Delegates to the Stage 2 deterministic orchestration scoring engine."""
    pick = await select_best_counter(db, total_item_units)
    if not pick:
        raise HTTPException(status_code=503, detail="No active checkout counters available.")
    return pick[0]


@router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    x_idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Creates a finalized order after customer payment confirmation.

    Security:
    - Authentication is strictly required (no ghost/anonymous checkout).
    - Product prices are re-validated from the database. Client-sent prices are ignored.
    - QR token contains only the order_number — no sensitive data in the barcode.
    - Counter is assigned by least-load algorithm, not by client preference.
    - Order is linked to the authenticated user_id for history retrieval.
    - Idempotency key prevents duplicate charges or double stock decrements on network retry.
    """
    if not payload.items:
        raise HTTPException(status_code=400, detail="Order must contain at least 1 item.")

    user = current_user

    # --- Idempotency Check: prevent duplicate orders on retry without leaking other users' orders ---
    idemp_key = payload.idempotency_key or (x_idempotency_key.strip() if x_idempotency_key else None)
    if idemp_key:
        idemp_stmt = select(Order).where(Order.idempotency_key == idemp_key)
        idemp_res = await db.execute(idemp_stmt)
        existing_order = idemp_res.scalars().first()
        if existing_order:
            if existing_order.user_id != user.id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key is already used by another account.",
                )
            return existing_order

    # --- Server-side price validation, atomic stock decrement, assignment, and commit ---
    # Wrapped in get_counter_lock(db) on SQLite so concurrent checkouts and /pay never lock-collide.
    validated_items = []
    stock_updates = []
    async with get_counter_lock(db):
      try:
        # Validate and coalesce duplicate barcodes cleanly before stock updates & OrderItem creation.
        canonical_quantities = {}
        canonical_products = {}
        for item in payload.items:
            if item.quantity <= 0:
                raise HTTPException(status_code=400, detail=f"Quantity must be at least 1 for '{item.product_barcode}'.")
            product = await find_active_product_by_barcode(db, item.product_barcode)
            if not product:
                raise HTTPException(
                    status_code=400,
                    detail=f"Product with barcode '{item.product_barcode}' not found or inactive.",
                )
            canonical_products[product.barcode] = product
            canonical_quantities[product.barcode] = canonical_quantities.get(product.barcode, 0) + int(item.quantity)

        # Sort by barcode so concurrent multi-item checkouts acquire Product row locks deterministically (deadlock-free on PG)
        for barcode in sorted(canonical_quantities.keys()):
            product = canonical_products[barcode]
            qty = canonical_quantities[barcode]

            if product.stock_qty <= 0:
                raise HTTPException(status_code=400, detail=f"'{product.name}' is out of stock.")
            if product.stock_qty < qty:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot purchase {qty} units of '{product.name}'. Only {product.stock_qty} in stock."
                )

            # Atomic stock decrement using RETURNING so WS payload reflects exact DB stock (avoids double-subtraction)
            stock_update_stmt = (
                update(Product)
                .where(Product.barcode == product.barcode, Product.stock_qty >= qty, Product.is_active == True)
                .values(stock_qty=Product.stock_qty - qty)
                .returning(Product.stock_qty)
            )
            update_res = await db.execute(stock_update_stmt)
            new_stock = update_res.scalar_one_or_none()
            if new_stock is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Concurrent purchase conflict: remaining stock for '{product.name}' is insufficient."
                )

            init_stock = getattr(product, "initial_stock_qty", 100) or 100

            validated_items.append({
                "barcode": product.barcode,
                "name": product.name,
                "price": quantize_money(product.price),       # Server price — immutable Decimal
                "quantity": qty,
                "new_stock": new_stock,
                "initial_stock": init_stock,
            })

            stock_updates.append({
                "barcode": product.barcode,
                "name": product.name,
                "stock_qty": new_stock,
                "initial_stock_qty": init_stock,
                "stock_change": new_stock - init_stock,
                "price": round_money(product.price),
            })

        # --- Calculate financials ---
        subtotal, tax_amount, discount_amount, total_amount = calc_basket_totals_decimal(
            (v["price"], v["quantity"]) for v in validated_items
        )

        total_item_units = sum(v["quantity"] for v in validated_items)

        # Deferred-payment orders stay UNASSIGNED until POST /orders/{n}/pay succeeds.
        assigned_counter = None
        if not payload.defer_payment:
            if payload.preferred_counter and settings.counter_override_enabled:
                c_res = await db.execute(
                    select(Counter).where(
                        Counter.counter_number == payload.preferred_counter,
                        Counter.is_active == True,
                    )
                )
                assigned_counter = c_res.scalars().first()

            if not assigned_counter:
                assigned_counter = await _assign_counter(db, total_item_units)

        order_number = f"FS-{uuid.uuid4().hex[:6].upper()}"

        # QR token = just the order number. Nothing else.
        qr_token = order_number

        customer_name = (
            user.display_name if user else (payload.customer_identifier or "Guest")
        )

        payment_ref = None if payload.defer_payment else f"DEMO-{uuid.uuid4().hex[:10].upper()}"
        initial_order_payment_status = PAYMENT_STATUS_PENDING if payload.defer_payment else "PAID"
        now_utc = utc_now_naive()
        order = Order(
            order_number=order_number,
            customer_identifier=customer_name,
            user_id=user.id if user else None,
            subtotal=subtotal,
            tax_amount=tax_amount,
            discount_amount=discount_amount,
            total_amount=total_amount,
            # Server-decided demo mode. defer_payment=True awaits explicit POST /orders/{n}/pay;
            # legacy defer_payment=False keeps "PAID" for backward compatibility while recording
            # a traceable DEMO / SIMULATED_SUCCESS payment row atomically.
            payment_status=initial_order_payment_status,
            payment_method=PAYMENT_MODE_DEMO if payload.defer_payment else payload.payment_method,
            payment_mode=PAYMENT_MODE_DEMO,
            payment_reference=payment_ref,
            counter_id=assigned_counter.id if assigned_counter else None,
            assigned_counter_number=assigned_counter.counter_number if assigned_counter else "UNASSIGNED",
            assigned_at=now_utc if assigned_counter else None,
            assignment_reason=(
                "Assigned at checkout (legacy immediate mode)" if assigned_counter else "Awaiting payment confirmation"
            ),
            stock_reserved_at=now_utc if payload.defer_payment else None,
            reservation_expires_at=(
                now_utc + timedelta(minutes=settings.STOCK_RESERVATION_MINUTES) if payload.defer_payment else None
            ),
            qr_token=qr_token,
            verification_status="PENDING",
            idempotency_key=idemp_key,
        )
        db.add(order)
        await db.flush()
        if assigned_counter:
            assigned_counter.last_activity_at = now_utc
            record_assignment_log(
                db, order, None, assigned_counter.counter_number, "AUTO_ASSIGNED",
                "Assigned at checkout (legacy immediate mode)",
            )

        created_payment = None
        if not payload.defer_payment:
            created_payment = Payment(
                order_id=order.id,
                customer_id=user.id if user else None,
                payment_reference=payment_ref,
                payment_method=payload.payment_method,
                payment_mode=PAYMENT_MODE_DEMO,
                amount=total_amount,
                currency="INR",
                payment_status=PAYMENT_STATUS_SIMULATED_SUCCESS,
                idempotency_key=idemp_key,
            )
            db.add(created_payment)

        for v in validated_items:
            db.add(OrderItem(
                order_id=order.id,
                product_barcode=v["barcode"],
                product_name=v["name"],
                unit_price=v["price"],
                quantity=v["quantity"],
                total_price=calc_line_total_decimal(v["price"], v["quantity"]),
            ))
            record_stock_movement(
                db,
                barcode=v["barcode"],
                product_name=v["name"],
                movement_type="RESERVATION_CREATED" if payload.defer_payment else "SALE_DEDUCTED",
                previous_stock=v["new_stock"] + v["quantity"],
                new_stock=v["new_stock"],
                reason=(
                    f"Stock reserved for pending order #{order.order_number}"
                    if payload.defer_payment
                    else f"Sold in immediate demo order #{order.order_number}"
                ),
                actor_username=user.username,
                actor_user_id=user.id,
                order_number=order.order_number,
            )

        # Atomically validate and close customer server-side cart session (fixes BUG-008)
        if payload.cart_id:
            from app.models.cart import Cart, CartItem
            cart_res = await db.execute(select(Cart).where(Cart.id == payload.cart_id))
            c_obj = cart_res.scalars().first()
            if not c_obj:
                await db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Cart '{payload.cart_id}' not found.",
                )
            is_cart_owner = (
                (c_obj.user_id == user.id)
                if c_obj.user_id is not None
                else (not c_obj.customer_identifier or c_obj.customer_identifier == user.username)
            )
            if not is_cart_owner and user.role not in ("admin", "staff", "store_admin"):
                await db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. This cart belongs to another user.",
                )
            c_obj.status = "COMPLETED"
            await db.execute(delete(CartItem).where(CartItem.cart_id == payload.cart_id))
        if user.role == "customer":
            await sync_session_on_checkout(db, user, payload.cart_id, order)

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if idemp_key:
                idemp_res = await db.execute(select(Order).where(Order.idempotency_key == idemp_key))
                existing_order = idemp_res.scalars().first()
                if existing_order:
                    if existing_order.user_id != user.id:
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail="Idempotency key is already used by another account.",
                        )
                    return existing_order
            raise
      except HTTPException:
        await db.rollback()
        raise
    await db.refresh(order)

    # Real-time WebSocket broadcasts after commit.
    # Unpaid deferred orders hold off staff/payment-success alerts until /orders/{n}/pay commits.
    if created_payment is not None:
        await db.refresh(created_payment)
        await broadcast_paid_order_events(order, validated_items, payment=created_payment)

    # Global real-time stock update event (updates admin inventory table & customer view immediately)
    await ws_manager.broadcast_global(
        WebSocketMessage(
            event="STOCK_UPDATED",
            data={"products": stock_updates}
        )
    )

    return order


@router.post("/verify-qr", response_model=QRVerificationResponse)
async def verify_order_qr(
    payload: QRVerificationRequest,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """
    Legacy QR verification endpoint — requires staff/admin authentication.
    The primary verification flow now uses /admin/verify/lookup.
    """
    # qr_token is now just the order_number string
    order_num = payload.qr_token.strip()

    stmt = select(Order).where(Order.order_number == order_num)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        return QRVerificationResponse(valid=False, message="Order not found.")

    if order.payment_status not in SETTLED_PAYMENT_STATUSES:
        return QRVerificationResponse(valid=False, message="Payment not confirmed for this order.")

    return QRVerificationResponse(
        valid=True,
        order=OrderRead.model_validate(order),
        message=f"Order #{order.order_number} is valid.",
    )


@router.get("/{order_number}/qr-image")
async def get_order_qr_image(
    order_number: str,
    token: Optional[str] = None,
    authorization: Optional[str] = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns the server-rendered QR PNG for an order.
    The QR encodes only the order_number — the admin terminal resolves everything else from the DB.
    Requires customer ownership or admin role. Authenticated via Bearer token or token query param.
    """
    auth_token = None
    if authorization and authorization.startswith("Bearer "):
        auth_token = authorization.removeprefix("Bearer ").strip()
    elif token:
        auth_token = token.strip()

    if not auth_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to access order QR image."
        )

    from datetime import datetime, timezone
    from app.models.session import UserSession
    res = await db.execute(select(UserSession).where(UserSession.token == auth_token))
    session = res.scalars().first()
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session token.")

    now = datetime.now(timezone.utc)
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired.")

    current_user = session.user
    if not current_user or not current_user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Inactive account.")

    stmt = select(Order).where(Order.order_number == order_number)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    if current_user.role not in ("admin", "staff", "store_admin") and order.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied."
        )

    if current_user.role in ("admin", "staff", "store_admin") and not is_store_admin(current_user):
        eff_counter = await validate_counter_access(current_user, db=db)
        if order.assigned_counter_number != eff_counter:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Order is assigned to Counter {order.assigned_counter_number}, not Counter {eff_counter}."
            )

    png_bytes = await qr_service.generate_qr_bytes(order.qr_token)
    return Response(content=png_bytes, media_type="image/png")


@router.get("/{order_number}", response_model=OrderRead)
async def get_order_by_number(
    order_number: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns order status and details by order number.
    Enables live status polling for checkout and verification terminals.
    Strictly verifies user ownership or admin role to prevent IDOR data leaks.
    """
    stmt = select(Order).where(Order.order_number == order_number)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    if current_user.role not in ("admin", "staff", "store_admin") and order.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. You do not own this order."
        )

    if current_user.role in ("admin", "staff", "store_admin") and not is_store_admin(current_user):
        eff_counter = await validate_counter_access(current_user, db=db)
        if order.assigned_counter_number != eff_counter:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Order is assigned to Counter {order.assigned_counter_number}, not Counter {eff_counter}."
            )

    return order
