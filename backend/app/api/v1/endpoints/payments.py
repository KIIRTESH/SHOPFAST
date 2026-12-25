import asyncio
import uuid
import weakref
from contextlib import nullcontext
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.orders import get_counter_lock
from app.core.auth import get_current_user, is_store_admin, validate_counter_access
from app.core.money import calc_basket_totals_decimal, round_money
from app.services.orchestration_service import assign_order_auto
from app.db.session import get_db
from app.models.order import Order
from app.models.payment import (
    PAYMENT_MODE_DEMO,
    PAYMENT_STATUS_PENDING,
    PAYMENT_STATUS_SIMULATED_SUCCESS,
    REFUNDED_PAYMENT_STATUSES,
    SETTLED_PAYMENT_STATUSES,
    Payment,
)
from app.models.user import User
from app.schemas.order import OrderRead
from app.schemas.payment import DemoPaymentRequest, DemoPaymentResponse, PaymentRead
from app.services.payment_events import broadcast_paid_order_events
from app.services.inventory_service import record_stock_movement
from app.services.shopping_session_service import complete_session_for_order
from app.schemas.ws import WebSocketMessage
from app.services.websocket_manager import ws_manager

router = APIRouter(tags=["Payments"])

_sqlite_payment_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _payment_lock(db: AsyncSession):
    if "sqlite" not in db.get_bind().dialect.name.lower():
        return nullcontext()
    loop = asyncio.get_running_loop()
    lock = _sqlite_payment_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sqlite_payment_locks[loop] = lock
    return lock


def _to_payment_read(payment: Payment, order_number: str) -> PaymentRead:
    return PaymentRead(
        id=payment.id,
        order_id=payment.order_id,
        order_number=order_number,
        customer_id=payment.customer_id,
        payment_reference=payment.payment_reference,
        payment_method=payment.payment_method,
        payment_mode=payment.payment_mode,
        amount=payment.amount,
        currency=payment.currency,
        payment_status=payment.payment_status,
        idempotency_key=payment.idempotency_key,
        created_at=payment.created_at,
        updated_at=payment.updated_at,
    )


def _recalculate_order_total(order: Order):
    _, _, _, total = calc_basket_totals_decimal((i.unit_price, i.quantity) for i in order.items)
    return total


