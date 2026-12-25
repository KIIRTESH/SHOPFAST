from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.assignment_log import OrderAssignmentLog
from app.models.staff_audit_log import StaffAuditLog
from app.models.counter import COUNTER_ELIGIBLE_STATUSES, Counter
from app.models.order import Order
from app.models.payment import (
    PAYMENT_STATUS_FAILED,
    PAYMENT_STATUS_PENDING,
    REFUNDED_PAYMENT_STATUSES,
    SETTLED_PAYMENT_STATUSES,
)
from app.models.product import Product
from app.models.user import STAFF_ELIGIBLE_AVAILABILITY, User

COUNTER_ASSIGN_ADVISORY_LOCK_ID = 73019421


def utc_now_naive() -> datetime:
    """UTC timestamp without tzinfo so comparisons and writes work on SQLite and PostgreSQL TIMESTAMP."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def calculate_order_complexity(items_or_units: Any) -> Tuple[int, float]:
    """Return (total_units, estimated_verification_effort_seconds)."""
    if isinstance(items_or_units, int):
        total_units = max(0, items_or_units)
    else:
        total_units = sum(int(getattr(i, "quantity", i.get("quantity", 0) if isinstance(i, dict) else 0)) for i in items_or_units)
    effort_sec = round(total_units * settings.BASE_ITEM_SCAN_SECONDS + 10.0, 2)
    return total_units, effort_sec


def _is_counter_staff_available(counter_staff: List[User], now: datetime) -> bool:
    if not counter_staff:
        return not settings.REQUIRE_EXPLICIT_STAFF_HEARTBEAT
    active_staff = [u for u in counter_staff if u.is_active]
    if not active_staff:
        return False
    timeout = timedelta(seconds=settings.STAFF_HEARTBEAT_TIMEOUT_SECONDS)
    for member in active_staff:
        if member.availability_status not in STAFF_ELIGIBLE_AVAILABILITY:
            continue
        if settings.REQUIRE_EXPLICIT_STAFF_HEARTBEAT:
            seen = _to_naive_utc(member.last_seen_at)
            if seen is None or (now - seen) > timeout:
                continue
        return True
    return False


async def get_counter_workload(db: AsyncSession, counter: Counter) -> Dict[str, Any]:
    """Compute authoritative counter workload using settled, active, non-cancelled orders only."""
    stmt = select(Order).where(
        Order.assigned_counter_number == counter.counter_number,
        Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
        Order.is_verified_by_cashier == False,
        Order.verification_status.notin_(["CANCELLED", "CLEARED"]),
    )
    active_orders = list((await db.execute(stmt)).scalars().all())
    speed = max(0.5, float(counter.avg_scan_speed_factor or 1.0))

    waiting = 0
    in_progress = 0
    flagged = 0
    active_items = 0
    effort_sec = 0.0
    for ord_obj in active_orders:
        units = sum(i.quantity for i in ord_obj.items) if ord_obj.items else 0
        active_items += units
        _, ord_effort = calculate_order_complexity(units)
        effort_sec += ord_effort / speed
        if ord_obj.verification_status == "IN_PROGRESS":
            in_progress += 1
        elif ord_obj.verification_status == "FLAGGED":
            flagged += 1
        else:
            waiting += 1

    return {
        "active_orders_count": len(active_orders),
        "waiting_orders_count": waiting,
        "in_progress_orders_count": in_progress,
        "flagged_orders_count": flagged,
        "active_items_count": active_items,
        "estimated_effort_seconds": round(effort_sec, 2),
        "capacity": counter.max_active_orders,
        "active_order_numbers": [o.order_number for o in active_orders],
    }


def calculate_counter_score(
    counter: Counter,
    workload: Dict[str, Any],
    order_effort: float,
    total_units: int,
) -> float:
    """Deterministic scoring formula (lowest score wins):
    score = active_effort_sec + incoming_effort_sec/speed + capacity_penalty + express_adjustment
    """
    speed = max(0.5, float(counter.avg_scan_speed_factor or 1.0))
    adjusted_incoming = order_effort / speed
    capacity_penalty = 50.0 if workload["active_orders_count"] >= max(1, counter.max_active_orders - 1) else 0.0
    express_adjustment = -5.0 if (counter.is_express and total_units <= settings.EXPRESS_LANE_MAX_ITEMS) else 0.0
    return round(workload["estimated_effort_seconds"] + adjusted_incoming + capacity_penalty + express_adjustment, 2)


async def get_eligible_counters(
    db: AsyncSession,
    total_units: int,
    exclude_counter_number: Optional[str] = None,
) -> List[Tuple[Counter, Dict[str, Any], float]]:
    """Return eligible (counter, workload, score) tuples sorted deterministically best-first."""
    now = utc_now_naive()
    counters = list(
        (await db.execute(
            select(Counter)
            .where(
                Counter.is_active == True,
                Counter.operational_status.in_(COUNTER_ELIGIBLE_STATUSES),
            )
            .order_by(Counter.counter_number)
        )).scalars().all()
    )
    if not counters:
        return []

    staff_rows = list(
        (await db.execute(select(User).where(User.role.in_(["admin", "staff"])))).scalars().all()
    )
    staff_by_counter: Dict[str, List[User]] = {}
    for member in staff_rows:
        if member.counter_number:
            staff_by_counter.setdefault(member.counter_number, []).append(member)

    _, order_effort = calculate_order_complexity(total_units)
    eligible: List[Tuple[Counter, Dict[str, Any], float]] = []
    for counter in counters:
        if exclude_counter_number and counter.counter_number == exclude_counter_number:
            continue
        if counter.is_express and total_units > settings.EXPRESS_LANE_MAX_ITEMS:
            continue
        if not _is_counter_staff_available(staff_by_counter.get(counter.counter_number, []), now):
            continue
        wl = await get_counter_workload(db, counter)
        if wl["active_orders_count"] >= max(1, counter.max_active_orders):
            continue
        score = calculate_counter_score(counter, wl, order_effort, total_units)
        eligible.append((counter, wl, score))

    eligible.sort(key=lambda item: (item[2], item[1]["active_orders_count"], item[0].counter_number))
    return eligible


async def select_best_counter(
    db: AsyncSession,
    total_units: int,
    exclude_counter_number: Optional[str] = None,
) -> Optional[Tuple[Counter, Dict[str, Any], float]]:
    if "postgres" in db.get_bind().dialect.name.lower():
        await db.execute(text(f"SELECT pg_advisory_xact_lock({COUNTER_ASSIGN_ADVISORY_LOCK_ID})"))
    eligible = await get_eligible_counters(db, total_units, exclude_counter_number=exclude_counter_number)
    return eligible[0] if eligible else None


def record_assignment_log(
    db: AsyncSession,
    order: Order,
    from_counter: Optional[str],
    to_counter: Optional[str],
    action: str,
    reason: str,
    performed_by: Optional[User] = None,
) -> OrderAssignmentLog:
    entry = OrderAssignmentLog(
        order_id=order.id,
        order_number=order.order_number,
        from_counter_number=from_counter,
        to_counter_number=to_counter,
        action=action,
        reason=reason,
        performed_by_user_id=performed_by.id if performed_by else None,
        performed_by_username=performed_by.username if performed_by else "system",
    )
    db.add(entry)
    return entry


async def assign_order_auto(
    db: AsyncSession,
    order: Order,
    total_units: Optional[int] = None,
    action: str = "AUTO_ASSIGNED",
    reason_prefix: str = "Deterministic lowest workload score",
    exclude_counter_number: Optional[str] = None,
) -> Optional[Counter]:
    """Assign an order to the best eligible counter inside the caller's transaction."""
    units = total_units if total_units is not None else sum(i.quantity for i in order.items)
    prev_counter = order.assigned_counter_number if order.assigned_counter_number not in (None, "", "UNASSIGNED") else None
    pick = await select_best_counter(db, units, exclude_counter_number=exclude_counter_number)
    now = utc_now_naive()

    if not pick:
        order.counter_id = None
        order.assigned_counter_number = "UNASSIGNED"
        order.assigned_at = None
        order.assignment_reason = "No eligible active counter available"
        record_assignment_log(
            db, order, prev_counter, "UNASSIGNED", "UNASSIGNED",
            "No eligible active counter with staff coverage and capacity available",
        )
        return None

    counter, wl, score = pick
    reason = f"{reason_prefix} (score={score}, active={wl['active_orders_count']}/{wl['capacity']})"
    order.counter_id = counter.id
    order.assigned_counter_number = counter.counter_number
    order.assigned_at = now
    order.accepted_at = None
    order.assignment_reason = reason[:255]
    counter.last_activity_at = now
    record_assignment_log(db, order, prev_counter, counter.counter_number, action, reason)
    return counter


