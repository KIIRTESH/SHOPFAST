from typing import List, Optional, Dict, Any
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc
from app.db.session import get_db
from app.models.order import Order
from app.models.payment import SETTLED_PAYMENT_STATUSES
from app.models.counter import Counter
from app.models.user import User
from app.schemas.admin import (
    AdminOrderVerificationDetail,
    AdminLookupRequest,
    AdminScanItemRequest,
    AdminScanItemResponse,
    AdminCompleteVerificationRequest,
    AdminDiscrepancyActionRequest,
    AdminTransactionSummary,
)
from app.core.config import settings
from app.core.money import ZERO_MONEY, round_money
from app.core.rate_limit import check_rate_limits, consume_rate_limits, reset_rate_limit_buckets
from app.core.auth import (
    require_staff,
    validate_counter_access,
    is_store_admin,
    verify_pin,
    create_pin_hash,
    extract_bearer_token,
    revoke_other_sessions,
)
from app.schemas.auth import ChangePinRequest
from app.schemas.orchestration import QueueOrderEntry, StaffAvailabilityUpdateRequest
from app.schemas.ws import WebSocketMessage
from app.services.admin_service import admin_service
from app.services.orchestration_service import (
    _to_naive_utc,
    accept_order as orch_accept_order,
    build_queue_entries,
    record_staff_audit,
    recover_unassigned_orders,
    release_counter_if_idle,
    utc_now_naive,
)
from app.services.payment_events import broadcast_reassignment_events
from app.services.queue_service import queue_service
from app.services.websocket_manager import ws_manager

router = APIRouter(
    prefix="/staff",
    tags=["Staff Counter Terminal"],
    dependencies=[Depends(require_staff)]
)