@router.post("/orders/{order_number}/pay", response_model=DemoPaymentResponse)
async def confirm_demo_payment(
    order_number: str,
    payload: DemoPaymentRequest,
    x_idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Confirms a simulated DEMO payment for an authenticated customer's pending order.

    No real payment gateway or fund transfer is used. Server recalculates payable amount
    from persisted order items and ignores client-supplied amounts/statuses/references.
    """
    idemp_key = (payload.idempotency_key or (x_idempotency_key or "")).strip() or None
    is_pg = "postgres" in db.get_bind().dialect.name.lower()
    created_payment: Optional[Payment] = None
    completed_sess = None
    order: Optional[Order] = None
    items_summary = []

    async with _payment_lock(db), get_counter_lock(db):
        try:
            stmt = select(Order).where(Order.order_number == order_number)
            if is_pg:
                stmt = stmt.with_for_update()
            order = (await db.execute(stmt)).scalars().first()
            if not order:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

            # Only the order owner may pay; staff and other customers are strictly blocked.
            if order.user_id != current_user.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. You can only pay for your own order.",
                )

            if idemp_key:
                existing_by_key = (
                    await db.execute(select(Payment).where(Payment.idempotency_key == idemp_key))
                ).scalars().first()
                if existing_by_key:
                    if existing_by_key.customer_id != current_user.id or existing_by_key.order_id != order.id:
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail="Idempotency key is already used by another payment.",
                        )
                    return DemoPaymentResponse(
                        payment=_to_payment_read(existing_by_key, order.order_number),
                        order=OrderRead.model_validate(order),
                        message="Demo payment already confirmed (simulation only; no real money transferred).",
                    )

            if order.verification_status == "CANCELLED" or order.payment_status in REFUNDED_PAYMENT_STATUSES or order.stock_released_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cancelled, expired, or refunded orders cannot be paid.",
                )

            existing_settled = (
                await db.execute(
                    select(Payment).where(
                        Payment.order_id == order.id,
                        Payment.payment_status == PAYMENT_STATUS_SIMULATED_SUCCESS,
                    )
                )
            ).scalars().first()
            if existing_settled or order.payment_status in SETTLED_PAYMENT_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This order has already been paid.",
                )

            if not order.items:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Order has no items to pay for.",
                )

            amount = _recalculate_order_total(order)
            if amount <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Order payable amount must be greater than zero.",
                )

            subtotal, tax_amount, discount_amount, amount = calc_basket_totals_decimal(
                (i.unit_price, i.quantity) for i in order.items
            )
            payment_ref = f"DEMO-{uuid.uuid4().hex[:10].upper()}"

            # Atomic state transition prevents /pay and expire_stale_reservations from both winning on the same order
            claimed_pay = (
                await db.execute(
                    update(Order)
                    .where(
                        Order.id == order.id,
                        Order.payment_status == PAYMENT_STATUS_PENDING,
                        Order.verification_status != "CANCELLED",
                        Order.stock_released_at.is_(None),
                    )
                    .values(
                        payment_status=PAYMENT_STATUS_SIMULATED_SUCCESS,
                        payment_mode=PAYMENT_MODE_DEMO,
                        payment_method=PAYMENT_MODE_DEMO,
                        payment_reference=payment_ref,
                        reservation_expires_at=None,
                        subtotal=subtotal,
                        tax_amount=tax_amount,
                        discount_amount=discount_amount,
                        total_amount=amount,
                    )
                    .returning(Order.id)
                )
            ).scalar_one_or_none()
            if claimed_pay is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cancelled, expired, or already-paid orders cannot be paid.",
                )
            await db.refresh(order)

            created_payment = Payment(
                order_id=order.id,
                customer_id=current_user.id,
                payment_reference=payment_ref,
                payment_method=PAYMENT_MODE_DEMO,
                payment_mode=PAYMENT_MODE_DEMO,
                amount=amount,
                currency="INR",
                payment_status=PAYMENT_STATUS_SIMULATED_SUCCESS,
                idempotency_key=idemp_key,
            )
            db.add(created_payment)
            from app.models.product import Product
            for itm in order.items:
                cur_sq = (await db.execute(select(Product.stock_qty).where(Product.barcode == itm.product_barcode))).scalar_one_or_none()
                sq_val = int(cur_sq) if cur_sq is not None else 0
                record_stock_movement(
                    db,
                    barcode=itm.product_barcode,
                    product_name=itm.product_name,
                    movement_type="SALE_FINALIZED",
                    previous_stock=sq_val,
                    new_stock=sq_val,
                    reason=f"Demo payment {payment_ref} confirmed (stock already reserved on #{order.order_number})",
                    actor_username=current_user.username,
                    actor_user_id=current_user.id,
                    order_number=order.order_number,
                )
            completed_sess = await complete_session_for_order(db, order)

            # Assign an eligible active counter ONLY after payment succeeds via orchestration engine.
            # If no counter is eligible, preserve the paid order as UNASSIGNED for recovery/admin attention.
            if not order.counter_id or not order.assigned_counter_number or order.assigned_counter_number == "UNASSIGNED":
                total_units = sum(i.quantity for i in order.items)
                await assign_order_auto(db, order, total_units=total_units)

            items_summary = [
                {
                    "barcode": i.product_barcode,
                    "name": i.product_name,
                    "price": round_money(i.unit_price),
                    "quantity": i.quantity,
                }
                for i in order.items
            ]

            await db.commit()
            await db.refresh(created_payment)
            await db.refresh(order)
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            if idemp_key:
                existing_by_key = (
                    await db.execute(select(Payment).where(Payment.idempotency_key == idemp_key))
                ).scalars().first()
                existing_ord = (
                    await db.execute(select(Order).where(Order.order_number == order_number))
                ).scalars().first()
                if existing_by_key and existing_ord and existing_by_key.customer_id == current_user.id and existing_by_key.order_id == existing_ord.id:
                    return DemoPaymentResponse(
                        payment=_to_payment_read(existing_by_key, existing_ord.order_number),
                        order=OrderRead.model_validate(existing_ord),
                        message="Demo payment already confirmed (simulation only; no real money transferred).",
                    )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Payment already processed for this order.",
            )
        except SQLAlchemyError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database busy while confirming demo payment. Please retry.",
            )

    await broadcast_paid_order_events(order, items_summary, payment=created_payment)
    if completed_sess and completed_sess.cart_id:
        await ws_manager.broadcast_to_channel(
            f"cart:{completed_sess.cart_id}",
            WebSocketMessage(
                event="SESSION_UPDATED",
                data={
                    "session_code": completed_sess.session_code,
                    "status": completed_sess.status,
                    "order_number": order.order_number,
                    "cart_id": completed_sess.cart_id,
                },
            ),
        )
    return DemoPaymentResponse(
        payment=_to_payment_read(created_payment, order.order_number),
        order=OrderRead.model_validate(order),
        message="Demo payment successful. Simulation only — no real money was transferred.",
    )


@router.get("/orders/{order_number}/payment", response_model=PaymentRead)
async def get_order_payment(
    order_number: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve the latest payment record for an order (owner, assigned staff, or store_admin)."""
    order = (await db.execute(select(Order).where(Order.order_number == order_number))).scalars().first()
    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

    if current_user.role not in ("admin", "staff", "store_admin") and order.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
    if current_user.role in ("admin", "staff") and not is_store_admin(current_user):
        eff_counter = await validate_counter_access(current_user, db=db)
        if order.assigned_counter_number != eff_counter:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Order belongs to Counter {order.assigned_counter_number}.",
            )

    payment = (
        await db.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.id.desc())
        )
    ).scalars().first()
    if not payment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No payment record found for this order.")

    return _to_payment_read(payment, order.order_number)