async def reassign_order(
    db: AsyncSession,
    order: Order,
    target_counter_number: str,
    performed_by: User,
    reason: str,
    manual_action: str = "REASSIGNED",
) -> Tuple[Optional[str], Counter]:
    """Safely assign or reassign an eligible paid order to a specific eligible counter."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("A reason is required for manual counter assignment or reassignment.")
    if order.payment_status not in SETTLED_PAYMENT_STATUSES:
        raise ValueError("Only paid orders can be assigned or reassigned.")
    if order.is_verified_by_cashier or order.verification_status in ("CLEARED", "CANCELLED"):
        raise ValueError(f"Order #{order.order_number} cannot be reassigned in status '{order.verification_status}'.")
    if order.payment_status in REFUNDED_PAYMENT_STATUSES:
        raise ValueError(f"Refunded order #{order.order_number} cannot be reassigned.")

    counter = (
        await db.execute(select(Counter).where(Counter.counter_number == target_counter_number))
    ).scalars().first()
    if not counter:
        raise ValueError(f"Counter '{target_counter_number}' not found.")
    if not counter.is_active or counter.operational_status not in COUNTER_ELIGIBLE_STATUSES:
        raise ValueError(f"Counter {target_counter_number} is {counter.operational_status} and cannot receive orders.")

    wl = await get_counter_workload(db, counter)
    prev_counter = order.assigned_counter_number if order.assigned_counter_number not in (None, "", "UNASSIGNED") else None
    if prev_counter == counter.counter_number:
        raise ValueError(f"Order #{order.order_number} is already assigned to Counter {counter.counter_number}.")
    if wl["active_orders_count"] >= max(1, counter.max_active_orders):
        raise ValueError(f"Counter {counter.counter_number} is at capacity ({wl['active_orders_count']}/{wl['capacity']}).")

    now = utc_now_naive()
    order.counter_id = counter.id
    order.assigned_counter_number = counter.counter_number
    order.assigned_at = now
    order.accepted_at = None
    order.accepted_by_username = None
    order.verification_started_at = None
    if order.verification_status == "IN_PROGRESS":
        order.verification_status = "PENDING"
    order.assignment_reason = clean_reason[:255]
    counter.last_activity_at = now

    record_assignment_log(
        db, order, prev_counter, counter.counter_number, manual_action, clean_reason, performed_by=performed_by
    )
    return prev_counter, counter


def record_staff_audit(
    db: AsyncSession,
    *,
    action: str,
    actor_username: str,
    actor_user_id: Optional[int] = None,
    order: Optional[Order] = None,
    order_number: Optional[str] = None,
    counter_number: Optional[str] = None,
    barcode: Optional[str] = None,
    product_name: Optional[str] = None,
    expected_qty: Optional[int] = None,
    actual_qty: Optional[int] = None,
    status_val: Optional[str] = None,
    resolution_action: Optional[str] = None,
    resolved_by_username: Optional[str] = None,
    resolved_at: Optional[datetime] = None,
    reason: Optional[str] = None,
    details: Optional[str] = None,
) -> StaffAuditLog:
    row = StaffAuditLog(
        order_id=order.id if order else None,
        order_number=order.order_number if order else order_number,
        counter_number=counter_number or (order.assigned_counter_number if order else None),
        actor_user_id=actor_user_id,
        actor_username=actor_username,
        action=action,
        barcode=barcode,
        product_name=product_name,
        expected_qty=expected_qty,
        actual_qty=actual_qty,
        status=status_val,
        resolution_action=resolution_action,
        resolved_by_username=resolved_by_username,
        resolved_at=resolved_at,
        reason=(reason[:255] if reason else None),
        details=details,
        created_at=utc_now_naive(),
    )
    db.add(row)
    return row


async def accept_order(db: AsyncSession, order: Order, staff_user: User) -> Order:
    """Marks an assigned paid order as accepted (idempotent for same staff; blocks silent takeover)."""
    if order.payment_status not in SETTLED_PAYMENT_STATUSES:
        raise ValueError("Unpaid orders cannot be accepted.")
    if order.is_verified_by_cashier or order.verification_status in ("CLEARED", "CANCELLED"):
        raise ValueError(f"Order #{order.order_number} cannot be accepted in status '{order.verification_status}'.")
    if order.accepted_by_username and order.accepted_by_username != staff_user.username:
        raise ValueError(f"Order #{order.order_number} is already accepted by {order.accepted_by_username}.")

    now = utc_now_naive()
    first_accept = order.accepted_at is None
    if first_accept:
        order.accepted_at = now
        order.accepted_by_username = staff_user.username
        record_staff_audit(
            db,
            action="ORDER_ACCEPTED",
            actor_username=staff_user.username,
            actor_user_id=staff_user.id,
            order=order,
            counter_number=order.assigned_counter_number,
            reason=f"Accepted by {staff_user.username}",
        )
    elif not order.accepted_by_username:
        order.accepted_by_username = staff_user.username

    staff_user.last_seen_at = now
    if staff_user.availability_status == "AVAILABLE":
        staff_user.availability_status = "BUSY"
    counter = (
        await db.execute(select(Counter).where(Counter.counter_number == order.assigned_counter_number))
    ).scalars().first()
    if counter:
        counter.last_activity_at = now
        if counter.operational_status == "ACTIVE":
            counter.operational_status = "BUSY"
    return order


async def release_counter_if_idle(db: AsyncSession, counter_number: Optional[str]) -> None:
    """Moves counter from BUSY -> ACTIVE and staff BUSY -> AVAILABLE when no IN_PROGRESS orders remain."""
    if not counter_number or counter_number == "UNASSIGNED":
        return
    in_prog_cnt = (
        await db.execute(
            select(func.count(Order.id)).where(
                Order.assigned_counter_number == counter_number,
                Order.is_verified_by_cashier == False,
                Order.verification_status == "IN_PROGRESS",
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            )
        )
    ).scalar() or 0
    if in_prog_cnt == 0:
        counter = (
            await db.execute(select(Counter).where(Counter.counter_number == counter_number))
        ).scalars().first()
        if counter and counter.is_active and counter.operational_status == "BUSY":
            counter.operational_status = "ACTIVE"
        staff_rows = (
            await db.execute(
                select(User).where(
                    User.counter_number == counter_number,
                    User.role.in_(["admin", "staff"]),
                    User.availability_status == "BUSY",
                )
            )
        ).scalars().all()
        for member in staff_rows:
            member.availability_status = "AVAILABLE"


async def build_queue_entries(db: AsyncSession, counter_number: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return persistent DB queue entries sorted by aging-fair priority score."""
    now = utc_now_naive()
    stmt = select(Order).where(
        Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
        Order.is_verified_by_cashier == False,
        Order.verification_status != "CANCELLED",
    )
    if counter_number:
        stmt = stmt.where(Order.assigned_counter_number == counter_number)

    orders = list((await db.execute(stmt)).scalars().all())
    entries: List[Dict[str, Any]] = []
    for o in orders:
        units = sum(i.quantity for i in o.items) if o.items else 0
        _, effort_sec = calculate_order_complexity(units)
        ref_time = _to_naive_utc(o.assigned_at or o.created_at) or now
        wait_sec = max(0.0, (now - ref_time).total_seconds())
        wait_min = wait_sec / 60.0
        aging_score = wait_min * settings.QUEUE_AGING_WEIGHT_PER_MIN
        small_bonus = (1.0 / max(1, units)) * settings.QUEUE_SMALL_ORDER_BONUS
        priority_score = round(aging_score + small_bonus, 2)
        reason = (
            f"Waiting {round(wait_min, 1)}m (+{round(aging_score, 1)}) "
            f"+ size bonus (+{round(small_bonus, 1)} for {units} item{'s' if units != 1 else ''})"
        )
        entries.append({
            "order_number": o.order_number,
            "customer_identifier": o.customer_identifier,
            "assigned_counter_number": o.assigned_counter_number or "UNASSIGNED",
            "payment_status": o.payment_status,
            "payment_mode": getattr(o, "payment_mode", "DEMO"),
            "payment_reference": getattr(o, "payment_reference", None),
            "verification_status": o.verification_status,
            "items_count": units,
            "total_amount": o.total_amount,
            "waiting_seconds": int(wait_sec),
            "estimated_effort_seconds": effort_sec,
            "priority_score": priority_score,
            "priority_reason": reason,
            "assigned_at": o.assigned_at,
            "accepted_at": o.accepted_at,
            "assignment_reason": o.assignment_reason,
            "created_at": o.created_at,
        })

    entries.sort(key=lambda e: (-e["priority_score"], _to_naive_utc(e["created_at"]) or now, e["order_number"]))
    for idx, entry in enumerate(entries, start=1):
        entry["queue_position"] = idx
    return entries


