from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.db.session import get_db
from app.models.counter import Counter
from app.models.order import Order
from app.models.payment import SETTLED_PAYMENT_STATUSES
from app.models.user import User
from app.core.auth import get_current_user, require_staff, is_store_admin, validate_counter_access
from app.core.money import ZERO_MONEY, round_money
from app.schemas.counter import CounterRead, CounterMetrics
from app.services.queue_service import queue_service

router = APIRouter(prefix="/counters", tags=["Counters"])


@router.get("", response_model=List[CounterRead])
async def list_counters(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List active checkout registers. Revenue is exposed only to store admin (or staff's own counter)."""
    stmt = select(Counter).where(Counter.is_active == True)
    result = await db.execute(stmt)
    counters = result.scalars().all()

    show_all_revenue = is_store_admin(current_user)
    staff_own_counter = (
        current_user.counter_number
        if current_user.role in ("admin", "staff") and not show_all_revenue
        else None
    )

    response = []
    for c in counters:
        cust_count, _, wait_sec = await queue_service.get_counter_load(db, c)
        c_read = CounterRead.model_validate(c)
        c_read.current_queue_length = cust_count
        c_read.estimated_wait_seconds = wait_sec

        if show_all_revenue or (staff_own_counter and c.counter_number == staff_own_counter):
            rev_stmt = select(func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)).where(
                Order.assigned_counter_number == c.counter_number,
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
                Order.verification_status != "CANCELLED"
            )
            rev_res = await db.execute(rev_stmt)
            c_read.counter_revenue = round_money(rev_res.scalar() or 0)
        else:
            c_read.counter_revenue = 0.0
        response.append(c_read)

    return response


@router.get("/{counter_number}/metrics", response_model=CounterMetrics)
async def get_counter_metrics(
    counter_number: str,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve POS operations dashboard metrics for an authorized counter."""
    await validate_counter_access(current_user, counter_number, db=db)
    stmt = select(Counter).where(Counter.counter_number == counter_number)
    result = await db.execute(stmt)
    counter = result.scalars().first()

    if not counter:
        raise HTTPException(status_code=404, detail="Counter not found.")

    cust_count, items_count, _ = await queue_service.get_counter_load(db, counter)

    # Count verified orders today
    order_stmt = select(func.count(Order.id)).where(
        Order.assigned_counter_number == counter_number,
        Order.is_verified_by_cashier == True
    )
    order_res = await db.execute(order_stmt)
    verified_count = order_res.scalar() or 0

    return CounterMetrics(
        counter_number=counter_number,
        active_customers_in_line=cust_count,
        items_in_queue=items_count,
        avg_throughput_items_per_min=42.0 * counter.avg_scan_speed_factor,
        verified_today_count=verified_count
    )
