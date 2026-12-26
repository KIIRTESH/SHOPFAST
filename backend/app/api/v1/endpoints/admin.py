from typing import List, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status, status as http_status
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, or_, func, delete
from app.db.session import get_db
from app.models.order import Order
from app.models.payment import (
    PAYMENT_MODE_DEMO,
    PAYMENT_STATUS_SIMULATED_REFUNDED,
    PAYMENT_STATUS_SIMULATED_SUCCESS,
    REFUNDED_PAYMENT_STATUSES,
    SETTLED_PAYMENT_STATUSES,
    Payment,
)
from app.models.product import Product
from app.schemas.admin import (
    AdminOrderVerificationDetail,
    AdminLookupRequest,
    AdminScanItemRequest,
    AdminScanItemResponse,
    AdminCompleteVerificationRequest,
    AdminDiscrepancyActionRequest,
    AdminAnalyticsResponse,
    AdminTransactionSummary,
    AdminProductUpdateRequest,
    AdminProductCreateRequest,
    StaffAccountRead,
    StaffCreateRequest,
    StaffUpdateRequest,
    StaffResetPinRequest,
    CounterStatusUpdateRequest,
    CounterMonitorDetail,
)
from app.schemas.product import ProductRead
from app.schemas.orchestration import CounterAssignRequest, OrderAssignmentLogRead, QueueOrderEntry
from app.schemas.ws import WebSocketMessage
from app.models.assignment_log import OrderAssignmentLog
from app.models.counter import COUNTER_ELIGIBLE_STATUSES, COUNTER_OPERATIONAL_STATUSES
from app.models.user import User
from app.services.websocket_manager import ws_manager
from app.services.admin_service import admin_service
from app.services.orchestration_service import (
    build_queue_entries,
    expire_stale_reservations,
    get_counter_workload,
    reassign_order as orch_reassign_order,
    recover_stale_orders,
    recover_unassigned_orders,
    utc_now_naive,
)
from app.services.payment_events import broadcast_reassignment_events
from app.core.auth import (
    require_admin,
    is_store_admin,
    validate_counter_access,
    require_store_admin,
    create_pin_hash,
    extract_bearer_token,
    revoke_other_sessions,
    verify_pin,
)
from decimal import Decimal
from app.core.config import settings
from app.core.money import (
    TAX_MODE_DEMO,
    ZERO_MONEY,
    calc_basket_totals,
    calc_line_total,
    divide_money,
    format_money,
    parse_money,
    quantize_money,
    round_money,
    sum_money,
)
from app.core.rate_limit import check_rate_limits, consume_rate_limits, reset_rate_limit_buckets
from app.schemas.auth import ChangePinRequest

router = APIRouter(
    prefix="/admin",
    tags=["Admin & POS Terminal"],
    dependencies=[Depends(require_admin)]
)