async def recover_unassigned_orders(db: AsyncSession) -> List[Tuple[Order, Counter]]:
    """Assign settled UNASSIGNED non-cancelled orders in FIFO order whenever counters become eligible."""
    stmt = (
        select(Order)
        .where(
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED",
            Order.is_verified_by_cashier == False,
            or_(
                Order.assigned_counter_number == "UNASSIGNED",
                Order.assigned_counter_number == "",
                Order.assigned_counter_number.is_(None),
            ),
        )
        .order_by(Order.created_at.asc(), Order.id.asc())
    )
    unassigned = list((await db.execute(stmt)).scalars().all())
    recovered: List[Tuple[Order, Counter]] = []
    for ord_obj in unassigned:
        assigned = await assign_order_auto(
            db, ord_obj, action="AUTO_ASSIGNED", reason_prefix="Recovered unassigned paid order"
        )
        if assigned is not None:
            recovered.append((ord_obj, assigned))
    return recovered


async def recover_stale_orders(db: AsyncSession) -> List[Tuple[Order, Optional[str], Optional[Counter]]]:
    """Reassign unstarted PENDING orders stranded on unavailable counters or past accept timeout.
    Never touches IN_PROGRESS, CLEARED, FLAGGED, or CANCELLED orders.
    """
    now = utc_now_naive()
    cutoff = now - timedelta(seconds=settings.ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS)

    counters = list((await db.execute(select(Counter))).scalars().all())
    counter_map = {c.counter_number: c for c in counters}

    stmt = (
        select(Order)
        .where(
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status == "PENDING",
            Order.is_verified_by_cashier == False,
            Order.accepted_at.is_(None),
            Order.assigned_counter_number.notin_(["", "UNASSIGNED"]),
            Order.assigned_counter_number.is_not(None),
        )
        .order_by(Order.created_at.asc())
    )
    candidates = list((await db.execute(stmt)).scalars().all())
    changes: List[Tuple[Order, Optional[str], Optional[Counter]]] = []
    for ord_obj in candidates:
        old_cn = ord_obj.assigned_counter_number
        old_counter = counter_map.get(old_cn)
        counter_unavailable = (
            old_counter is None
            or not old_counter.is_active
            or old_counter.operational_status not in COUNTER_ELIGIBLE_STATUSES
        )
        assigned_ref = _to_naive_utc(ord_obj.assigned_at or ord_obj.created_at)
        timed_out = assigned_ref is not None and assigned_ref <= cutoff
        if not counter_unavailable and not timed_out:
            continue
        reason = (
            f"Counter {old_cn} unavailable ({old_counter.operational_status if old_counter else 'MISSING'})"
            if counter_unavailable
            else f"Unaccepted order exceeded {settings.ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS}s timeout"
        )
        new_counter = await assign_order_auto(
            db,
            ord_obj,
            action="TIMEOUT_RECOVERED",
            reason_prefix=reason,
            exclude_counter_number=old_cn,
        )
        changes.append((ord_obj, old_cn, new_counter))
    return changes