@router.get("/dashboard")
async def get_staff_dashboard(
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Staff dashboard: operational metrics and active queue strictly scoped
    to the authenticated staff member's assigned checkout register.
    """
    eff_counter = await validate_counter_access(current_user, db=db)

    # Counter details
    stmt = select(Counter).where(Counter.counter_number == eff_counter)
    res = await db.execute(stmt)
    counter = res.scalars().first()
    if not counter:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Assigned counter '{eff_counter}' not found in store database."
        )

    # Active queue & waiting customers
    cust_count, items_count, wait_sec = await queue_service.get_counter_load(db, counter)

    # Orders awaiting cashier reverification at this counter
    pending_stmt = select(func.count(Order.id)).where(
        Order.assigned_counter_number == eff_counter,
        Order.is_verified_by_cashier == False,
        Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
        Order.verification_status != "CANCELLED"
    )
    pending_count = (await db.execute(pending_stmt)).scalar() or 0

    # Orders verified today at this counter
    verified_stmt = select(func.count(Order.id)).where(
        Order.assigned_counter_number == eff_counter,
        Order.is_verified_by_cashier == True
    )
    verified_count = (await db.execute(verified_stmt)).scalar() or 0

    # Today's revenue for this counter
    rev_stmt = select(func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)).where(
        Order.assigned_counter_number == eff_counter,
        Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
        Order.verification_status != "CANCELLED"
    )
    counter_revenue = (await db.execute(rev_stmt)).scalar() or 0

    # Recent transactions for this counter
    recent_transactions = await admin_service.get_transactions(
        db=db,
        counter_number=eff_counter,
        limit=10
    )

    return {
        "counter_number": counter.counter_number,
        "counter_name": counter.name,
        "is_active": counter.is_active,
        "operational_status": counter.operational_status,
        "max_active_orders": counter.max_active_orders,
        "is_express": counter.is_express,
        "staff_username": current_user.username,
        "staff_display_name": current_user.display_name,
        "availability_status": current_user.availability_status,
        "pending_verifications_count": int(pending_count),
        "verified_today_count": int(verified_count),
        "active_queue_length": int(cust_count),
        "estimated_wait_seconds": int(wait_sec),
        "counter_revenue": round_money(counter_revenue),
        "recent_transactions": recent_transactions
    }


@router.get("/queue", response_model=List[QueueOrderEntry])
async def get_staff_queue(
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Persistent DB queue for the authenticated staff member's assigned counter."""
    eff_counter = await validate_counter_access(current_user, db=db)
    return await build_queue_entries(db, counter_number=eff_counter)


@router.patch("/availability")
async def update_staff_availability(
    payload: StaffAvailabilityUpdateRequest,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Updates authenticated staff member's operational availability and triggers recovery if AVAILABLE."""
    eff_counter = await validate_counter_access(current_user, db=db)
    old_status = current_user.availability_status
    current_user.availability_status = payload.availability_status
    current_user.last_seen_at = utc_now_naive()
    if old_status != payload.availability_status:
        record_staff_audit(
            db,
            action="STAFF_AVAILABILITY_CHANGED",
            actor_username=current_user.username,
            actor_user_id=current_user.id,
            counter_number=eff_counter,
            reason=f"{old_status} -> {payload.availability_status}",
        )
    await db.flush()

    recovered = []
    if payload.availability_status == "AVAILABLE":
        recovered = await recover_unassigned_orders(db)

    await db.commit()
    await ws_manager.broadcast_to_channel(
        "admin",
        WebSocketMessage(
            event="STAFF_AVAILABILITY_CHANGED",
            counter_number=eff_counter,
            data={
                "user_id": current_user.id,
                "username": current_user.username,
                "counter_number": eff_counter,
                "availability_status": current_user.availability_status,
            },
        ),
    )
    await ws_manager.broadcast_to_channel(
        f"counter:{eff_counter}",
        WebSocketMessage(
            event="STAFF_AVAILABILITY_CHANGED",
            counter_number=eff_counter,
            data={
                "username": current_user.username,
                "availability_status": current_user.availability_status,
            },
        ),
    )
    for ord_obj, new_counter in recovered:
        await broadcast_reassignment_events(
            ord_obj, None, new_counter.counter_number, "Staff became available", action="AUTO_ASSIGNED"
        )
    return {
        "username": current_user.username,
        "counter_number": eff_counter,
        "availability_status": current_user.availability_status,
        "recovered_orders": [o.order_number for o, _ in recovered],
    }


@router.post("/heartbeat")
async def staff_heartbeat(
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Updates staff last_seen_at heartbeat timestamp."""
    current_user.last_seen_at = utc_now_naive()
    await db.commit()
    return {
        "username": current_user.username,
        "availability_status": current_user.availability_status,
        "last_seen_at": current_user.last_seen_at.isoformat(),
    }


@router.post("/orders/{order_number}/accept")
async def staff_accept_order(
    order_number: str,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Accepts an assigned paid order at the authenticated staff member's counter."""
    eff_counter = await validate_counter_access(current_user, db=db)
    order = (await db.execute(select(Order).where(Order.order_number == order_number))).scalars().first()
    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    if order.assigned_counter_number != eff_counter:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Order #{order_number} is assigned to Counter {order.assigned_counter_number}, not Counter {eff_counter}.",
        )
    try:
        await orch_accept_order(db, order, current_user)
    except ValueError as e:
        err = str(e)
        code = status.HTTP_409_CONFLICT if "already accepted" in err.lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=err)
    await db.commit()
    await db.refresh(order)

    await ws_manager.broadcast_order_event(
        order_number=order.order_number,
        counter_number=eff_counter,
        message=WebSocketMessage(
            event="ORDER_ACCEPTED",
            counter_number=eff_counter,
            data={
                "order_number": order.order_number,
                "counter_number": eff_counter,
                "accepted_by": current_user.username,
                "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
            },
        ),
    )
    return {
        "order_number": order.order_number,
        "assigned_counter_number": eff_counter,
        "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
        "availability_status": current_user.availability_status,
    }


@router.get("/orders/active", response_model=List[AdminOrderVerificationDetail])
async def get_staff_active_orders(
    limit: int = Query(10, ge=1, le=50),
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Lists incoming customer orders awaiting physical cart verification
    strictly at the authenticated staff member's assigned counter.
    """
    eff_counter = await validate_counter_access(current_user, db=db)

    stmt = (
        select(Order)
        .where(
            Order.assigned_counter_number == eff_counter,
            Order.is_verified_by_cashier == False,
            Order.verification_status != "CANCELLED",
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES)
        )
        .order_by(Order.created_at.desc())
        .limit(limit)
    )
    res = await db.execute(stmt)
    orders = res.scalars().all()
    return await admin_service.build_order_details_batch(db, list(orders))


@router.get("/transactions", response_model=List[AdminTransactionSummary])
async def list_staff_transactions(
    status: Optional[str] = Query(None, description="Filter by status (VERIFIED, PENDING, FLAGGED)"),
    search: Optional[str] = Query(None, description="Search by Order # or Customer"),
    date: Optional[str] = Query(None, description="Filter by date ('today' or 'YYYY-MM-DD')"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Returns transaction audit ledger strictly for the staff member's assigned counter.
    Server-side filtering guarantees staff cannot view other counters' records.
    """
    eff_counter = await validate_counter_access(current_user, db=db)

    return await admin_service.get_transactions(
        db=db,
        counter_number=eff_counter,
        status_filter=status,
        search=search,
        date_filter=date,
        limit=limit,
        skip=skip
    )


@router.post("/verify/lookup", response_model=AdminOrderVerificationDetail)
async def staff_lookup_order(
    payload: AdminLookupRequest,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Look up customer order by QR payload or Order Number for cashier reverification.
    Enforces that order is assigned to the authenticated cashier's counter.
    """
    eff_counter = await validate_counter_access(current_user, payload.counter_number, db=db)
    try:
        detail = await admin_service.lookup_order(
            db=db,
            token_or_number=payload.token_or_order_number,
            counter_number=eff_counter,
            actor_username=current_user.username,
            actor_user_id=current_user.id,
            is_admin_override=is_store_admin(current_user),
        )
    except ValueError as e:
        err = str(e)
        code = status.HTTP_409_CONFLICT if "already accepted" in err.lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=err)

    if not detail:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Order '{payload.token_or_order_number}' not found."
        )
    return detail


@router.post("/verify/scan", response_model=AdminScanItemResponse)
async def staff_scan_physical_item(
    payload: AdminScanItemRequest,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Cashier physically scans an item barcode from customer basket.
    Validates against paid cart items and updates verification progress.
    """
    eff_counter = await validate_counter_access(current_user, payload.counter_number, db=db)
    try:
        (
            status_code,
            msg,
            prod_name,
            expected,
            scanned,
            is_all_matched,
            order_detail
        ) = await admin_service.scan_physical_item(
            db=db,
            order_number=payload.order_number,
            scanned_barcode=payload.scanned_barcode,
            counter_number=eff_counter,
            actor_username=current_user.username,
            actor_user_id=current_user.id,
            is_admin_override=is_store_admin(current_user),
        )
        return AdminScanItemResponse(
            status=status_code,
            scanned_barcode=payload.scanned_barcode,
            product_name=prod_name,
            expected_qty=expected,
            scanned_qty=scanned,
            message=msg,
            is_all_matched=is_all_matched,
            order=order_detail
        )
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        if "already accepted" in err.lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.post("/verify/complete", response_model=AdminOrderVerificationDetail)
async def staff_complete_verification(
    payload: AdminCompleteVerificationRequest,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Cashier finalizes verification and clears customer for exit.
    Records authenticated staff identity and completion timestamp.
    """
    eff_counter = await validate_counter_access(current_user, payload.counter_number, db=db)
    try:
        detail = await admin_service.complete_verification(
            db=db,
            order_number=payload.order_number,
            counter_number=eff_counter,
            duration_seconds=payload.duration_seconds,
            actor_username=current_user.username,
            actor_user_id=current_user.id,
            is_admin_override=is_store_admin(current_user),
        )
        recovered = await recover_unassigned_orders(db)
        if recovered:
            await db.commit()
            for ord_obj, new_counter in recovered:
                await broadcast_reassignment_events(
                    ord_obj, None, new_counter.counter_number, "Counter became free", action="AUTO_ASSIGNED"
                )
        return detail
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        if "already been verified" in err.lower() or "already accepted" in err.lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.post("/verify/reset", response_model=AdminOrderVerificationDetail)
async def staff_reset_verification(
    order_number: str = Query(..., description="Order number to reset"),
    counter_number: Optional[str] = Query(None, description="Counter number"),
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Resets item verification progress for re-scan workflow."""
    eff_counter = await validate_counter_access(current_user, counter_number, db=db)
    try:
        return await admin_service.reset_verification(
            db=db,
            order_number=order_number,
            counter_number=eff_counter,
            actor_username=current_user.username,
            actor_user_id=current_user.id,
        )
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.post("/verify/discrepancy-action", response_model=AdminOrderVerificationDetail)
async def staff_discrepancy_action(
    payload: AdminDiscrepancyActionRequest,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Handles auditable discrepancy actions on unexpected/flagged items in customer basket."""
    eff_counter = await validate_counter_access(current_user, payload.counter_number, db=db)
    try:
        return await admin_service.apply_discrepancy_action(
            db=db,
            order_number=payload.order_number,
            scanned_barcode=payload.scanned_barcode,
            action=payload.action,
            counter_number=eff_counter,
            actor_user=current_user,
            notes=payload.notes,
        )
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.get("/orders/{order_number}/discrepancies")
async def get_staff_order_discrepancies(
    order_number: str,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Returns audit/discrepancy entries strictly for an order at the staff member's counter."""
    from app.models.staff_audit_log import StaffAuditLog
    eff_counter = await validate_counter_access(current_user, db=db)
    order = (await db.execute(select(Order).where(Order.order_number == order_number))).scalars().first()
    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    if order.assigned_counter_number != eff_counter:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied for another counter's order.")
    rows = list(
        (
            await db.execute(
                select(StaffAuditLog)
                .where(StaffAuditLog.order_id == order.id)
                .order_by(StaffAuditLog.created_at.desc(), StaffAuditLog.id.desc())
            )
        ).scalars().all()
    )
    return [
        {
            "id": r.id,
            "action": r.action,
            "actor_username": r.actor_username,
            "barcode": r.barcode,
            "product_name": r.product_name,
            "expected_qty": r.expected_qty,
            "actual_qty": r.actual_qty,
            "status": r.status,
            "resolution_action": r.resolution_action,
            "resolved_by_username": r.resolved_by_username,
            "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
            "reason": r.reason,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.get("/metrics")
async def get_staff_own_metrics(
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Real operational metrics strictly from stored records for this staff member's counter."""
    from app.models.staff_audit_log import StaffAuditLog
    eff_counter = await validate_counter_access(current_user, db=db)
    counter = (await db.execute(select(Counter).where(Counter.counter_number == eff_counter))).scalars().first()
    accepted_cnt = (
        await db.execute(
            select(func.count(StaffAuditLog.id)).where(
                StaffAuditLog.counter_number == eff_counter,
                StaffAuditLog.action == "ORDER_ACCEPTED",
            )
        )
    ).scalar() or 0
    disc_cnt = (
        await db.execute(
            select(func.count(StaffAuditLog.id)).where(
                StaffAuditLog.counter_number == eff_counter,
                StaffAuditLog.action == "DISCREPANCY_DETECTED",
            )
        )
    ).scalar() or 0
    completed_orders = list(
        (
            await db.execute(
                select(Order).where(
                    Order.assigned_counter_number == eff_counter,
                    Order.is_verified_by_cashier == True,
                )
            )
        ).scalars().all()
    )
    flagged_cnt = (
        await db.execute(
            select(func.count(Order.id)).where(
                Order.assigned_counter_number == eff_counter,
                Order.verification_status == "FLAGGED",
            )
        )
    ).scalar() or 0
    active_wl = (
        await db.execute(
            select(func.count(Order.id)).where(
                Order.assigned_counter_number == eff_counter,
                Order.is_verified_by_cashier == False,
                Order.verification_status != "CANCELLED",
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            )
        )
    ).scalar() or 0
    durations = [o.verification_duration_seconds for o in completed_orders if o.verification_duration_seconds is not None]
    waits = []
    for o in completed_orders:
        a = _to_naive_utc(o.assigned_at)
        b = _to_naive_utc(o.accepted_at or o.verification_started_at)
        if a and b and b >= a:
            waits.append((b - a).total_seconds())
    return {
        "counter_number": eff_counter,
        "availability_status": current_user.availability_status,
        "operational_status": counter.operational_status if counter else "OFFLINE",
        "orders_accepted": int(accepted_cnt),
        "orders_completed": len(completed_orders),
        "avg_verification_seconds": round(sum(durations) / len(durations), 1) if durations else None,
        "avg_queue_wait_seconds": round(sum(waits) / len(waits), 1) if waits else None,
        "flagged_orders": int(flagged_cnt),
        "discrepancy_count": int(disc_cnt),
        "current_workload": int(active_wl),
    }


@router.get("/orders/{order_number}", response_model=AdminOrderVerificationDetail)
async def get_staff_order_detail(
    order_number: str,
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """
    Retrieve order verification detail and receipt breakdown strictly for the staff counter.
    """
    eff_counter = await validate_counter_access(current_user, db=db)
    try:
        detail = await admin_service.lookup_order(
            db=db,
            token_or_number=order_number,
            counter_number=eff_counter,
            start_verification=False,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    if not detail:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Order '{order_number}' not found."
        )
    return detail


@router.post("/change-pin")
async def staff_change_pin(
    payload: ChangePinRequest,
    authorization: Optional[str] = Header(default=None),
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db)
):
    """Secure PIN change for authenticated staff member."""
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