@router.get("/analytics", response_model=AdminAnalyticsResponse)
async def get_admin_analytics(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Retrieve live store operations KPI metrics for the Store Admin dashboard."""
    return await admin_service.get_analytics(db)



@router.post("/verify/lookup", response_model=AdminOrderVerificationDetail)
async def lookup_order_for_verification(
    payload: AdminLookupRequest,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Looks up a customer order by Fast-Pass QR token payload or Order Number.
    Initializes cashier verification session.
    """
    eff_counter = await validate_counter_access(current_admin, payload.counter_number, db=db)
    try:
        detail = await admin_service.lookup_order(
            db=db,
            token_or_number=payload.token_or_order_number,
            counter_number=eff_counter,
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
            is_admin_override=is_store_admin(current_admin),
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

    if not detail:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Order '{payload.token_or_order_number}' not found in FASTSHOP system."
        )
    return detail



@router.post("/verify/scan", response_model=AdminScanItemResponse)
async def scan_physical_item(
    payload: AdminScanItemRequest,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Cashier physically scans an item barcode from customer's shopping basket.
    Validates against paid cart, detects discrepancies, and updates verification progress.
    """
    eff_counter = await validate_counter_access(current_admin, payload.counter_number, db=db)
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
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
            is_admin_override=is_store_admin(current_admin),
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
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.post("/verify/complete", response_model=AdminOrderVerificationDetail)
async def complete_customer_verification(
    payload: AdminCompleteVerificationRequest,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Cashier finalizes clearance, prints/stamps receipt, and releases customer for exit.
    Records verification performance duration and clears transaction.
    """
    eff_counter = await validate_counter_access(current_admin, payload.counter_number, db=db)
    try:
        return await admin_service.complete_verification(
            db=db,
            order_number=payload.order_number,
            counter_number=eff_counter,
            duration_seconds=payload.duration_seconds,
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
            is_admin_override=is_store_admin(current_admin),
        )
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        if "already been verified" in err.lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.post("/verify/reset", response_model=AdminOrderVerificationDetail)
async def reset_verification_session(
    order_number: str = Query(..., description="Order number to reset"),
    counter_number: Optional[str] = Query(None, description="Cashier counter number"),
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Resets verification items for testing or re-scan workflows."""
    eff_counter = await validate_counter_access(current_admin, counter_number, db=db)
    try:
        return await admin_service.reset_verification(
            db=db,
            order_number=order_number,
            counter_number=eff_counter,
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
        )
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.post("/verify/discrepancy-action", response_model=AdminOrderVerificationDetail)
async def handle_discrepancy_action(
    payload: AdminDiscrepancyActionRequest,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Handles cashier action on an unexpected item in basket:
    'REMOVE_AND_CONTINUE': customer removes unpurchased item from bag.
    'SEND_TO_REGULAR_CHECKOUT': transaction flagged and customer redirected to regular register.
    """
    eff_counter = await validate_counter_access(current_admin, payload.counter_number, db=db)
    try:
        return await admin_service.apply_discrepancy_action(
            db=db,
            order_number=payload.order_number,
            scanned_barcode=payload.scanned_barcode,
            action=payload.action,
            counter_number=eff_counter,
            actor_user=current_admin,
            notes=payload.notes,
        )
    except ValueError as e:
        err = str(e)
        if "not found" in err.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err)


@router.get("/orders/active", response_model=List[AdminOrderVerificationDetail])
async def get_active_orders_for_counter(
    counter_number: Optional[str] = Query(None, description="Assigned counter number"),
    limit: int = Query(10, ge=1, le=50),
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Lists current active incoming and processing orders at this counter register."""
    eff_counter = await validate_counter_access(current_admin, counter_number, db=db)
    from app.models.counter import Counter
    c_check = await db.execute(select(Counter).where(Counter.counter_number == eff_counter))
    if not c_check.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Counter '{eff_counter}' does not exist in store system."
        )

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



@router.get("/orders/{order_number}", response_model=AdminOrderVerificationDetail)
async def get_order_verification_detail(
    order_number: str,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Retrieve item-by-item verification breakdown for a specific order (read-only)."""
    detail = await admin_service.lookup_order(
        db=db,
        token_or_number=order_number,
        is_admin_override=is_store_admin(current_admin),
        start_verification=False,
    )
    if not detail:
        raise HTTPException(status_code=404, detail="Order not found.")

    if not is_store_admin(current_admin):
        eff_counter = await validate_counter_access(current_admin, db=db)
        if detail.assigned_counter_number != eff_counter:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Order #{order_number} is assigned to Counter {detail.assigned_counter_number}, not Counter {eff_counter}."
            )

    return detail


@router.get("/transactions", response_model=List[AdminTransactionSummary])
async def list_transactions_ledger(
    counter: Optional[str] = Query(None, description="Filter by counter number"),
    counter_number: Optional[str] = Query(None, description="Filter by counter number alias"),
    status: Optional[str] = Query(None, description="Filter by verification status (VERIFIED, PENDING, FLAGGED)"),
    search: Optional[str] = Query(None, description="Search by Order # or Customer"),
    date: Optional[str] = Query(None, description="Filter by date ('today' or 'YYYY-MM-DD')"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Returns store-wide transaction audit ledger with real-time filters."""
    target_counter = counter or counter_number
    if not is_store_admin(current_admin):
        eff_counter = await validate_counter_access(current_admin, target_counter, db=db)
        target_counter = eff_counter

    return await admin_service.get_transactions(
        db=db,
        counter_number=target_counter,
        status_filter=status,
        search=search,
        date_filter=date,
        limit=limit,
        skip=skip
    )


@router.get("/products/export-csv")
async def export_products_csv(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: export catalog with physical/reserved/available stock (no secrets, formula-safe)."""
    import csv, io
    from fastapi.responses import Response
    from app.services.inventory_service import get_reserved_stock_map

    products = list((await db.execute(select(Product).order_by(Product.id))).scalars().all())
    reserved_map = await get_reserved_stock_map(db, [p.barcode for p in products])

    def _csv_safe(v):
        s = "" if v is None else str(v)
        stripped = s.lstrip()
        if s and (s[0] in ("=", "+", "-", "@", "\t", "\r", "\n") or (stripped and stripped[0] in ("=", "+", "-", "@"))):
            return "'" + s
        return s

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["barcode", "name", "category", "price", "physical_stock", "reserved_stock", "available_stock", "is_active", "icon"])
    for p in products:
        avail = int(p.stock_qty)
        resv = reserved_map.get(p.barcode, 0)
        w.writerow([
            _csv_safe(p.barcode),
            _csv_safe(p.name),
            _csv_safe(p.category),
            format_money(p.price),
            avail + resv,
            resv,
            avail,
            "true" if p.is_active else "false",
            _csv_safe(p.icon),
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="shopfast_products.csv"'},
    )


class ProductCsvImportRequest(BaseModel):
    csv_text: str = Field(..., min_length=1)
    confirm_updates: bool = False


@router.post("/products/import-csv")
async def import_products_csv(
    payload: ProductCsvImportRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: validates all CSV rows strictly before importing; updates require confirm_updates=true."""
    import csv, io, math
    from app.services.inventory_service import record_price_change, record_stock_movement

    reader = csv.DictReader(io.StringIO(payload.csv_text.strip()))
    headers = {(h or "").strip().lower() for h in (reader.fieldnames or [])}
    if not headers or not {"barcode", "name", "price"}.issubset(headers) or not ({"stock_qty", "available_stock"} & headers):
        raise HTTPException(
            status_code=400,
            detail="CSV header must include: barcode, name, price, stock_qty (or available_stock); optional: category, icon, is_active.",
        )

    errors = []
    parsed_rows = []
    seen_barcodes = set()
    for row_idx, raw in enumerate(reader, start=2):
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        bc = norm.get("barcode", "")
        name = norm.get("name", "")
        if not bc or not bc.isalnum():
            errors.append({"row": row_idx, "barcode": bc, "error": "Barcode must be non-empty alphanumeric."})
            continue
        if bc in seen_barcodes:
            errors.append({"row": row_idx, "barcode": bc, "error": "Duplicate barcode inside CSV."})
            continue
        seen_barcodes.add(bc)
        if not name or len(name) < 2:
            errors.append({"row": row_idx, "barcode": bc, "error": "Product name must be at least 2 characters."})
            continue
        try:
            price = parse_money(norm.get("price", ""))
            if price <= ZERO_MONEY:
                raise ValueError()
        except ValueError:
            errors.append({"row": row_idx, "barcode": bc, "error": "Price must be a positive finite number."})
            continue
        try:
            qty_raw = norm["stock_qty"] if "stock_qty" in norm and norm["stock_qty"] != "" else norm.get("available_stock", "")
            if qty_raw == "" or "." in qty_raw:
                raise ValueError()
            qty = int(qty_raw)
            if qty < 0:
                raise ValueError()
        except ValueError:
            errors.append({"row": row_idx, "barcode": bc, "error": "stock_qty must be a non-negative integer."})
            continue
        active_raw = norm.get("is_active", "true").lower()
        is_active = active_raw not in ("false", "0", "no")
        parsed_rows.append({
            "row": row_idx,
            "barcode": bc,
            "name": name,
            "price": price,
            "stock_qty": qty,
            "category": norm.get("category") or "General",
            "icon": norm.get("icon") or "📦",
            "is_active": is_active,
        })

    if not parsed_rows and not errors:
        raise HTTPException(status_code=400, detail="CSV contains no data rows.")
    if errors:
        raise HTTPException(status_code=400, detail={"message": f"CSV validation failed with {len(errors)} error(s). No rows imported.", "errors": errors})

    from app.api.v1.endpoints.orders import get_counter_lock
    is_pg = "postgres" in db.get_bind().dialect.name.lower()
    created_count = 0
    updated_count = 0
    stock_updates = []
    async with get_counter_lock(db):
        exist_stmt = select(Product).where(Product.barcode.in_(list(seen_barcodes))).order_by(Product.barcode)
        if is_pg:
            exist_stmt = exist_stmt.with_for_update()
        existing_map = {
            p.barcode: p
            for p in (await db.execute(exist_stmt)).scalars().all()
        }
        updates_needed = [r["barcode"] for r in parsed_rows if r["barcode"] in existing_map]
        if updates_needed and not payload.confirm_updates:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": f"{len(updates_needed)} barcode(s) already exist. Re-submit with confirm_updates=true to update them.",
                    "existing_barcodes": updates_needed,
                },
            )

        for r in sorted(parsed_rows, key=lambda x: x["barcode"]):
            existing = existing_map.get(r["barcode"])
            if existing:
                prev_stock = int(existing.stock_qty)
                prev_price = quantize_money(existing.price)
                existing.name = r["name"]
                existing.price = r["price"]
                existing.category = r["category"]
                existing.icon = r["icon"]
                existing.is_active = r["is_active"]
                existing.stock_qty = r["stock_qty"]
                if prev_stock != r["stock_qty"]:
                    record_stock_movement(
                        db,
                        product=existing,
                        barcode=existing.barcode,
                        product_name=existing.name,
                        movement_type="CSV_IMPORT",
                        previous_stock=prev_stock,
                        new_stock=r["stock_qty"],
                        reason="CSV import stock update (confirmed)",
                        actor_username=current_admin.username,
                        actor_user_id=current_admin.id,
                    )
                record_price_change(
                    db,
                    product=existing,
                    previous_price=prev_price,
                    new_price=r["price"],
                    reason="CSV import price update (confirmed)",
                    actor_username=current_admin.username,
                    actor_user_id=current_admin.id,
                )
                updated_count += 1
                stock_updates.append({"barcode": existing.barcode, "name": existing.name, "stock_qty": existing.stock_qty, "price": round_money(existing.price)})
            else:
                prod = Product(
                    barcode=r["barcode"],
                    name=r["name"],
                    price=r["price"],
                    stock_qty=r["stock_qty"],
                    initial_stock_qty=r["stock_qty"],
                    category=r["category"],
                    icon=r["icon"],
                    is_active=r["is_active"],
                )
                db.add(prod)
                await db.flush()
                record_stock_movement(
                    db,
                    product=prod,
                    barcode=prod.barcode,
                    product_name=prod.name,
                    movement_type="INITIAL_STOCK",
                    previous_stock=0,
                    new_stock=r["stock_qty"],
                    reason="Initial stock from CSV import",
                    actor_username=current_admin.username,
                    actor_user_id=current_admin.id,
                )
                created_count += 1
                stock_updates.append({"barcode": prod.barcode, "name": prod.name, "stock_qty": prod.stock_qty, "price": round_money(prod.price)})

        await db.commit()
    if stock_updates:
        await ws_manager.broadcast_global(WebSocketMessage(event="STOCK_UPDATED", data={"products": stock_updates}))
    return {"created": created_count, "updated": updated_count, "rejected": 0, "errors": []}


@router.get("/products/inventory-summary")
async def list_products_inventory_summary(
    search: Optional[str] = Query(None),
    low_stock: Optional[bool] = Query(None),
    out_of_stock: Optional[bool] = Query(None),
    reserved_only: Optional[bool] = Query(None),
    threshold: Optional[int] = Query(None, ge=0, le=1000),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: physical, reserved, and available stock view across all products."""
    from app.core.config import settings
    from app.services.inventory_service import get_reserved_stock_map

    low_thr = threshold if threshold is not None else settings.LOW_STOCK_THRESHOLD
    stmt = select(Product).order_by(Product.id)
    if search and search.strip():
        q = f"%{search.strip().lower()}%"
        stmt = stmt.where(or_(Product.name.ilike(q), Product.barcode.ilike(q), Product.category.ilike(q)))
    products = list((await db.execute(stmt)).scalars().all())
    reserved_map = await get_reserved_stock_map(db, [p.barcode for p in products])

    out = []
    for p in products:
        avail = int(p.stock_qty)
        resv = reserved_map.get(p.barcode, 0)
        phys = avail + resv
        if out_of_stock is True and avail > 0:
            continue
        if low_stock is True and avail > low_thr:
            continue
        if reserved_only is True and resv <= 0:
            continue
        out.append({
            "id": p.id,
            "barcode": p.barcode,
            "name": p.name,
            "category": p.category,
            "icon": p.icon,
            "price": round_money(p.price),
            "initial_stock_qty": p.initial_stock_qty,
            "stock_qty": avail,
            "available_stock": avail,
            "reserved_stock": resv,
            "physical_stock": phys,
            "is_active": p.is_active,
            "needs_reconciliation": resv > 0,
            "low_stock_threshold": low_thr,
            "stock_status": (
                "INACTIVE" if not p.is_active
                else ("OUT_OF_STOCK" if avail <= 0 else ("LOW_STOCK" if avail <= low_thr else "IN_STOCK"))
            ),
        })
    return out


@router.get("/products", response_model=List[ProductRead])
async def list_admin_products(
    search: Optional[str] = Query(None, description="Search name, barcode, or category"),
    low_stock: Optional[bool] = Query(None, description="Filter products with stock <= 10"),
    out_of_stock: Optional[bool] = Query(None, description="Filter products with stock == 0"),
    is_active: Optional[bool] = Query(None, description="Filter active/inactive products"),
    skip: int = 0,
    limit: int = 100,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: retrieve catalog with live stock tracking and filters."""
    from app.core.config import settings
    stmt = select(Product)
    if search and search.strip():
        q = f"%{search.strip().lower()}%"
        stmt = stmt.where(or_(Product.name.ilike(q), Product.barcode.ilike(q), Product.category.ilike(q)))
    if out_of_stock is True:
        stmt = stmt.where(Product.stock_qty <= 0)
    elif low_stock is True:
        stmt = stmt.where(Product.stock_qty <= settings.LOW_STOCK_THRESHOLD)
    if is_active is not None:
        stmt = stmt.where(Product.is_active == is_active)
    stmt = stmt.order_by(Product.id).offset(skip).limit(limit)
    res = await db.execute(stmt)
    return res.scalars().all()


@router.post("/products", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_admin_product(
    payload: AdminProductCreateRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: add a new retail item with duplicate barcode detection."""
    clean_barcode = payload.barcode.strip()
    if not clean_barcode:
        raise HTTPException(status_code=400, detail="Barcode cannot be empty.")
    if not clean_barcode.isalnum():
        raise HTTPException(status_code=400, detail="Barcode must be alphanumeric.")

    stmt = select(Product).where(Product.barcode == clean_barcode)
    res = await db.execute(stmt)
    if res.scalars().first():
        raise HTTPException(
            status_code=400,
            detail=f"Product with barcode '{clean_barcode}' already exists. Duplicate barcode detected."
        )

    from app.services.inventory_service import record_stock_movement
    product = Product(
        barcode=clean_barcode,
        name=payload.name.strip(),
        description=payload.description or "",
        price=quantize_money(payload.price),
        stock_qty=payload.stock_qty,
        initial_stock_qty=payload.stock_qty,
        category=payload.category or "General",
        icon=payload.icon or "📦",
        is_active=payload.is_active
    )
    db.add(product)
    await db.flush()
    record_stock_movement(
        db,
        product=product,
        barcode=product.barcode,
        product_name=product.name,
        movement_type="INITIAL_STOCK",
        previous_stock=0,
        new_stock=int(product.stock_qty),
        reason="Initial stock on product creation",
        actor_username=current_admin.username,
        actor_user_id=current_admin.id,
    )
    await db.commit()
    await db.refresh(product)

    await ws_manager.broadcast_global(
        WebSocketMessage(
            event="STOCK_UPDATED",
            data={
                "products": [{
                    "barcode": product.barcode,
                    "name": product.name,
                    "stock_qty": product.stock_qty,
                    "initial_stock_qty": product.initial_stock_qty,
                    "stock_change": 0,
                    "price": round_money(product.price)
                }]
            }
        )
    )
    return product


@router.put("/products/{barcode}", response_model=ProductRead)
@router.patch("/products/{barcode}", response_model=ProductRead)
async def update_admin_product(
    barcode: str,
    payload: AdminProductUpdateRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: update product price, stock quantity, active status, or title."""
    from app.api.v1.endpoints.orders import get_counter_lock
    from app.services.inventory_service import record_price_change, record_stock_movement
    async with get_counter_lock(db):
        stmt = select(Product).where(Product.barcode == barcode)
        if "postgres" in db.get_bind().dialect.name.lower():
            stmt = stmt.with_for_update()
        res = await db.execute(stmt)
        product = res.scalars().first()

        if not product:
            raise HTTPException(status_code=404, detail="Product not found.")

        if payload.name is not None:
            product.name = payload.name
        if payload.price is not None:
            prev_price = quantize_money(product.price)
            new_p = quantize_money(payload.price)
            product.price = new_p
            record_price_change(
                db,
                product=product,
                previous_price=prev_price,
                new_price=new_p,
                reason="Catalog product price edit",
                actor_username=current_admin.username,
                actor_user_id=current_admin.id,
            )
        if payload.stock_qty is not None and payload.stock_qty != product.stock_qty:
            prev_qty = int(product.stock_qty)
            product.stock_qty = payload.stock_qty
            record_stock_movement(
                db,
                product=product,
                barcode=product.barcode,
                product_name=product.name,
                movement_type="MANUAL_INCREASE" if payload.stock_qty > prev_qty else "MANUAL_DECREASE",
                previous_stock=prev_qty,
                new_stock=int(payload.stock_qty),
                reason="Direct catalog stock edit",
                actor_username=current_admin.username,
                actor_user_id=current_admin.id,
            )
        if payload.initial_stock_qty is not None:
            product.initial_stock_qty = payload.initial_stock_qty
        if payload.category is not None:
            product.category = payload.category
        if payload.icon is not None:
            product.icon = payload.icon
        if payload.is_active is not None:
            product.is_active = payload.is_active

        await db.commit()
        await db.refresh(product)

    # Real-time WebSocket broadcast to all admin and customer terminals
    await ws_manager.broadcast_global(
        WebSocketMessage(
            event="STOCK_UPDATED",
            data={
                "products": [{
                    "barcode": product.barcode,
                    "name": product.name,
                    "stock_qty": product.stock_qty,
                    "initial_stock_qty": getattr(product, "initial_stock_qty", 100) or 100,
                    "stock_change": product.stock_qty - (getattr(product, "initial_stock_qty", 100) or 100),
                    "price": round_money(product.price)
                }]
            }
        )
    )

    return product


# =====================================================================
# STAFF MANAGEMENT ENDPOINTS (Store Admin Only)
# =====================================================================

@router.get("/staff", response_model=List[StaffAccountRead])
async def list_staff_accounts(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: view all assigned counter staff accounts."""
    from app.models.session import UserSession
    from datetime import datetime, timezone

    stmt = select(User).where(User.role.in_(["admin", "staff"])).order_by(User.counter_number.asc().nulls_last(), User.id)
    res = await db.execute(stmt)
    staff_users = res.scalars().all()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    sess_stmt = select(UserSession.user_id, func.max(UserSession.created_at)).where(
        UserSession.expires_at > now
    ).group_by(UserSession.user_id)
    sess_res = await db.execute(sess_stmt)
    active_users = dict(sess_res.all())

    results = []
    for u in staff_users:
        results.append(
            StaffAccountRead(
                id=u.id,
                username=u.username,
                display_name=u.display_name,
                role=u.role,
                counter_number=u.counter_number,
                is_active=u.is_active,
                is_online=u.id in active_users,
                last_active=active_users.get(u.id),
                created_at=getattr(u, "created_at", None)
            )
        )
    return results


@router.post("/staff", response_model=StaffAccountRead, status_code=status.HTTP_201_CREATED)
async def create_staff_account(
    payload: StaffCreateRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: provision a new staff account mapped to a counter."""
    uname = payload.username.strip().lower()
    if not uname or len(uname) < 3:
        raise HTTPException(status_code=400, detail="Username must be at least 3 characters.")

    u_chk = await db.execute(select(User).where(User.username == uname))
    if u_chk.scalars().first():
        raise HTTPException(status_code=400, detail=f"Username '{uname}' is already in use.")

    from app.models.counter import Counter
    c_chk = await db.execute(select(Counter).where(Counter.counter_number == payload.counter_number))
    if not c_chk.scalars().first():
        raise HTTPException(status_code=400, detail=f"Counter '{payload.counter_number}' does not exist.")

    pin_hash, pin_salt = create_pin_hash(payload.pin or payload.password)
    new_staff = User(
        username=uname,
        display_name=payload.display_name.strip(),
        pin_hash=pin_hash,
        pin_salt=pin_salt,
        role=payload.role or "staff",
        counter_number=payload.counter_number,
        is_active=payload.is_active if payload.is_active is not None else True
    )
    db.add(new_staff)
    await db.commit()
    await db.refresh(new_staff)

    return StaffAccountRead(
        id=new_staff.id,
        username=new_staff.username,
        display_name=new_staff.display_name,
        role=new_staff.role,
        counter_number=new_staff.counter_number,
        is_active=new_staff.is_active,
        is_online=False,
        last_active=None,
        created_at=getattr(new_staff, "created_at", None)
    )


@router.patch("/staff/{user_id}", response_model=StaffAccountRead)
@router.put("/staff/{user_id}", response_model=StaffAccountRead)
async def update_staff_account(
    user_id: int,
    payload: StaffUpdateRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: update staff member username, display name, password, reassign counter, or activate/deactivate."""
    from app.models.session import UserSession
    from app.models.counter import Counter

    stmt = select(User).where(User.id == user_id, User.role.in_(["admin", "staff"]))
    res = await db.execute(stmt)
    staff = res.scalars().first()
    if not staff:
        raise HTTPException(status_code=404, detail="Staff account not found.")

    # 1. Update display name
    if payload.display_name is not None:
        staff.display_name = payload.display_name.strip()

    # 2. Update username if provided
    if payload.username is not None:
        new_uname = payload.username.strip().lower()
        if len(new_uname) < 3 or len(new_uname) > 32:
            raise HTTPException(status_code=400, detail="Username must be between 3 and 32 characters.")
        if not new_uname.replace("_", "").replace(".", "").isalnum():
            raise HTTPException(status_code=400, detail="Username may only contain letters, numbers, underscores, and dots.")
        if new_uname != staff.username:
            u_chk = await db.execute(select(User).where(User.username == new_uname, User.id != staff.id))
            if u_chk.scalars().first():
                raise HTTPException(status_code=400, detail=f"Username '{new_uname}' is already in use.")
            staff.username = new_uname
            # Invalidate existing sessions on username change
            await db.execute(delete(UserSession).where(UserSession.user_id == staff.id))

    # 3. Update password/PIN if provided
    secret = payload.password or payload.pin
    if secret and str(secret).strip():
        pw_str = str(secret).strip()
        if len(pw_str) < 4:
            raise HTTPException(status_code=400, detail="Password must be at least 4 characters.")
        new_hash, new_salt = create_pin_hash(pw_str)
        staff.pin_hash = new_hash
        staff.pin_salt = new_salt
        # Invalidate existing sessions on password change
        await db.execute(delete(UserSession).where(UserSession.user_id == staff.id))

    # 4. Reassign counter if provided
    if payload.counter_number is not None:
        c_chk = await db.execute(select(Counter).where(Counter.counter_number == payload.counter_number))
        if not c_chk.scalars().first():
            raise HTTPException(status_code=400, detail=f"Counter '{payload.counter_number}' does not exist.")
        staff.counter_number = payload.counter_number

    # 5. Activate / deactivate account
    if payload.is_active is not None:
        staff.is_active = payload.is_active
        if not payload.is_active:
            # Immediate session revocation on deactivation
            await db.execute(delete(UserSession).where(UserSession.user_id == staff.id))

    await db.commit()
    await db.refresh(staff)

    return StaffAccountRead(
        id=staff.id,
        username=staff.username,
        display_name=staff.display_name,
        role=staff.role,
        counter_number=staff.counter_number,
        is_active=staff.is_active,
        is_online=False,
        last_active=None,
        created_at=getattr(staff, "created_at", None)
    )


@router.post("/staff/{user_id}/reset-password")
@router.post("/staff/{user_id}/reset-pin")
async def reset_staff_pin(
    user_id: int,
    payload: StaffResetPinRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: reset staff member password/PIN and immediately invalidate active sessions."""
    from app.models.session import UserSession

    stmt = select(User).where(User.id == user_id, User.role.in_(["admin", "staff"]))
    res = await db.execute(stmt)
    staff = res.scalars().first()
    if not staff:
        raise HTTPException(status_code=404, detail="Staff account not found.")

    secret = payload.new_password or payload.new_pin
    if not secret or len(str(secret).strip()) < 4:
        raise HTTPException(status_code=400, detail="Password must be at least 4 characters.")

    pin_hash, pin_salt = create_pin_hash(str(secret).strip())
    staff.pin_hash = pin_hash
    staff.pin_salt = pin_salt
    await db.execute(delete(UserSession).where(UserSession.user_id == staff.id))
    await db.commit()

    return {"message": f"Password for staff '{staff.username}' has been securely reset."}


# =====================================================================
# COUNTERS MONITORING & CONTROL ENDPOINTS (Store Admin Only)
# =====================================================================

@router.get("/counters", response_model=List[CounterMonitorDetail])
async def list_admin_counters(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: centralized real-time view of all five assigned counters."""
    from app.models.counter import Counter
    from app.services.queue_service import queue_service
    from app.models.session import UserSession
    from datetime import datetime, timezone

    stmt = select(Counter).order_by(Counter.counter_number)
    res = await db.execute(stmt)
    counters = res.scalars().all()

    staff_stmt = select(User).where(User.role.in_(["admin", "staff"]))
    staff_res = await db.execute(staff_stmt)
    staff_by_counter = {s.counter_number: s for s in staff_res.scalars().all() if s.counter_number}

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    sess_stmt = select(UserSession.user_id).where(UserSession.expires_at > now)
    sess_res = await db.execute(sess_stmt)
    online_user_ids = set(sess_res.scalars().all())

    results = []
    for c in counters:
        cust_count, _, _ = await queue_service.get_counter_load(db, c)

        waiting_stmt = select(func.count(Order.id)).where(
            Order.assigned_counter_number == c.counter_number,
            Order.is_verified_by_cashier == False,
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED"
        )
        waiting_count = (await db.execute(waiting_stmt)).scalar() or 0

        verif_stmt = select(func.count(Order.id)).where(
            Order.assigned_counter_number == c.counter_number,
            Order.is_verified_by_cashier == True
        )
        verified_count = (await db.execute(verif_stmt)).scalar() or 0

        rev_stmt = select(func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)).where(
            Order.assigned_counter_number == c.counter_number,
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED"
        )
        rev = (await db.execute(rev_stmt)).scalar() or 0

        wl = await get_counter_workload(db, c)
        assigned_u = staff_by_counter.get(c.counter_number)
        staff_read = None
        if assigned_u:
            staff_read = StaffAccountRead(
                id=assigned_u.id,
                username=assigned_u.username,
                display_name=assigned_u.display_name,
                role=assigned_u.role,
                counter_number=assigned_u.counter_number,
                is_active=assigned_u.is_active,
                is_online=assigned_u.id in online_user_ids,
                availability_status=getattr(assigned_u, "availability_status", "AVAILABLE"),
                last_active=getattr(assigned_u, "last_seen_at", None),
                last_seen_at=getattr(assigned_u, "last_seen_at", None),
                created_at=getattr(assigned_u, "created_at", None)
            )

        results.append(
            CounterMonitorDetail(
                id=c.id,
                counter_number=c.counter_number,
                name=c.name,
                is_active=c.is_active,
                operational_status=getattr(c, "operational_status", "ACTIVE" if c.is_active else "OFFLINE"),
                is_express=c.is_express,
                avg_scan_speed_factor=c.avg_scan_speed_factor,
                max_active_orders=getattr(c, "max_active_orders", 5),
                assigned_staff=staff_read,
                active_queue_length=cust_count,
                waiting_orders_count=wl["waiting_orders_count"],
                in_progress_orders_count=wl["in_progress_orders_count"],
                flagged_orders_count=wl["flagged_orders_count"],
                workload_effort_seconds=wl["estimated_effort_seconds"],
                last_activity_at=getattr(c, "last_activity_at", None),
                verified_today_count=verified_count,
                counter_revenue=round_money(rev)
            )
        )
    return results


@router.patch("/counters/{counter_number}/status")
async def update_counter_status(
    counter_number: str,
    payload: CounterStatusUpdateRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: update counter operational status (ACTIVE/BUSY/PAUSED/OFFLINE/MAINTENANCE) and capacity."""
    from app.models.counter import Counter
    stmt = select(Counter).where(Counter.counter_number == counter_number)
    res = await db.execute(stmt)
    counter = res.scalars().first()
    if not counter:
        raise HTTPException(status_code=404, detail=f"Counter '{counter_number}' not found.")

    capacity_changed = False
    if payload.max_active_orders is not None:
        counter.max_active_orders = payload.max_active_orders
        capacity_changed = True

    if payload.operational_status is not None:
        op_status = payload.operational_status.strip().upper()
        if op_status not in COUNTER_OPERATIONAL_STATUSES:
            raise HTTPException(
                status_code=422,
                detail=f"operational_status must be one of: {', '.join(COUNTER_OPERATIONAL_STATUSES)}",
            )
        counter.operational_status = op_status
        counter.is_active = op_status in COUNTER_ELIGIBLE_STATUSES
    elif payload.is_active is not None:
        counter.is_active = payload.is_active
        counter.operational_status = "ACTIVE" if payload.is_active else "OFFLINE"

    counter.last_activity_at = utc_now_naive()
    # Flush status/capacity changes (autoflush=False) before recovery queries eligible counters.
    await db.flush()
    recovered = []
    stale_changes = []
    if counter.is_active and counter.operational_status in COUNTER_ELIGIBLE_STATUSES:
        recovered = await recover_unassigned_orders(db)
    else:
        stale_changes = await recover_stale_orders(db)

    await db.commit()
    await db.refresh(counter)

    await ws_manager.broadcast_global(
        WebSocketMessage(
            event="COUNTER_STATUS_CHANGED",
            counter_number=counter.counter_number,
            data={
                "counter_number": counter.counter_number,
                "is_active": counter.is_active,
                "operational_status": counter.operational_status,
                "max_active_orders": counter.max_active_orders,
            }
        )
    )
    if capacity_changed:
        await ws_manager.broadcast_to_channel(
            "admin",
            WebSocketMessage(
                event="COUNTER_CAPACITY_CHANGED",
                counter_number=counter.counter_number,
                data={"counter_number": counter.counter_number, "max_active_orders": counter.max_active_orders},
            ),
        )
    for ord_obj, new_counter in recovered:
        await broadcast_reassignment_events(
            ord_obj, None, new_counter.counter_number, f"Counter {counter.counter_number} activated", action="AUTO_ASSIGNED"
        )
    for ord_obj, old_cn, new_counter in stale_changes:
        await broadcast_reassignment_events(
            ord_obj,
            old_cn,
            new_counter.counter_number if new_counter else "UNASSIGNED",
            f"Counter {old_cn} set to {counter.operational_status}",
            action="TIMEOUT_RECOVERED",
        )

    return {
        "counter_number": counter.counter_number,
        "is_active": counter.is_active,
        "operational_status": counter.operational_status,
        "max_active_orders": counter.max_active_orders,
        "recovered_orders": [o.order_number for o, _ in recovered],
        "reassigned_stale_orders": [o.order_number for o, _, _ in stale_changes],
        "message": f"Counter {counter.counter_number} is now {counter.operational_status}.",
    }


@router.get("/orchestration/overview")
async def get_orchestration_overview(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: live orchestration status across counters, staff, and order lifecycle."""
    from app.models.counter import Counter
    counters = list((await db.execute(select(Counter).order_by(Counter.counter_number))).scalars().all())
    staff_rows = list((await db.execute(select(User).where(User.role.in_(["admin", "staff"]), User.is_active == True))).scalars().all())
    queue_entries = await build_queue_entries(db)

    op_counts = {"ACTIVE": 0, "BUSY": 0, "PAUSED": 0, "OFFLINE": 0, "MAINTENANCE": 0}
    for c in counters:
        st = getattr(c, "operational_status", "ACTIVE" if c.is_active else "OFFLINE")
        op_counts[st] = op_counts.get(st, 0) + 1

    avail_staff = sum(1 for u in staff_rows if getattr(u, "availability_status", "AVAILABLE") == "AVAILABLE")
    busy_staff = sum(1 for u in staff_rows if getattr(u, "availability_status", "AVAILABLE") == "BUSY")

    unassigned = [e for e in queue_entries if e["assigned_counter_number"] == "UNASSIGNED"]
    cleared_cnt = (await db.execute(select(func.count(Order.id)).where(Order.verification_status == "CLEARED"))).scalar() or 0

    return {
        "counters": op_counts,
        "staff": {"available": avail_staff, "busy": busy_staff, "total_active": len(staff_rows)},
        "orders": {
            "unassigned": len(unassigned),
            "waiting": sum(1 for e in queue_entries if e["verification_status"] == "PENDING" and e["assigned_counter_number"] != "UNASSIGNED" and not e["accepted_at"]),
            "assigned": sum(1 for e in queue_entries if e["assigned_counter_number"] != "UNASSIGNED"),
            "in_verification": sum(1 for e in queue_entries if e["verification_status"] == "IN_PROGRESS"),
            "flagged": sum(1 for e in queue_entries if e["verification_status"] == "FLAGGED"),
            "cleared": int(cleared_cnt),
        },
        "unassigned_orders": unassigned,
    }


@router.get("/orchestration/queue", response_model=List[QueueOrderEntry])
async def get_admin_orchestration_queue(
    counter_number: Optional[str] = Query(None),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    return await build_queue_entries(db, counter_number=counter_number)


@router.get("/orchestration/unassigned", response_model=List[QueueOrderEntry])
async def get_unassigned_orders(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    entries = await build_queue_entries(db)
    return [e for e in entries if e["assigned_counter_number"] == "UNASSIGNED"]


@router.post("/orders/{order_number}/assign")
@router.post("/orders/{order_number}/reassign")
async def admin_assign_or_reassign_order(
    order_number: str,
    payload: CounterAssignRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: manually assign an unassigned paid order or reassign an active eligible order."""
    from app.api.v1.endpoints.orders import get_counter_lock
    is_pg = "postgres" in db.get_bind().dialect.name.lower()
    async with get_counter_lock(db):
        stmt = select(Order).where(Order.order_number == order_number)
        if is_pg:
            stmt = stmt.with_for_update()
        order = (await db.execute(stmt)).scalars().first()
        if not order:
            raise HTTPException(status_code=404, detail=f"Order #{order_number} not found.")
        manual_action = "MANUAL_ASSIGNED" if not order.assigned_counter_number or order.assigned_counter_number == "UNASSIGNED" else "REASSIGNED"
        try:
            prev_cn, new_counter = await orch_reassign_order(
                db, order, payload.counter_number.strip(), current_admin, payload.reason, manual_action=manual_action
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        await db.commit()
        await db.refresh(order)

    await broadcast_reassignment_events(order, prev_cn, new_counter.counter_number, payload.reason.strip(), action=manual_action)
    return {
        "order_number": order.order_number,
        "from_counter_number": prev_cn,
        "assigned_counter_number": new_counter.counter_number,
        "action": manual_action,
        "reason": payload.reason.strip(),
        "performed_by": current_admin.username,
    }


@router.get("/orders/{order_number}/assignments", response_model=List[OrderAssignmentLogRead])
async def get_order_assignment_history(
    order_number: str,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    stmt = (
        select(OrderAssignmentLog)
        .where(OrderAssignmentLog.order_number == order_number)
        .order_by(OrderAssignmentLog.id.desc())
    )
    return list((await db.execute(stmt)).scalars().all())


@router.post("/orchestration/recover")
async def run_orchestration_recovery(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """Store Admin: run expired reservation release, stale order recovery, and unassigned allocation."""
    from app.api.v1.endpoints.orders import get_counter_lock
    async with get_counter_lock(db):
        expired_nums, stock_updates = await expire_stale_reservations(db)
        stale_changes = await recover_stale_orders(db)
        recovered = await recover_unassigned_orders(db)
        await db.commit()

    if stock_updates:
        await ws_manager.broadcast_global(
            WebSocketMessage(event="STOCK_UPDATED", data={"products": stock_updates})
        )
    for ord_obj, old_cn, new_counter in stale_changes:
        await broadcast_reassignment_events(
            ord_obj,
            old_cn,
            new_counter.counter_number if new_counter else "UNASSIGNED",
            ord_obj.assignment_reason or "Stale order recovery",
            action="TIMEOUT_RECOVERED",
        )
    for ord_obj, new_counter in recovered:
        await broadcast_reassignment_events(
            ord_obj, None, new_counter.counter_number, ord_obj.assignment_reason or "Recovered unassigned order", action="AUTO_ASSIGNED"
        )
    return {
        "expired_reservations": expired_nums,
        "stale_reassigned": [o.order_number for o, _, _ in stale_changes],
        "unassigned_recovered": [o.order_number for o, _ in recovered],
    }



@router.post("/orders/{order_number}/refund", response_model=AdminTransactionSummary)
@router.post("/transactions/{order_number}/refund", response_model=AdminTransactionSummary)
async def refund_transaction(
    order_number: str,
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Cancels/refunds an order transaction and restores physical item stock in real time.
    Atomic inventory restore and WebSocket broadcast to Customer & Admin terminals.
    """
    # Restore inventory stock and mark order refunded under counter/inventory lock
    from app.api.v1.endpoints.orders import get_counter_lock
    from app.services.inventory_service import record_stock_movement
    stock_updates = []
    async with get_counter_lock(db):
        use_for_update = "sqlite" not in db.get_bind().dialect.name.lower()
        stmt = select(Order).where(Order.order_number == order_number)
        if use_for_update:
            stmt = stmt.with_for_update()
        res = await db.execute(stmt)
        order = res.scalars().first()

        if not order:
            raise HTTPException(status_code=404, detail=f"Order #{order_number} not found.")

        if not is_store_admin(current_admin):
            eff_counter = await validate_counter_access(current_admin, db=db)
            if order.assigned_counter_number != eff_counter:
                raise HTTPException(
                    status_code=http_status.HTTP_403_FORBIDDEN,
                    detail=f"Access denied: Counter terminal restricted to Counter {eff_counter}."
                )

        if order.payment_status in REFUNDED_PAYMENT_STATUSES:
            return AdminTransactionSummary(
                order_number=order.order_number,
                customer_identifier=order.customer_identifier,
                total_amount=order.total_amount,
                items_count=sum(itm.quantity for itm in order.items),
                payment_method=order.payment_method,
                payment_status=order.payment_status,
                payment_mode=getattr(order, "payment_mode", None) or PAYMENT_MODE_DEMO,
                payment_reference=getattr(order, "payment_reference", None),
                verification_status=order.verification_status,
                assigned_counter_number=order.assigned_counter_number,
                verification_duration_seconds=order.verification_duration_seconds,
                created_at=order.created_at
            )

        if order.payment_status not in SETTLED_PAYMENT_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot refund order #{order.order_number} with payment status '{order.payment_status}'."
            )

        # Restore inventory stock atomically only if not already released (guards refund + expiry races)
        claimed_release = (
            await db.execute(
                update(Order)
                .where(Order.id == order.id, Order.stock_released_at.is_(None))
                .values(stock_released_at=utc_now_naive())
                .returning(Order.id)
            )
        ).scalar_one_or_none()
        if claimed_release is not None:
            for item in sorted(order.items, key=lambda itm: itm.product_barcode):
                p_stmt = select(Product).where(Product.barcode == item.product_barcode)
                if use_for_update:
                    p_stmt = p_stmt.with_for_update()
                p_res = await db.execute(p_stmt)
                prev_prod = p_res.scalars().first()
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
                        movement_type="REFUND_RESTORED",
                        previous_stock=prev_qty,
                        new_stock=int(new_qty),
                        reason=f"Refunded order #{order.order_number}",
                        actor_username=current_admin.username,
                        actor_user_id=current_admin.id,
                        order_number=order.order_number,
                    )
                    init_s = getattr(prev_prod, "initial_stock_qty", 100) or 100 if prev_prod else 100
                    stock_updates.append({
                        "barcode": item.product_barcode,
                        "name": item.product_name,
                        "stock_qty": int(new_qty),
                        "initial_stock_qty": init_s,
                        "stock_change": int(new_qty) - init_s,
                        "price": round_money(prev_prod.price if prev_prod else item.unit_price),
                    })

        # Track simulated refund on payment record; keep "REFUNDED" on legacy "PAID" orders for compatibility.
        await db.execute(
            update(Payment)
            .where(Payment.order_id == order.id, Payment.payment_status == PAYMENT_STATUS_SIMULATED_SUCCESS)
            .values(payment_status=PAYMENT_STATUS_SIMULATED_REFUNDED)
        )
        new_order_pay_status = (
            PAYMENT_STATUS_SIMULATED_REFUNDED
            if order.payment_status == PAYMENT_STATUS_SIMULATED_SUCCESS
            else "REFUNDED"
        )
        order.payment_status = new_order_pay_status
        order.verification_status = "CANCELLED"
        await db.commit()
        await db.refresh(order)

    # Real-time WebSocket broadcast for inventory restoration and transaction cancellation
    if stock_updates:
        await ws_manager.broadcast_global(
            WebSocketMessage(
                event="STOCK_UPDATED",
                data={"products": stock_updates}
            )
        )

    refund_payload = {
        "order_number": order.order_number,
        "payment_status": order.payment_status,
        "payment_mode": getattr(order, "payment_mode", None) or PAYMENT_MODE_DEMO,
        "payment_reference": getattr(order, "payment_reference", None),
        "verification_status": "CANCELLED",
    }
    for ev_name in ("TRANSACTION_UPDATED", "ORDER_PAYMENT_UPDATED"):
        await ws_manager.broadcast_order_event(
            order_number=order.order_number,
            counter_number=order.assigned_counter_number,
            message=WebSocketMessage(
                event=ev_name,
                counter_number=order.assigned_counter_number,
                data=refund_payload
            )
        )

    return AdminTransactionSummary(
        order_number=order.order_number,
        customer_identifier=order.customer_identifier,
        total_amount=order.total_amount,
        items_count=sum(itm.quantity for itm in order.items),
        payment_method=order.payment_method,
        payment_status=order.payment_status,
        payment_mode=getattr(order, "payment_mode", None) or PAYMENT_MODE_DEMO,
        payment_reference=getattr(order, "payment_reference", None),
        verification_status=order.verification_status,
        assigned_counter_number=order.assigned_counter_number,
        verification_duration_seconds=order.verification_duration_seconds,
        created_at=order.created_at
    )


@router.post("/change-pin")
async def admin_change_pin(
    payload: ChangePinRequest,
    authorization: Optional[str] = Header(default=None),
    current_admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """Secure PIN change for store administrator / counter terminal admin."""
    pin_bucket = [("pin_verify", f"user:{current_admin.id}", settings.AUTH_PIN_VERIFY_LIMIT, settings.AUTH_PIN_VERIFY_WINDOW_SEC)]
    await check_rate_limits(
        db.get_bind(),
        pin_bucket,
        detail="Too many incorrect PIN attempts. Please wait before trying again.",
    )
    if not verify_pin(payload.current_pin, current_admin.pin_hash, current_admin.pin_salt):
        await db.rollback()
        await consume_rate_limits(db, pin_bucket, enforce=False)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current PIN is incorrect."
        )
    await reset_rate_limit_buckets(db, [("pin_verify", f"user:{current_admin.id}")])

    new_hash, new_salt = create_pin_hash(payload.new_pin)
    current_admin.pin_hash = new_hash
    current_admin.pin_salt = new_salt
    await revoke_other_sessions(db, current_admin.id, keep_token=extract_bearer_token(authorization))
    await db.commit()
    return {"message": "Administrator PIN updated successfully."}


# ---------------------------------------------------------------------------
# Stage 3E: Customer Directory, Shopping Sessions & Active Cart Monitoring
# ---------------------------------------------------------------------------

async def _summarize_admin_cart(db: AsyncSession, cart) -> dict:
    from app.models.cart import CartItem
    from app.models.shopping_session import ShoppingSession
    items = list((await db.execute(select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.id.asc()))).scalars().all())
    item_count = sum(i.quantity for i in items)
    sub, _, _, total = calc_basket_totals((i.unit_price, i.quantity) for i in items) if item_count > 0 else (0.0, 0.0, 0.0, 0.0)

    owner = None
    if cart.user_id:
        owner = (await db.execute(select(User).where(User.id == cart.user_id))).scalars().first()
    if not owner and cart.customer_identifier:
        owner = (await db.execute(select(User).where(User.username == cart.customer_identifier))).scalars().first()

    sess = None
    if cart.shopping_session_id:
        sess = (await db.execute(select(ShoppingSession).where(ShoppingSession.id == cart.shopping_session_id))).scalars().first()
    if not sess:
        sess = (await db.execute(select(ShoppingSession).where(ShoppingSession.cart_id == cart.id).order_by(ShoppingSession.id.desc()))).scalars().first()

    return {
        "cart_id": cart.id,
        "owner_user_id": owner.id if owner else cart.user_id,
        "owner_username": owner.username if owner else cart.customer_identifier,
        "owner_display_name": owner.display_name if owner else cart.customer_identifier,
        "is_guest": bool(getattr(owner, "is_guest", False) or (owner and (owner.username == "guest" or owner.username.startswith("guest_")))) if owner else False,
        "status": cart.status,
        "session_code": sess.session_code if sess else None,
        "session_status": sess.status if sess else None,
        "item_count": item_count,
        "subtotal": sub,
        "total_amount": total,
        "items": [
            {
                "barcode": i.product_barcode,
                "name": i.product_name,
                "quantity": i.quantity,
                "unit_price": i.unit_price,
                "total_price": calc_line_total(i.unit_price, i.quantity),
            }
            for i in items
        ],
        "created_at": cart.created_at,
        "updated_at": cart.updated_at,
    }


async def _build_admin_customer_summary(db: AsyncSession, u: User) -> dict:
    from app.models.cart import Cart, CartItem
    from app.models.shopping_session import RECOVERABLE_SESSION_STATUSES, ShoppingSession
    from app.services.shopping_session_service import is_guest_account

    sess_cnt = (await db.execute(select(func.count(ShoppingSession.id)).where(ShoppingSession.user_id == u.id))).scalar() or 0
    active_sess_cnt = (
        await db.execute(
            select(func.count(ShoppingSession.id)).where(
                ShoppingSession.user_id == u.id,
                ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES),
            )
        )
    ).scalar() or 0
    ord_cnt = (await db.execute(select(func.count(Order.id)).where(Order.user_id == u.id))).scalar() or 0
    pay_cnt = (
        await db.execute(
            select(func.count(Payment.id)).join(Order, Order.id == Payment.order_id).where(Order.user_id == u.id)
        )
    ).scalar() or 0
    spend = (
        await db.execute(
            select(func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)).where(
                Order.user_id == u.id,
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
                Order.verification_status != "CANCELLED",
            )
        )
    ).scalar() or 0.0
    active_items = (
        await db.execute(
            select(func.coalesce(func.sum(CartItem.quantity), 0))
            .join(Cart, Cart.id == CartItem.cart_id)
            .where(
                Cart.status == "ACTIVE",
                ((Cart.user_id == u.id) | (Cart.customer_identifier == u.username)),
            )
        )
    ).scalar() or 0
    return {
        "user_id": u.id,
        "username": u.username,
        "display_name": u.display_name,
        "email": u.email,
        "phone": u.phone,
        "is_guest": is_guest_account(u),
        "is_active": u.is_active,
        "created_at": u.created_at,
        "last_seen_at": u.last_seen_at,
        "sessions_count": int(sess_cnt),
        "active_sessions_count": int(active_sess_cnt),
        "orders_count": int(ord_cnt),
        "payments_count": int(pay_cnt),
        "active_cart_items": int(active_items),
        "demo_spend": round_money(spend),
    }


@router.get("/customers")
async def list_admin_customers(
    search: str = Query(""),
    customer_type: str = Query("all", alias="type"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: searchable customer directory (registered + guests, no secrets exposed)."""
    from sqlalchemy import or_

    stmt = select(User).where(User.role == "customer")
    ctype = (customer_type or "all").strip().lower()
    guest_cond = or_(User.is_guest == True, User.username == "guest", User.username.like("guest_%"))
    if ctype == "guest":
        stmt = stmt.where(guest_cond)
    elif ctype == "registered":
        stmt = stmt.where(~guest_cond)

    q = (search or "").strip()
    if q:
        pat = f"%{q}%"
        stmt = stmt.where(
            or_(
                User.username.ilike(pat),
                User.display_name.ilike(pat),
                User.email.ilike(pat),
                User.phone.ilike(pat),
            )
        )
    stmt = stmt.order_by(User.created_at.desc(), User.id.desc()).offset(skip).limit(limit)
    users = list((await db.execute(stmt)).scalars().all())
    return [await _build_admin_customer_summary(db, u) for u in users]


@router.get("/customers/{user_id}")
async def get_admin_customer_detail(
    user_id: int,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: customer profile, sessions, carts, orders, payments, and real stored timeline."""
    from app.models.assignment_log import OrderAssignmentLog
    from app.models.cart import Cart
    from app.models.shopping_session import ShoppingSession
    from app.services.orchestration_service import _to_naive_utc
    from app.services.shopping_session_service import serialize_shopping_session

    user = (await db.execute(select(User).where(User.id == user_id, User.role == "customer"))).scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="Customer not found.")

    summary = await _build_admin_customer_summary(db, user)
    sessions = list(
        (
            await db.execute(
                select(ShoppingSession)
                .where(ShoppingSession.user_id == user.id)
                .order_by(ShoppingSession.started_at.desc(), ShoppingSession.id.desc())
            )
        ).scalars().all()
    )
    sess_reads = [await serialize_shopping_session(db, s) for s in sessions]

    carts = list(
        (
            await db.execute(
                select(Cart)
                .where((Cart.user_id == user.id) | (Cart.customer_identifier == user.username))
                .order_by(Cart.updated_at.desc())
            )
        ).scalars().all()
    )
    cart_reads = [await _summarize_admin_cart(db, c) for c in carts]

    orders = list(
        (await db.execute(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc()))).scalars().all()
    )
    order_reads = [
        {
            "order_number": o.order_number,
            "total_amount": round_money(o.total_amount),
            "items_count": sum(i.quantity for i in o.items),
            "payment_status": o.payment_status,
            "payment_mode": getattr(o, "payment_mode", None) or PAYMENT_MODE_DEMO,
            "payment_reference": getattr(o, "payment_reference", None),
            "verification_status": o.verification_status,
            "assigned_counter_number": o.assigned_counter_number,
            "assignment_reason": getattr(o, "assignment_reason", None),
            "created_at": o.created_at,
            "verified_at": o.verified_at,
        }
        for o in orders
    ]

    pay_rows = (
        await db.execute(
            select(Payment, Order.order_number)
            .join(Order, Order.id == Payment.order_id)
            .where(Order.user_id == user.id)
            .order_by(Payment.created_at.desc())
        )
    ).all()
    pay_reads = [
        {
            "payment_reference": p.payment_reference,
            "order_number": ord_num,
            "payment_mode": p.payment_mode,
            "payment_method": p.payment_method,
            "payment_status": p.payment_status,
            "amount": round_money(p.amount),
            "created_at": p.created_at,
        }
        for p, ord_num in pay_rows
    ]

    # Build strictly factual timeline from persisted timestamps and audit logs only
    timeline = []
    if user.created_at:
        timeline.append({
            "timestamp": _to_naive_utc(user.created_at),
            "event_type": "CUSTOMER_CREATED",
            "title": "Customer account created",
            "detail": f"{'Guest' if summary['is_guest'] else 'Registered'} user '{user.username}' created.",
            "reference": user.username,
        })
    for s in sessions:
        if s.started_at:
            timeline.append({
                "timestamp": _to_naive_utc(s.started_at),
                "event_type": "SESSION_STARTED",
                "title": "Shopping session started",
                "detail": f"Session {s.session_code} opened ({'guest' if s.is_guest else 'registered'}).",
                "reference": s.session_code,
            })
        if s.completed_at:
            timeline.append({
                "timestamp": _to_naive_utc(s.completed_at),
                "event_type": "SESSION_COMPLETED",
                "title": "Shopping session completed",
                "detail": f"Session {s.session_code} completed.",
                "reference": s.session_code,
            })
        elif s.status in ("ABANDONED", "EXPIRED") and s.last_activity_at:
            timeline.append({
                "timestamp": _to_naive_utc(s.last_activity_at),
                "event_type": f"SESSION_{s.status}",
                "title": f"Shopping session {s.status.lower()}",
                "detail": f"Session {s.session_code} ended as {s.status}.",
                "reference": s.session_code,
            })
    for cr in cart_reads:
        if cr["item_count"] > 0 and cr["updated_at"]:
            timeline.append({
                "timestamp": _to_naive_utc(cr["updated_at"]),
                "event_type": "CART_UPDATED",
                "title": "Active cart updated",
                "detail": f"{cr['item_count']} item(s) · ₹{cr['total_amount']:.2f} ({cr['status']}).",
                "reference": cr["cart_id"],
            })
    for o in orders:
        if o.created_at:
            timeline.append({
                "timestamp": _to_naive_utc(o.created_at),
                "event_type": "CHECKOUT_CREATED",
                "title": "Order checkout created",
                "detail": f"Order #{o.order_number} · ₹{quantize_money(o.total_amount):.2f} ({o.payment_status}).",
                "reference": o.order_number,
            })
        logs = list(
            (
                await db.execute(
                    select(OrderAssignmentLog)
                    .where(OrderAssignmentLog.order_id == o.id)
                    .order_by(OrderAssignmentLog.created_at.asc(), OrderAssignmentLog.id.asc())
                )
            ).scalars().all()
        )
        for lg in logs:
            if lg.created_at:
                timeline.append({
                    "timestamp": _to_naive_utc(lg.created_at),
                    "event_type": lg.action,
                    "title": f"Counter {lg.action.replace('_', ' ').lower()}",
                    "detail": f"#{o.order_number}: {lg.from_counter_number or 'UNASSIGNED'} → {lg.to_counter_number or 'UNASSIGNED'} ({lg.reason}).",
                    "reference": o.order_number,
                })
        if o.accepted_at:
            timeline.append({
                "timestamp": _to_naive_utc(o.accepted_at),
                "event_type": "ORDER_ACCEPTED",
                "title": "Staff accepted order",
                "detail": f"Counter {o.assigned_counter_number} accepted #{o.order_number}.",
                "reference": o.order_number,
            })
        if o.verified_at:
            timeline.append({
                "timestamp": _to_naive_utc(o.verified_at),
                "event_type": f"ORDER_{o.verification_status}",
                "title": f"Order {o.verification_status.lower()}",
                "detail": f"#{o.order_number} marked {o.verification_status} at Counter {o.assigned_counter_number}.",
                "reference": o.order_number,
            })
    for p, ord_num in pay_rows:
        if p.created_at:
            timeline.append({
                "timestamp": _to_naive_utc(p.created_at),
                "event_type": "PAYMENT_RECORDED",
                "title": f"Simulated payment ({p.payment_status})",
                "detail": f"DEMO ref {p.payment_reference} · ₹{quantize_money(p.amount):.2f} for #{ord_num}.",
                "reference": p.payment_reference,
            })

    timeline.sort(key=lambda e: e["timestamp"])
    return {
        "customer": summary,
        "sessions": sess_reads,
        "carts": cart_reads,
        "orders": order_reads,
        "payments": pay_reads,
        "timeline": timeline,
    }


@router.get("/sessions")
async def list_admin_sessions(
    status_filter: Optional[str] = Query(None, alias="status"),
    search: str = Query(""),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: list shopping sessions across registered and guest shoppers."""
    from sqlalchemy import or_
    from app.models.shopping_session import ShoppingSession
    from app.services.shopping_session_service import serialize_shopping_session

    stmt = select(ShoppingSession, User).join(User, User.id == ShoppingSession.user_id)
    if status_filter and status_filter.strip().lower() != "all":
        stmt = stmt.where(ShoppingSession.status == status_filter.strip().upper())
    q = (search or "").strip()
    if q:
        pat = f"%{q}%"
        stmt = stmt.where(
            or_(
                ShoppingSession.session_code.ilike(pat),
                User.username.ilike(pat),
                User.display_name.ilike(pat),
                User.email.ilike(pat),
            )
        )
    stmt = stmt.order_by(ShoppingSession.last_activity_at.desc(), ShoppingSession.id.desc()).offset(skip).limit(limit)
    rows = (await db.execute(stmt)).all()
    results = []
    for s, u in rows:
        data = await serialize_shopping_session(db, s)
        data["owner_username"] = u.username
        data["owner_display_name"] = u.display_name
        data["owner_email"] = u.email
        results.append(data)
    return results


@router.get("/carts")
async def list_admin_carts(
    status_filter: Optional[str] = Query("ACTIVE", alias="status"),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: monitor active/abandoned/expired/completed customer carts."""
    from app.models.cart import Cart

    stmt = select(Cart)
    if status_filter and status_filter.strip().lower() != "all":
        stmt = stmt.where(Cart.status == status_filter.strip().upper())
    stmt = stmt.order_by(Cart.updated_at.desc())
    carts = list((await db.execute(stmt)).scalars().all())
    return [await _summarize_admin_cart(db, c) for c in carts]


# ---------------------------------------------------------------------------
# Stage 4H: Discrepancies, Operational Audit Trail & Real Staff Metrics
# ---------------------------------------------------------------------------

@router.get("/discrepancies")
async def list_admin_discrepancies(
    status_filter: str = Query("all", alias="status"),
    counter_number: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=200),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: persisted discrepancy records (OPEN, ESCALATED, RESOLVED)."""
    from app.models.staff_audit_log import StaffAuditLog
    stmt = select(StaffAuditLog).where(StaffAuditLog.action == "DISCREPANCY_DETECTED")
    if status_filter and status_filter.strip().lower() != "all":
        stmt = stmt.where(StaffAuditLog.status == status_filter.strip().upper())
    if counter_number:
        stmt = stmt.where(StaffAuditLog.counter_number == counter_number)
    stmt = stmt.order_by(StaffAuditLog.created_at.desc(), StaffAuditLog.id.desc()).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        {
            "id": r.id,
            "order_number": r.order_number,
            "counter_number": r.counter_number,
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


@router.get("/audit-logs")
async def list_admin_audit_logs(
    order_number: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    counter_number: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=300),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: append-only operational staff audit trail."""
    from app.models.staff_audit_log import StaffAuditLog
    stmt = select(StaffAuditLog)
    if order_number:
        stmt = stmt.where(StaffAuditLog.order_number == order_number)
    if action:
        stmt = stmt.where(StaffAuditLog.action == action.strip().upper())
    if counter_number:
        stmt = stmt.where(StaffAuditLog.counter_number == counter_number)
    stmt = stmt.order_by(StaffAuditLog.created_at.desc(), StaffAuditLog.id.desc()).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        {
            "id": r.id,
            "order_number": r.order_number,
            "counter_number": r.counter_number,
            "actor_username": r.actor_username,
            "action": r.action,
            "barcode": r.barcode,
            "product_name": r.product_name,
            "status": r.status,
            "resolution_action": r.resolution_action,
            "reason": r.reason,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.get("/staff/metrics")
async def list_admin_staff_metrics(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: real stored operational metrics per active counter."""
    from app.models.counter import Counter
    from app.models.staff_audit_log import StaffAuditLog
    from app.services.orchestration_service import _to_naive_utc
    counters = list((await db.execute(select(Counter).order_by(Counter.counter_number))).scalars().all())
    results = []
    for c in counters:
        staff_user = (
            await db.execute(
                select(User).where(User.counter_number == c.counter_number, User.role.in_(["admin", "staff"]), User.is_active == True)
            )
        ).scalars().first()
        accepted_cnt = (
            await db.execute(
                select(func.count(StaffAuditLog.id)).where(
                    StaffAuditLog.counter_number == c.counter_number,
                    StaffAuditLog.action == "ORDER_ACCEPTED",
                )
            )
        ).scalar() or 0
        disc_cnt = (
            await db.execute(
                select(func.count(StaffAuditLog.id)).where(
                    StaffAuditLog.counter_number == c.counter_number,
                    StaffAuditLog.action == "DISCREPANCY_DETECTED",
                )
            )
        ).scalar() or 0
        completed_orders = list(
            (
                await db.execute(
                    select(Order).where(
                        Order.assigned_counter_number == c.counter_number,
                        Order.is_verified_by_cashier == True,
                    )
                )
            ).scalars().all()
        )
        flagged_cnt = (
            await db.execute(
                select(func.count(Order.id)).where(
                    Order.assigned_counter_number == c.counter_number,
                    Order.verification_status == "FLAGGED",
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
        results.append({
            "counter_number": c.counter_number,
            "operational_status": c.operational_status,
            "staff_username": staff_user.username if staff_user else None,
            "availability_status": staff_user.availability_status if staff_user else "OFFLINE",
            "last_seen_at": staff_user.last_seen_at.isoformat() if staff_user and staff_user.last_seen_at else None,
            "orders_accepted": int(accepted_cnt),
            "orders_completed": len(completed_orders),
            "avg_verification_seconds": round(sum(durations) / len(durations), 1) if durations else None,
            "avg_queue_wait_seconds": round(sum(waits) / len(waits), 1) if waits else None,
            "flagged_orders": int(flagged_cnt),
            "discrepancy_count": int(disc_cnt),
        })
    return results


# ---------------------------------------------------------------------------
# Stage 5: Inventory Stock Adjustment Audit & Business Analytics
# ---------------------------------------------------------------------------

class StockAdjustmentRequest(BaseModel):
    delta: Optional[StrictInt] = None
    new_stock: Optional[StrictInt] = Field(default=None, ge=0)
    reason: str = Field(..., min_length=3, max_length=255)
    idempotency_key: Optional[str] = Field(default=None, max_length=64)


class StockReconcileRequest(BaseModel):
    observed_physical_stock: StrictInt = Field(..., ge=0)
    reason: str = Field(..., min_length=3, max_length=255)
    expected_current_stock: Optional[StrictInt] = Field(default=None, ge=0)


@router.post("/products/{barcode}/adjust-stock")
async def adjust_product_stock(
    barcode: str,
    payload: StockAdjustmentRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: safely adjust stock with required reason, idempotency, and append-only audit row."""
    from sqlalchemy.exc import IntegrityError
    from app.models.inventory_audit_log import InventoryAuditLog
    from app.services.inventory_service import record_stock_movement

    if payload.delta is None and payload.new_stock is None:
        raise HTTPException(status_code=400, detail="Provide either delta or new_stock.")
    clean_reason = payload.reason.strip()
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="Adjustment reason must be at least 3 characters.")

    idemp_key = (payload.idempotency_key or "").strip() or None
    if idemp_key:
        prev_log = (
            await db.execute(select(InventoryAuditLog).where(InventoryAuditLog.idempotency_key == idemp_key))
        ).scalars().first()
        if prev_log:
            return {
                "barcode": prev_log.barcode,
                "name": prev_log.product_name,
                "previous_stock": prev_log.previous_stock,
                "delta": prev_log.delta,
                "new_stock": prev_log.new_stock,
                "audit_id": prev_log.id,
                "movement_type": prev_log.movement_type,
                "reason": prev_log.reason,
                "actor_username": prev_log.actor_username,
                "created_at": prev_log.created_at.isoformat(),
                "idempotent_replay": True,
            }

    from app.api.v1.endpoints.orders import get_counter_lock
    async with get_counter_lock(db):
        stmt = select(Product).where(Product.barcode == barcode.strip())
        if "postgres" in db.get_bind().dialect.name.lower():
            stmt = stmt.with_for_update()
        product = (await db.execute(stmt)).scalars().first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found.")

        prev_qty = int(product.stock_qty)
        target_qty = int(payload.new_stock) if payload.new_stock is not None else prev_qty + int(payload.delta)
        if target_qty < 0:
            raise HTTPException(status_code=400, detail=f"Stock cannot go below 0 (current: {prev_qty}).")

        actual_delta = target_qty - prev_qty
        mov_type = "MANUAL_INCREASE" if actual_delta >= 0 else "MANUAL_DECREASE"
        product.stock_qty = target_qty
        log_row = record_stock_movement(
            db,
            product=product,
            barcode=product.barcode,
            product_name=product.name,
            movement_type=mov_type,
            previous_stock=prev_qty,
            new_stock=target_qty,
            reason=clean_reason,
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
            idempotency_key=idemp_key,
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if idemp_key:
                prev_log = (
                    await db.execute(select(InventoryAuditLog).where(InventoryAuditLog.idempotency_key == idemp_key))
                ).scalars().first()
                if prev_log:
                    return {
                        "barcode": prev_log.barcode,
                        "name": prev_log.product_name,
                        "previous_stock": prev_log.previous_stock,
                        "delta": prev_log.delta,
                        "new_stock": prev_log.new_stock,
                        "audit_id": prev_log.id,
                        "movement_type": prev_log.movement_type,
                        "reason": prev_log.reason,
                        "actor_username": prev_log.actor_username,
                        "created_at": prev_log.created_at.isoformat(),
                        "idempotent_replay": True,
                    }
            raise HTTPException(status_code=409, detail="Concurrent stock adjustment conflict.")
        await db.refresh(product)
        await db.refresh(log_row)

    await ws_manager.broadcast_global(
        WebSocketMessage(
            event="STOCK_UPDATED",
            data={
                "products": [{
                    "barcode": product.barcode,
                    "name": product.name,
                    "stock_qty": product.stock_qty,
                    "initial_stock_qty": getattr(product, "initial_stock_qty", 100) or 100,
                    "stock_change": product.stock_qty - (getattr(product, "initial_stock_qty", 100) or 100),
                    "price": round_money(product.price),
                }]
            },
        )
    )
    return {
        "barcode": product.barcode,
        "name": product.name,
        "previous_stock": prev_qty,
        "delta": actual_delta,
        "new_stock": product.stock_qty,
        "audit_id": log_row.id,
        "movement_type": log_row.movement_type,
        "reason": log_row.reason,
        "actor_username": log_row.actor_username,
        "created_at": log_row.created_at.isoformat(),
    }


@router.post("/products/{barcode}/reconcile")
async def reconcile_product_stock(
    barcode: str,
    payload: StockReconcileRequest,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: reconciles shelf physical count against recorded stock; refuses while reservations exist."""
    from app.services.inventory_service import get_reserved_stock_map, record_stock_movement

    clean_reason = payload.reason.strip()
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="Reconciliation reason must be at least 3 characters.")

    from app.api.v1.endpoints.orders import get_counter_lock
    async with get_counter_lock(db):
        stmt = select(Product).where(Product.barcode == barcode.strip())
        if "postgres" in db.get_bind().dialect.name.lower():
            stmt = stmt.with_for_update()
        product = (await db.execute(stmt)).scalars().first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found.")

        reserved_qty = (await get_reserved_stock_map(db, [product.barcode])).get(product.barcode, 0)
        if reserved_qty > 0:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot reconcile '{product.name}' while {reserved_qty} unit(s) are held in active unpaid reservations. Wait for payment or expiry.",
            )

        prev_qty = int(product.stock_qty)
        if payload.expected_current_stock is not None and int(payload.expected_current_stock) != prev_qty:
            raise HTTPException(
                status_code=409,
                detail=f"Stale stock count: expected {payload.expected_current_stock}, but current recorded stock is {prev_qty}. Refresh and retry.",
            )

        target_qty = int(payload.observed_physical_stock)
        product.stock_qty = target_qty
        log_row = record_stock_movement(
            db,
            product=product,
            barcode=product.barcode,
            product_name=product.name,
            movement_type="RECONCILIATION",
            previous_stock=prev_qty,
            new_stock=target_qty,
            reason=clean_reason,
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
        )
        await db.commit()
        await db.refresh(product)
        await db.refresh(log_row)

    await ws_manager.broadcast_global(
        WebSocketMessage(
            event="STOCK_UPDATED",
            data={"products": [{"barcode": product.barcode, "name": product.name, "stock_qty": product.stock_qty, "price": round_money(product.price)}]},
        )
    )
    return {
        "barcode": product.barcode,
        "name": product.name,
        "previous_stock": prev_qty,
        "observed_physical_stock": target_qty,
        "discrepancy": target_qty - prev_qty,
        "reserved_stock": 0,
        "available_stock": product.stock_qty,
        "audit_id": log_row.id,
        "reason": log_row.reason,
        "actor_username": log_row.actor_username,
        "created_at": log_row.created_at.isoformat(),
    }


@router.get("/products/{barcode}/history")
async def get_product_history(
    barcode: str,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: append-only stock movement ledger + price change history for one product."""
    from app.models.inventory_audit_log import InventoryAuditLog
    from app.models.product_price_history import ProductPriceHistory

    bc = barcode.strip()
    prod = (await db.execute(select(Product).where(Product.barcode == bc))).scalars().first()
    if not prod:
        raise HTTPException(status_code=404, detail="Product not found.")

    movements = list(
        (
            await db.execute(
                select(InventoryAuditLog)
                .where(InventoryAuditLog.barcode == bc)
                .order_by(InventoryAuditLog.created_at.desc(), InventoryAuditLog.id.desc())
                .limit(100)
            )
        ).scalars().all()
    )
    prices = list(
        (
            await db.execute(
                select(ProductPriceHistory)
                .where(ProductPriceHistory.barcode == bc)
                .order_by(ProductPriceHistory.created_at.desc(), ProductPriceHistory.id.desc())
                .limit(100)
            )
        ).scalars().all()
    )
    return {
        "barcode": prod.barcode,
        "name": prod.name,
        "stock_movements": [
            {
                "id": r.id,
                "movement_type": getattr(r, "movement_type", "MANUAL_ADJUSTMENT"),
                "order_number": getattr(r, "order_number", None),
                "previous_stock": r.previous_stock,
                "delta": r.delta,
                "new_stock": r.new_stock,
                "reason": r.reason,
                "actor_username": r.actor_username,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in movements
        ],
        "price_history": [
            {
                "id": ph.id,
                "previous_price": round_money(ph.previous_price),
                "new_price": round_money(ph.new_price),
                "reason": ph.reason,
                "actor_username": ph.actor_username,
                "created_at": ph.created_at.isoformat() if ph.created_at else None,
            }
            for ph in prices
        ],
    }


@router.get("/inventory/audit-logs")
async def list_inventory_audit_logs(
    barcode: Optional[str] = Query(None),
    movement_type: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=300),
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: append-only history of stock movements and adjustments."""
    from app.models.inventory_audit_log import InventoryAuditLog
    stmt = select(InventoryAuditLog)
    if barcode and barcode.strip():
        stmt = stmt.where(InventoryAuditLog.barcode == barcode.strip())
    if movement_type and movement_type.strip():
        stmt = stmt.where(InventoryAuditLog.movement_type == movement_type.strip().upper())
    stmt = stmt.order_by(InventoryAuditLog.created_at.desc(), InventoryAuditLog.id.desc()).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        {
            "id": r.id,
            "barcode": r.barcode,
            "product_name": r.product_name,
            "movement_type": getattr(r, "movement_type", "MANUAL_ADJUSTMENT"),
            "order_number": getattr(r, "order_number", None),
            "previous_stock": r.previous_stock,
            "delta": r.delta,
            "new_stock": r.new_stock,
            "reason": r.reason,
            "actor_username": r.actor_username,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.get("/business-analytics")
async def get_admin_business_analytics(
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db),
):
    """Store Admin: backend-derived store analytics (no fabricated averages; DEMO strictly separate from real revenue)."""
    from collections import defaultdict
    from datetime import date as date_cls
    from app.models.cart import Cart, CartItem
    from app.models.counter import Counter
    from app.models.order import OrderItem
    from app.models.payment import PAYMENT_STATUS_FAILED, PAYMENT_STATUS_PENDING
    from app.models.shopping_session import RECOVERABLE_SESSION_STATUSES, ShoppingSession
    from app.models.staff_audit_log import StaffAuditLog
    from app.services.orchestration_service import _to_naive_utc

    all_orders = list((await db.execute(select(Order).order_by(Order.created_at.desc()))).scalars().all())
    settled_orders = [
        o for o in all_orders
        if o.payment_status in SETTLED_PAYMENT_STATUSES and o.verification_status != "CANCELLED"
    ]
    cleared_orders = [o for o in settled_orders if o.is_verified_by_cashier or o.verification_status == "CLEARED"]
    flagged_orders = [o for o in all_orders if o.verification_status == "FLAGGED" and o.verification_status != "CANCELLED"]
    refunded_orders = [o for o in all_orders if o.payment_status in REFUNDED_PAYMENT_STATUSES]
    pending_pay_orders = [o for o in all_orders if o.payment_status == PAYMENT_STATUS_PENDING and o.verification_status != "CANCELLED"]
    waiting_orders = [
        o for o in settled_orders
        if not o.is_verified_by_cashier and o.verification_status == "PENDING"
        and o.assigned_counter_number and o.assigned_counter_number != "UNASSIGNED"
    ]
    in_prog_orders = [
        o for o in settled_orders
        if not o.is_verified_by_cashier and o.verification_status == "IN_PROGRESS"
    ]
    unassigned_orders = [
        o for o in settled_orders
        if not o.is_verified_by_cashier and (not o.assigned_counter_number or o.assigned_counter_number == "UNASSIGNED")
    ]

    demo_volume_dec = sum_money(o.total_amount for o in settled_orders)
    demo_volume = float(demo_volume_dec)
    avg_basket = divide_money(demo_volume_dec, len(settled_orders))
    durations = [o.verification_duration_seconds for o in cleared_orders if o.verification_duration_seconds is not None]
    avg_verify = round(sum(durations) / len(durations), 1) if durations else None
    waits = []
    for o in cleared_orders:
        a = _to_naive_utc(o.assigned_at)
        b = _to_naive_utc(o.accepted_at or o.verification_started_at)
        if a and b and b >= a:
            waits.append((b - a).total_seconds())
    avg_wait = round(sum(waits) / len(waits), 1) if waits else None

    failed_cnt = (await db.execute(select(func.count(Payment.id)).where(Payment.payment_status == PAYMENT_STATUS_FAILED))).scalar() or 0
    total_customers = (await db.execute(select(func.count(User.id)).where(User.role == "customer"))).scalar() or 0
    active_sessions = (
        await db.execute(select(func.count(ShoppingSession.id)).where(ShoppingSession.status.in_(RECOVERABLE_SESSION_STATUSES)))
    ).scalar() or 0
    active_carts = (
        await db.execute(
            select(func.count(func.distinct(CartItem.cart_id))).join(Cart, Cart.id == CartItem.cart_id).where(Cart.status == "ACTIVE")
        )
    ).scalar() or 0
    counters = list((await db.execute(select(Counter).order_by(Counter.counter_number))).scalars().all())
    staff_rows = list((await db.execute(select(User).where(User.role.in_(["admin", "staff"]), User.is_active == True))).scalars().all())
    available_staff = sum(1 for u in staff_rows if u.availability_status == "AVAILABLE")

    from app.core.config import settings
    products = list((await db.execute(select(Product).order_by(Product.stock_qty.asc()))).scalars().all())
    low_stock_items = [
        {"barcode": p.barcode, "name": p.name, "stock_qty": p.stock_qty, "is_active": p.is_active}
        for p in products if p.is_active and p.stock_qty <= settings.LOW_STOCK_THRESHOLD
    ]
    out_of_stock_cnt = sum(1 for p in products if p.is_active and p.stock_qty <= 0)

    # Daily order breakdown from actual stored timestamps
    daily_map = defaultdict(lambda: {"orders": 0, "cleared": 0, "demo_volume": ZERO_MONEY})
    for o in settled_orders:
        d_key = o.created_at.date().isoformat() if o.created_at else date_cls.today().isoformat()
        daily_map[d_key]["orders"] += 1
        daily_map[d_key]["demo_volume"] += quantize_money(o.total_amount)
        if o.is_verified_by_cashier or o.verification_status == "CLEARED":
            daily_map[d_key]["cleared"] += 1
    daily_orders = [
        {"date": k, "orders": daily_map[k]["orders"], "cleared": daily_map[k]["cleared"], "demo_volume": round_money(daily_map[k]["demo_volume"])}
        for k in sorted(daily_map.keys(), reverse=True)[:14]
    ]

    # Top products sold across settled non-cancelled orders (uses snapshot OrderItem.unit_price/total_price)
    settled_ids = {o.id for o in settled_orders}
    prod_sales = defaultdict(lambda: {"barcode": "", "name": "", "units_sold": 0, "demo_sales_dec": ZERO_MONEY})
    if settled_ids:
        oi_rows = list((await db.execute(select(OrderItem).where(OrderItem.order_id.in_(list(settled_ids))))).scalars().all())
        for oi in oi_rows:
            entry = prod_sales[oi.product_barcode]
            entry["barcode"] = oi.product_barcode
            entry["name"] = oi.product_name
            entry["units_sold"] += int(oi.quantity)
            entry["demo_sales_dec"] += quantize_money(oi.total_price)
    top_products = sorted(
        [
            {"barcode": x["barcode"], "name": x["name"], "units_sold": x["units_sold"], "demo_sales": round_money(x["demo_sales_dec"])}
            for x in prod_sales.values()
        ],
        key=lambda x: (-x["units_sold"], -x["demo_sales"]),
    )[:10]

    today_iso = date_cls.today().isoformat()
    today_orders_cnt = daily_map[today_iso]["orders"] if today_iso in daily_map else 0

    return {
        "today_orders_count": int(today_orders_cnt),
        "checkout_attempts": len(all_orders),
        "simulated_payments_count": len(settled_orders),
        "cleared_orders_count": len(cleared_orders),
        "waiting_orders_count": len(waiting_orders),
        "in_progress_orders_count": len(in_prog_orders),
        "flagged_orders_count": len(flagged_orders),
        "unassigned_orders_count": len(unassigned_orders),
        "pending_payments_count": len(pending_pay_orders),
        "failed_payments_count": int(failed_cnt),
        "refunded_orders_count": len(refunded_orders),
        "refunded_volume": round_money(sum_money(o.total_amount for o in refunded_orders)),
        "demo_payment_volume": demo_volume,
        "real_payment_volume": 0.0,
        "tax_mode": TAX_MODE_DEMO,
        "is_tax_invoice": False,
        "average_basket_value": avg_basket,
        "average_verification_seconds": avg_verify,
        "average_queue_wait_seconds": avg_wait,
        "total_customers": int(total_customers),
        "active_sessions": int(active_sessions),
        "active_carts": int(active_carts),
        "active_counters": sum(1 for c in counters if c.is_active),
        "total_counters": len(counters),
        "available_staff": available_staff,
        "inventory_alerts": {
            "low_stock_count": len(low_stock_items),
            "out_of_stock_count": out_of_stock_cnt,
            "items": low_stock_items[:20],
        },
        "daily_orders": daily_orders,
        "top_products": top_products,
        "staff_performance": await list_admin_staff_metrics(current_admin=current_admin, db=db),
    }