async def expire_stale_reservations(db: AsyncSession) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Idempotently release stock held by expired unpaid PENDING orders.
    Never expires paid orders and never restores stock twice (guarded by stock_released_at IS NULL).
    """
    now = utc_now_naive()
    stmt = select(Order).where(
        Order.payment_status == PAYMENT_STATUS_PENDING,
        Order.verification_status != "CANCELLED",
        Order.stock_released_at.is_(None),
        Order.reservation_expires_at.is_not(None),
        Order.reservation_expires_at <= now,
    )
    expired_orders = list((await db.execute(stmt)).scalars().all())
    expired_nums: List[str] = []
    stock_updates_map: Dict[str, Dict[str, Any]] = {}

    from app.services.inventory_service import record_stock_movement
    for ord_obj in expired_orders:
        # Atomic claim guarantees stock can never be released twice by concurrent expiry or refund workers
        claimed = (
            await db.execute(
                update(Order)
                .where(
                    Order.id == ord_obj.id,
                    Order.payment_status == PAYMENT_STATUS_PENDING,
                    Order.verification_status != "CANCELLED",
                    Order.stock_released_at.is_(None),
                )
                .values(
                    stock_released_at=now,
                    payment_status=PAYMENT_STATUS_FAILED,
                    verification_status="CANCELLED",
                )
                .returning(Order.id)
            )
        ).scalar_one_or_none()
        if claimed is None:
            continue

        for item in ord_obj.items:
            prev_prod = (
                await db.execute(select(Product).where(Product.barcode == item.product_barcode))
            ).scalars().first()
            prev_qty = int(prev_prod.stock_qty) if prev_prod else 0
            new_qty = (
                await db.execute(
                    update(Product)
                    .where(Product.barcode == item.product_barcode)
                    .values(stock_qty=Product.stock_qty + item.quantity)
                    .returning(Product.stock_qty)
                )
            ).scalar_one_or_none()
            if new_qty is not None:
                record_stock_movement(
                    db,
                    product=prev_prod,
                    barcode=item.product_barcode,
                    product_name=item.product_name,
                    movement_type="RESERVATION_EXPIRED",
                    previous_stock=prev_qty,
                    new_stock=int(new_qty),
                    reason=f"Unpaid reservation expired for #{ord_obj.order_number}",
                    actor_username="system",
                    order_number=ord_obj.order_number,
                )
                init_s = getattr(prev_prod, "initial_stock_qty", 100) or 100 if prev_prod else 100
                stock_updates_map[item.product_barcode] = {
                    "barcode": item.product_barcode,
                    "name": item.product_name,
                    "stock_qty": int(new_qty),
                    "initial_stock_qty": init_s,
                    "stock_change": int(new_qty) - init_s,
                    "price": prev_prod.price if prev_prod else item.unit_price,
                }
        expired_nums.append(ord_obj.order_number)

    return expired_nums, list(stock_updates_map.values())
