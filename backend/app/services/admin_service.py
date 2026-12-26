import json
import logging
from datetime import datetime, date, timezone
from typing import Optional, List, Dict, Any, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc, or_
from app.core.money import ZERO_MONEY, round_money
from app.models.order import Order, OrderItem
from app.models.payment import (
    PAYMENT_MODE_DEMO,
    PAYMENT_STATUS_FAILED,
    PAYMENT_STATUS_PENDING,
    REFUNDED_PAYMENT_STATUSES,
    SETTLED_PAYMENT_STATUSES,
    Payment,
)
from app.models.product import Product
from app.models.counter import Counter
from app.models.queue import QueueTicket
from app.models.staff_audit_log import StaffAuditLog
from app.schemas.admin import (
    AdminOrderVerificationDetail,
    AdminItemVerificationState,
    AdminScanItemResponse,
    AdminAnalyticsResponse,
    AdminTransactionSummary
)
from app.schemas.ws import WebSocketMessage
from app.services.websocket_manager import ws_manager

logger = logging.getLogger("fastshop.admin_service")


class AdminService:
    """Enterprise-grade service for POS Cashier Verification & Admin Operations."""

    async def _build_order_detail(
        self, 
        db: AsyncSession, 
        order: Order, 
        icons_map: Optional[Dict[str, str]] = None
    ) -> AdminOrderVerificationDetail:
        """Hydrates order detail with catalog icons and verification states."""
        # Pre-fetch product icons if not provided via batching
        if icons_map is None:
            barcodes = [item.product_barcode for item in order.items]
            icons_map = {}
            if barcodes:
                prod_stmt = select(Product.barcode, Product.icon).where(Product.barcode.in_(barcodes))
                res = await db.execute(prod_stmt)
                for b, icon in res.all():
                    icons_map[b] = icon or "📦"

        items_state: List[AdminItemVerificationState] = []
        total_expected = 0
        total_verified = 0

        for item in order.items:
            expected = item.quantity
            verified = item.verified_quantity or 0
            is_matched = verified >= expected
            total_expected += expected
            total_verified += min(verified, expected)

            items_state.append(
                AdminItemVerificationState(
                    product_barcode=item.product_barcode,
                    product_name=item.product_name,
                    expected_quantity=expected,
                    verified_quantity=verified,
                    is_matched=is_matched,
                    unit_price=item.unit_price,
                    total_price=item.total_price,
                    icon=icons_map.get(item.product_barcode, "📦")
                )
            )

        items_remaining = max(0, total_expected - total_verified)
        is_all_matched = (total_expected > 0) and (items_remaining == 0)
        open_disc = (
            await db.execute(
                select(func.count(StaffAuditLog.id)).where(
                    StaffAuditLog.order_id == order.id,
                    StaffAuditLog.action == "DISCREPANCY_DETECTED",
                    StaffAuditLog.status.in_(["OPEN", "ESCALATED"]),
                )
            )
        ).scalar() or 0

        return AdminOrderVerificationDetail(
            order_number=order.order_number,
            customer_identifier=order.customer_identifier,
            total_amount=order.total_amount,
            subtotal=order.subtotal,
            tax_amount=order.tax_amount,
            discount_amount=order.discount_amount,
            payment_status=order.payment_status,
            payment_method=order.payment_method,
            payment_mode=getattr(order, "payment_mode", None) or PAYMENT_MODE_DEMO,
            payment_reference=getattr(order, "payment_reference", None),
            assigned_counter_number=order.assigned_counter_number,
            is_verified_by_cashier=order.is_verified_by_cashier,
            verification_status=order.verification_status or "PENDING",
            verification_duration_seconds=order.verification_duration_seconds,
            accepted_at=getattr(order, "accepted_at", None),
            accepted_by_username=getattr(order, "accepted_by_username", None),
            verified_by_username=getattr(order, "verified_by_username", None),
            open_discrepancies_count=int(open_disc),
            items_expected_count=total_expected,
            items_verified_count=total_verified,
            items_remaining_count=items_remaining,
            is_all_matched=is_all_matched,
            items=items_state,
            created_at=order.created_at
        )

    async def build_order_details_batch(
        self,
        db: AsyncSession,
        orders: List[Order]
    ) -> List[AdminOrderVerificationDetail]:
        """Batch hydrates multiple orders with catalog icons in a single database query (eliminates N+1)."""
        if not orders:
            return []
        all_barcodes = {item.product_barcode for o in orders for item in o.items}
        icons_map: Dict[str, str] = {}
        if all_barcodes:
            prod_stmt = select(Product.barcode, Product.icon).where(Product.barcode.in_(list(all_barcodes)))
            res = await db.execute(prod_stmt)
            for b, icon in res.all():
                icons_map[b] = icon or "📦"
        return [await self._build_order_detail(db, o, icons_map=icons_map) for o in orders]

    async def lookup_order(
        self,
        db: AsyncSession,
        token_or_number: str,
        counter_number: Optional[str] = None,
        actor_username: Optional[str] = None,
        actor_user_id: Optional[int] = None,
        is_admin_override: bool = False,
        start_verification: bool = True,
    ) -> Optional[AdminOrderVerificationDetail]:
        """Looks up an order by raw order_number or QR token JSON payload."""
        order_num = token_or_number.strip()
        # Attempt to parse json qr token
        if "{" in token_or_number and "}" in token_or_number:
            try:
                parsed = json.loads(token_or_number)
                order_num = parsed.get("order_number") or parsed.get("orderId") or order_num
            except Exception:
                pass

        # Match exact order number (case-insensitive) with optional FS- prefix, never arbitrary wildcard substring
        upper_num = order_num.upper()
        if not upper_num:
            return None
        candidates = [upper_num] if upper_num.startswith("FS-") else [upper_num, f"FS-{upper_num}"]
        stmt = select(Order).where(func.upper(Order.order_number).in_(candidates))
        res = await db.execute(stmt)
        order = res.scalars().first()

        if not order:
            return None

        # Counter Isolation Check: Ensure order belongs to this counter if counter_number is provided
        if counter_number:
            if not order.assigned_counter_number or order.assigned_counter_number in ("", "UNASSIGNED"):
                raise ValueError(
                    f"Order #{order.order_number} has not been assigned to a counter."
                )
            if order.assigned_counter_number != counter_number:
                raise ValueError(
                    f"Order #{order.order_number} is assigned to Counter {order.assigned_counter_number}, not Counter {counter_number}. Please direct customer to Counter {order.assigned_counter_number}."
                )

        # Block staff from verifying or starting verification on unpaid/cancelled/refunded orders
        if order.payment_status in REFUNDED_PAYMENT_STATUSES or order.verification_status == "CANCELLED":
            raise ValueError(f"Order #{order.order_number} is cancelled or refunded.")
        if order.payment_status not in SETTLED_PAYMENT_STATUSES:
            raise ValueError(f"Payment has not been completed for Order #{order.order_number}.")

        # Prevent silent takeover of an order actively accepted/being verified by another staff member
        if (
            start_verification
            and not is_admin_override
            and actor_username
            and order.accepted_by_username
            and order.accepted_by_username != actor_username
            and not order.is_verified_by_cashier
        ):
            raise ValueError(
                f"Order #{order.order_number} is already accepted by {order.accepted_by_username}."
            )

        # If order was PENDING, transition to IN_PROGRESS upon cashier scan/open
        if start_verification and order.verification_status == "PENDING" and not order.is_verified_by_cashier:
            from app.services.orchestration_service import record_staff_audit, utc_now_naive
            now = utc_now_naive()
            order.verification_status = "IN_PROGRESS"
            if not order.verification_started_at:
                order.verification_started_at = now
            if actor_username:
                record_staff_audit(
                    db,
                    action="VERIFICATION_STARTED",
                    actor_username=actor_username,
                    actor_user_id=actor_user_id,
                    order=order,
                    counter_number=order.assigned_counter_number,
                    reason="Cashier opened order for physical verification",
                )
            await db.commit()
            await db.refresh(order)
            await ws_manager.broadcast_order_event(
                order_number=order.order_number,
                counter_number=order.assigned_counter_number,
                message=WebSocketMessage(
                    event="VERIFICATION_STARTED",
                    counter_number=order.assigned_counter_number,
                    data={
                        "order_number": order.order_number,
                        "counter_number": order.assigned_counter_number,
                        "verification_status": "IN_PROGRESS",
                        "started_by": actor_username,
                    }
                )
            )

        return await self._build_order_detail(db, order)

    async def scan_physical_item(
        self,
        db: AsyncSession,
        order_number: str,
        scanned_barcode: str,
        counter_number: str = "03",
        actor_username: Optional[str] = None,
        actor_user_id: Optional[int] = None,
        is_admin_override: bool = False,
    ) -> Tuple[str, str, Optional[str], Optional[int], Optional[int], bool, AdminOrderVerificationDetail]:
        """
        Processes physical cashier barcode scan for an active customer's basket.
        Matches against line items, increments verified count, and alerts on discrepancies.
        """
        clean_barcode = scanned_barcode.strip()
        stmt = select(Order).where(Order.order_number == order_number)
        res = await db.execute(stmt)
        order = res.scalars().first()

        if not order:
            raise ValueError(f"Order #{order_number} not found.")

        # State transition validation: cannot re-scan cleared or cancelled orders
        if order.is_verified_by_cashier or order.verification_status == "CLEARED":
            raise ValueError(f"Order #{order.order_number} has already been verified and cleared for exit.")
        if order.verification_status == "CANCELLED" or order.payment_status in REFUNDED_PAYMENT_STATUSES:
            raise ValueError(f"Order #{order.order_number} is cancelled or refunded and cannot be verified.")
        if order.payment_status not in SETTLED_PAYMENT_STATUSES:
            raise ValueError(f"Payment has not been completed for Order #{order.order_number}.")

        # Counter Isolation Check
        if counter_number:
            if not order.assigned_counter_number or order.assigned_counter_number in ("", "UNASSIGNED"):
                raise ValueError(f"Order #{order.order_number} has not been assigned to a counter.")
            if order.assigned_counter_number != counter_number:
                raise ValueError(
                    f"Order #{order.order_number} is assigned to Counter {order.assigned_counter_number}, not Counter {counter_number}."
                )

        if (
            not is_admin_override
            and actor_username
            and order.accepted_by_username
            and order.accepted_by_username != actor_username
        ):
            raise ValueError(f"Order #{order.order_number} is already accepted by {order.accepted_by_username}.")

        from app.services.orchestration_service import record_staff_audit, utc_now_naive
        # Find line item matching barcode
        target_item: Optional[OrderItem] = None
        for itm in order.items:
            if itm.product_barcode == clean_barcode:
                target_item = itm
                break

        # Discrepancy Case 1: Item NOT in paid cart (unknown barcode or unexpected catalog item)
        if not target_item:
            p_stmt = select(Product).where(Product.barcode == clean_barcode)
            p_res = await db.execute(p_stmt)
            catalog_item = p_res.scalars().first()
            if catalog_item:
                name = catalog_item.name
                reason_txt = f"Unexpected item in basket: {name} is not in paid order."
                msg = f"ITEM NOT IN PAID CART: {name} was not paid for in this ShopFast transaction."
            else:
                name = f"Barcode: {clean_barcode}"
                reason_txt = f"Unknown barcode {clean_barcode} not found in store catalog."
                msg = f"UNKNOWN BARCODE: {clean_barcode} is not in this store catalog."

            record_staff_audit(
                db,
                action="DISCREPANCY_DETECTED",
                actor_username=actor_username or f"counter_{counter_number}",
                actor_user_id=actor_user_id,
                order=order,
                counter_number=counter_number,
                barcode=clean_barcode,
                product_name=name,
                expected_qty=0,
                actual_qty=1,
                status_val="OPEN",
                reason=reason_txt,
            )
            await db.commit()
            detail = await self._build_order_detail(db, order)
            await ws_manager.broadcast_to_channel(
                "admin",
                WebSocketMessage(
                    event="DISCREPANCY_DETECTED",
                    counter_number=counter_number,
                    data={
                        "order_number": order.order_number,
                        "barcode": clean_barcode,
                        "product_name": name,
                        "reason": reason_txt,
                    },
                ),
            )
            return ("UNEXPECTED_ITEM", msg, name, 0, 1, detail.is_all_matched, detail)

        # Discrepancy Case 2: Already fully verified all expected units
        if target_item.verified_quantity >= target_item.quantity:
            record_staff_audit(
                db,
                action="DISCREPANCY_DETECTED",
                actor_username=actor_username or f"counter_{counter_number}",
                actor_user_id=actor_user_id,
                order=order,
                counter_number=counter_number,
                barcode=clean_barcode,
                product_name=target_item.product_name,
                expected_qty=target_item.quantity,
                actual_qty=target_item.verified_quantity + 1,
                status_val="OPEN",
                reason=f"Over-scan: expected {target_item.quantity} unit(s) of {target_item.product_name}.",
            )
            await db.commit()
            detail = await self._build_order_detail(db, order)
            return (
                "OVER_SCANNED",
                f"Already fully matched all {target_item.quantity} units of {target_item.product_name}.",
                target_item.product_name,
                target_item.quantity,
                target_item.verified_quantity,
                detail.is_all_matched,
                detail
            )

        # Successful item match
        target_item.verified_quantity += 1
        if not order.verification_started_at:
            order.verification_started_at = utc_now_naive()
        record_staff_audit(
            db,
            action="ITEM_VERIFIED",
            actor_username=actor_username or f"counter_{counter_number}",
            actor_user_id=actor_user_id,
            order=order,
            counter_number=counter_number,
            barcode=clean_barcode,
            product_name=target_item.product_name,
            expected_qty=target_item.quantity,
            actual_qty=target_item.verified_quantity,
            reason=f"Verified {target_item.verified_quantity}/{target_item.quantity}",
        )
        await db.flush()

        detail = await self._build_order_detail(db, order)

        # Keep status IN_PROGRESS until explicit authorized completion (/verify/complete)
        # so duplicate clearance is blocked and FLAGGED orders cannot auto-clear on last scan.
        if order.verification_status != "FLAGGED":
            order.verification_status = "IN_PROGRESS"
        if detail.is_all_matched:
            status_code = "ALL_CLEARED"
            msg = f"✓ All {detail.items_expected_count} items matched! Click Grant Exit Clearance to finalize."
        else:
            status_code = "MATCHED"
            msg = f"✓ Item matched: {target_item.product_name} ({target_item.verified_quantity}/{target_item.quantity})"

        await db.commit()
        await db.refresh(order)

        # Refresh detail after commit
        updated_detail = await self._build_order_detail(db, order)

        progress_data = {
            "order_number": order.order_number,
            "status": status_code,
            "matched_barcode": clean_barcode,
            "product_name": target_item.product_name,
            "items_verified": updated_detail.items_verified_count,
            "items_expected": updated_detail.items_expected_count,
            "items_remaining": updated_detail.items_remaining_count,
            "is_all_matched": updated_detail.is_all_matched,
            "verification_status": updated_detail.verification_status,
        }
        for ev_name in ("VERIFICATION_PROGRESS", "ITEM_VERIFIED", "VERIFICATION_PROGRESS_UPDATED"):
            await ws_manager.broadcast_order_event(
                order_number=order.order_number,
                counter_number=counter_number,
                message=WebSocketMessage(
                    event=ev_name,
                    counter_number=counter_number,
                    data=progress_data,
                )
            )

        return (
            status_code,
            msg,
            target_item.product_name,
            target_item.quantity,
            target_item.verified_quantity,
            updated_detail.is_all_matched,
            updated_detail
        )

    async def complete_verification(
        self,
        db: AsyncSession,
        order_number: str,
        counter_number: str = "03",
        duration_seconds: Optional[int] = None,
        actor_username: Optional[str] = None,
        actor_user_id: Optional[int] = None,
        is_admin_override: bool = False,
    ) -> AdminOrderVerificationDetail:
        """Finalizes order verification strictly after all items match and no flags remain."""
        stmt = select(Order).where(Order.order_number == order_number)
        res = await db.execute(stmt)
        order = res.scalars().first()

        if not order:
            raise ValueError(f"Order #{order_number} not found.")

        # Lifecycle validation
        if order.verification_status == "CANCELLED" or order.payment_status in REFUNDED_PAYMENT_STATUSES:
            raise ValueError("Cannot complete verification on a cancelled or refunded order.")
        if order.payment_status not in SETTLED_PAYMENT_STATUSES:
            raise ValueError("Cannot complete verification on an unpaid order.")
        if order.is_verified_by_cashier or order.verification_status == "CLEARED":
            raise ValueError(f"Order #{order.order_number} has already been verified and cleared for exit.")

        # Counter Isolation Check
        if counter_number:
            if not order.assigned_counter_number or order.assigned_counter_number in ("", "UNASSIGNED"):
                raise ValueError(f"Order #{order.order_number} has not been assigned to a counter.")
            if order.assigned_counter_number != counter_number:
                raise ValueError(
                    f"Order #{order.order_number} is assigned to Counter {order.assigned_counter_number}, not Counter {counter_number}."
                )

        if (
            not is_admin_override
            and actor_username
            and order.accepted_by_username
            and order.accepted_by_username != actor_username
        ):
            raise ValueError(f"Order #{order.order_number} is already accepted by {order.accepted_by_username}.")

        if order.verification_status == "FLAGGED":
            raise ValueError(
                f"Order #{order.order_number} is flagged for discrepancy review. Resolve discrepancies before clearing."
            )

        pre_detail = await self._build_order_detail(db, order)
        if not pre_detail.is_all_matched:
            raise ValueError(
                f"Incomplete verification: {pre_detail.items_verified_count} of {pre_detail.items_expected_count} items verified."
            )

        from app.services.orchestration_service import _to_naive_utc, record_staff_audit, release_counter_if_idle, utc_now_naive
        now = utc_now_naive()
        # Server is the authority for official verification duration; ignore client-supplied values when timestamps exist.
        ref_start = _to_naive_utc(order.verification_started_at or order.accepted_at or order.assigned_at or order.created_at)
        computed_duration = max(0, int((now - ref_start).total_seconds())) if ref_start else None

        order.is_verified_by_cashier = True
        order.verification_status = "CLEARED"
        order.verification_duration_seconds = computed_duration
        order.verified_at = now
        order.verified_by_username = actor_username

        record_staff_audit(
            db,
            action="ORDER_CLEARED",
            actor_username=actor_username or f"counter_{counter_number}",
            actor_user_id=actor_user_id,
            order=order,
            counter_number=counter_number,
            expected_qty=pre_detail.items_expected_count,
            actual_qty=pre_detail.items_verified_count,
            reason=f"All {pre_detail.items_expected_count} items verified and cleared",
        )

        await db.commit()
        await release_counter_if_idle(db, order.assigned_counter_number)
        await db.commit()
        await db.refresh(order)

        cleared_payload = {
            "order_number": order.order_number,
            "counter_number": counter_number,
            "duration_seconds": order.verification_duration_seconds,
            "verified": True,
            "verified_by": actor_username,
            "verification_status": "CLEARED",
        }
        for ev_name in ("ORDER_CLEARED_RELEASED", "ORDER_CLEARED"):
            await ws_manager.broadcast_order_event(
                order_number=order.order_number,
                counter_number=counter_number,
                message=WebSocketMessage(
                    event=ev_name,
                    counter_number=counter_number,
                    data=cleared_payload,
                )
            )
        await ws_manager.broadcast_to_channel(
            "admin",
            WebSocketMessage(
                event="TRANSACTION_UPDATED",
                counter_number=counter_number,
                data={
                    "order_number": order.order_number,
                    "verification_status": "CLEARED",
                    "is_verified_by_cashier": True,
                    "verified_by": actor_username,
                }
            )
        )

        return await self._build_order_detail(db, order)

    async def apply_discrepancy_action(
        self,
        db: AsyncSession,
        *,
        order_number: str,
        scanned_barcode: str,
        action: str,
        counter_number: Optional[str],
        actor_user,
        notes: Optional[str] = None,
    ) -> AdminOrderVerificationDetail:
        """Handles auditable discrepancy actions without altering customer paid items."""
        from app.services.orchestration_service import record_staff_audit, utc_now_naive
        clean_action = (action or "").strip().upper()
        if clean_action not in ("REMOVE_AND_CONTINUE", "SEND_TO_REGULAR_CHECKOUT", "RESOLVE_AND_RESUME"):
            raise ValueError("Invalid discrepancy action.")

        order = (await db.execute(select(Order).where(Order.order_number == order_number))).scalars().first()
        if not order:
            raise ValueError(f"Order #{order_number} not found.")
        if order.is_verified_by_cashier or order.verification_status in ("CLEARED", "CANCELLED") or order.payment_status in REFUNDED_PAYMENT_STATUSES:
            raise ValueError(f"Cannot modify discrepancies for order #{order.order_number} in status '{order.verification_status}'.")
        if counter_number and order.assigned_counter_number != counter_number:
            raise ValueError(
                f"Order #{order.order_number} is assigned to Counter {order.assigned_counter_number}, not Counter {counter_number}."
            )
        clean_notes = (notes or "").strip()
        if clean_action == "RESOLVE_AND_RESUME" and len(clean_notes) < 3:
            raise ValueError("Please provide a resolution reason (at least 3 characters).")

        now = utc_now_naive()
        disc_rows = list(
            (
                await db.execute(
                    select(StaffAuditLog).where(
                        StaffAuditLog.order_id == order.id,
                        StaffAuditLog.action == "DISCREPANCY_DETECTED",
                        StaffAuditLog.status.in_(["OPEN", "ESCALATED"]),
                    )
                )
            ).scalars().all()
        )
        matched_rows = [r for r in disc_rows if (scanned_barcode and r.barcode == scanned_barcode)] or disc_rows

        if clean_action == "SEND_TO_REGULAR_CHECKOUT":
            order.verification_status = "FLAGGED"
            for dr in matched_rows:
                dr.status = "ESCALATED"
                dr.resolution_action = clean_action
            record_staff_audit(
                db,
                action="DISCREPANCY_DETECTED",
                actor_username=actor_user.username,
                actor_user_id=actor_user.id,
                order=order,
                counter_number=order.assigned_counter_number,
                barcode=scanned_barcode,
                status_val="ESCALATED",
                resolution_action=clean_action,
                reason=clean_notes or "Escalated to store supervisor for assistance",
            )
            await db.commit()
            await db.refresh(order)
            flagged_data = {
                "order_number": order.order_number,
                "counter_number": order.assigned_counter_number,
                "verification_status": "FLAGGED",
                "scanned_barcode": scanned_barcode,
                "notes": clean_notes or None,
                "actor": actor_user.username,
            }
            await ws_manager.broadcast_order_event(
                order_number=order.order_number,
                counter_number=order.assigned_counter_number,
                message=WebSocketMessage(event="ORDER_FLAGGED", counter_number=order.assigned_counter_number, data=flagged_data),
            )
            await ws_manager.broadcast_to_channel(
                "admin",
                WebSocketMessage(event="TRANSACTION_UPDATED", counter_number=order.assigned_counter_number, data=flagged_data),
            )
        else:
            for dr in matched_rows:
                dr.status = "RESOLVED"
                dr.resolution_action = clean_action
                dr.resolved_by_username = actor_user.username
                dr.resolved_at = now
            if clean_action == "RESOLVE_AND_RESUME" and order.verification_status == "FLAGGED":
                order.verification_status = "IN_PROGRESS"
            reason_txt = clean_notes or ("Unexpected item removed from physical basket" if clean_action == "REMOVE_AND_CONTINUE" else "Discrepancy resolved")
            record_staff_audit(
                db,
                action="DISCREPANCY_RESOLVED",
                actor_username=actor_user.username,
                actor_user_id=actor_user.id,
                order=order,
                counter_number=order.assigned_counter_number,
                barcode=scanned_barcode,
                status_val="RESOLVED",
                resolution_action=clean_action,
                resolved_by_username=actor_user.username,
                resolved_at=now,
                reason=reason_txt,
            )
            await db.commit()
            await db.refresh(order)
            res_data = {
                "order_number": order.order_number,
                "counter_number": order.assigned_counter_number,
                "verification_status": order.verification_status,
                "action": clean_action,
                "resolved_by": actor_user.username,
                "notes": reason_txt,
            }
            await ws_manager.broadcast_order_event(
                order_number=order.order_number,
                counter_number=order.assigned_counter_number,
                message=WebSocketMessage(event="DISCREPANCY_RESOLVED", counter_number=order.assigned_counter_number, data=res_data),
            )
            await ws_manager.broadcast_to_channel(
                "admin",
                WebSocketMessage(event="TRANSACTION_UPDATED", counter_number=order.assigned_counter_number, data=res_data),
            )

        return await self._build_order_detail(db, order)

    async def reset_verification(
        self,
        db: AsyncSession,
        order_number: str,
        counter_number: str = "03",
        actor_username: Optional[str] = None,
        actor_user_id: Optional[int] = None,
    ) -> AdminOrderVerificationDetail:
        """Resets verified counts for an order to re-run verification or testing."""
        stmt = select(Order).where(Order.order_number == order_number)
        res = await db.execute(stmt)
        order = res.scalars().first()

        if not order:
            raise ValueError(f"Order #{order_number} not found.")

        # Counter Isolation Check
        if counter_number:
            if not order.assigned_counter_number or order.assigned_counter_number in ("", "UNASSIGNED"):
                raise ValueError(f"Order #{order.order_number} has not been assigned to a counter.")
            if order.assigned_counter_number != counter_number:
                raise ValueError(
                    f"Order #{order.order_number} is assigned to Counter {order.assigned_counter_number}, not Counter {counter_number}."
                )

        # Do not allow resetting cancelled or refunded orders
        if order.payment_status in REFUNDED_PAYMENT_STATUSES or order.verification_status == "CANCELLED":
            raise ValueError(
                f"Cannot reset order #{order.order_number} with status {order.verification_status} / payment {order.payment_status}."
            )
        if order.is_verified_by_cashier or order.verification_status == "CLEARED":
            raise ValueError(f"Order #{order.order_number} has already been cleared and cannot be reset.")

        from app.services.orchestration_service import record_staff_audit
        order.is_verified_by_cashier = False
        order.verification_status = "IN_PROGRESS"
        order.verification_duration_seconds = None
        for itm in order.items:
            itm.verified_quantity = 0
        record_staff_audit(
            db,
            action="VERIFICATION_RESET",
            actor_username=actor_username or f"counter_{counter_number}",
            actor_user_id=actor_user_id,
            order=order,
            counter_number=counter_number,
            reason="Verification counts reset for re-scan",
        )

        await db.commit()
        await db.refresh(order)
        return await self._build_order_detail(db, order)

    async def get_analytics(self, db: AsyncSession) -> AdminAnalyticsResponse:
        """Computes comprehensive live POS analytics for manager view."""
        today_start = datetime.combine(date.today(), datetime.min.time())

        # Overall Demo Payment Volume (all settled demo orders, excluding refunded/cancelled)
        total_rev_stmt = select(
            func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)
        ).where(
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED"
        )
        total_rev_res = await db.execute(total_rev_stmt)
        total_revenue = total_rev_res.scalar() or 0.0

        pending_pay_count = (await db.execute(
            select(func.count(Order.id)).where(
                Order.payment_status == PAYMENT_STATUS_PENDING,
                Order.verification_status != "CANCELLED"
            )
        )).scalar() or 0
        failed_pay_count = (await db.execute(
            select(func.count(Payment.id)).where(Payment.payment_status == PAYMENT_STATUS_FAILED)
        )).scalar() or 0
        refunded_pay_vol, refunded_pay_count = (await db.execute(
            select(
                func.coalesce(func.sum(Order.total_amount), ZERO_MONEY),
                func.count(Order.id)
            ).where(Order.payment_status.in_(REFUNDED_PAYMENT_STATUSES))
        )).one()

        # Total sales today (settled demo payments only, excluding refunded/cancelled transactions)
        sales_stmt = select(
            func.coalesce(func.sum(Order.total_amount), ZERO_MONEY),
            func.count(Order.id)
        ).where(
            Order.created_at >= today_start,
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED"
        )
        sales_res = await db.execute(sales_stmt)
        total_sales, today_orders = sales_res.one()

        # Verified today
        verif_stmt = select(
            func.count(Order.id),
            func.coalesce(func.avg(Order.verification_duration_seconds), 0.0)
        ).where(
            Order.is_verified_by_cashier == True,
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED"
        )
        verif_res = await db.execute(verif_stmt)
        verified_count, avg_duration = verif_res.one()

        # AUD-006 fix: active store-wide queue comes from settled, unverified, non-cancelled orders (not legacy queue_tickets)
        queue_stmt = select(func.count(Order.id)).where(
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.is_verified_by_cashier == False,
            Order.verification_status.notin_(["CANCELLED", "CLEARED"]),
        )
        queue_res = await db.execute(queue_stmt)
        queue_count = queue_res.scalar() or 0

        # Discrepancies count (orders with status FLAGGED)
        flag_stmt = select(func.count(Order.id)).where(Order.verification_status == "FLAGGED")
        flag_res = await db.execute(flag_stmt)
        flag_count = flag_res.scalar() or 0

        from app.models.cart import Cart, CartItem
        from app.models.user import User
        total_customers_count = (await db.execute(
            select(func.count(User.id)).where(User.role == "customer")
        )).scalar() or 0
        active_carts_count = (await db.execute(
            select(func.count(func.distinct(CartItem.cart_id)))
            .join(Cart, Cart.id == CartItem.cart_id)
            .where(Cart.status == "ACTIVE")
        )).scalar() or 0
        checkout_attempts_count = (await db.execute(select(func.count(Order.id)))).scalar() or 0
        simulated_payments_count = (await db.execute(
            select(func.count(Order.id)).where(Order.payment_status.in_(SETTLED_PAYMENT_STATUSES))
        )).scalar() or 0
        in_progress_verifications_count = (await db.execute(
            select(func.count(Order.id)).where(
                Order.verification_status == "IN_PROGRESS",
                Order.is_verified_by_cashier == False,
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            )
        )).scalar() or 0
        unassigned_orders_count = (await db.execute(
            select(func.count(Order.id)).where(
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
                Order.verification_status != "CANCELLED",
                or_(
                    Order.assigned_counter_number == "UNASSIGNED",
                    Order.assigned_counter_number == "",
                    Order.assigned_counter_number.is_(None),
                ),
            )
        )).scalar() or 0

        # Counter by counter summary with counter revenue
        c_stmt = select(Counter).order_by(Counter.counter_number)
        c_res = await db.execute(c_stmt)
        counters = c_res.scalars().all()
        counters_overview = []
        open_counters_count = 0
        closed_counters_count = 0
        for c in counters:
            if c.is_active:
                open_counters_count += 1
            else:
                closed_counters_count += 1

            c_rev_stmt = select(
                func.coalesce(func.sum(Order.total_amount), ZERO_MONEY)
            ).where(
                Order.assigned_counter_number == c.counter_number,
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
                Order.verification_status != "CANCELLED"
            )
            c_rev = (await db.execute(c_rev_stmt)).scalar() or 0.0

            c_waiting_stmt = select(func.count(Order.id)).where(
                Order.assigned_counter_number == c.counter_number,
                Order.is_verified_by_cashier == False,
                Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
                Order.verification_status != "CANCELLED"
            )
            c_waiting = (await db.execute(c_waiting_stmt)).scalar() or 0

            counters_overview.append({
                "counter_number": c.counter_number,
                "name": c.name,
                "is_express": c.is_express,
                "avg_throughput": round(42.0 * c.avg_scan_speed_factor, 1),
                "is_active": c.is_active,
                "counter_revenue": round_money(c_rev),
                "waiting_orders": int(c_waiting)
            })

        # Pending verifications store-wide
        pending_verif_stmt = select(func.count(Order.id)).where(
            Order.is_verified_by_cashier == False,
            Order.payment_status.in_(SETTLED_PAYMENT_STATUSES),
            Order.verification_status != "CANCELLED"
        )
        pending_verif_res = await db.execute(pending_verif_stmt)
        pending_verifications_count = pending_verif_res.scalar() or 0

        # Active online staff
        from app.models.user import User
        from app.models.session import UserSession
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        active_staff_stmt = select(func.count(func.distinct(UserSession.user_id))).join(
            User, UserSession.user_id == User.id
        ).where(
            UserSession.expires_at > now,
            User.role.in_(["admin", "staff"])
        )
        try:
            active_staff_res = await db.execute(active_staff_stmt)
            active_staff_count = active_staff_res.scalar() or 0
        except Exception:
            active_staff_count = 0

        recent_tx = await self.get_transactions(db=db, limit=8)

        return AdminAnalyticsResponse(
            today_sales_total=round_money(total_sales),
            total_revenue=round_money(total_revenue),
            demo_payment_volume=round_money(total_revenue),
            real_payment_volume=0.0,
            pending_payments_count=int(pending_pay_count),
            failed_payments_count=int(failed_pay_count),
            refunded_payments_count=int(refunded_pay_count),
            refunded_payments_volume=round_money(refunded_pay_vol),
            total_customers_count=int(total_customers_count),
            active_carts_count=int(active_carts_count),
            checkout_attempts_count=int(checkout_attempts_count),
            simulated_payments_count=int(simulated_payments_count),
            in_progress_verifications_count=int(in_progress_verifications_count),
            unassigned_orders_count=int(unassigned_orders_count),
            today_orders_count=int(today_orders),
            today_verified_count=int(verified_count),
            avg_verification_seconds=round(float(avg_duration), 1),
            flagged_discrepancies_count=int(flag_count),
            active_queue_length=int(queue_count),
            open_counters_count=open_counters_count,
            closed_counters_count=closed_counters_count,
            active_staff_count=active_staff_count,
            pending_verifications_count=pending_verifications_count,
            counters_overview=counters_overview,
            recent_activity=recent_tx
        )

    async def get_transactions(
        self,
        db: AsyncSession,
        counter_number: Optional[str] = None,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
        date_filter: Optional[str] = None,
        limit: int = 50,
        skip: int = 0
    ) -> List[AdminTransactionSummary]:
        """Returns paginated, searchable transactions ledger."""
        stmt = select(Order).order_by(desc(Order.created_at))

        if counter_number:
            stmt = stmt.where(Order.assigned_counter_number == counter_number)

        if date_filter:
            df = date_filter.strip().lower()
            if df == "today":
                today_start = datetime.combine(date.today(), datetime.min.time())
                stmt = stmt.where(Order.created_at >= today_start)
            else:
                try:
                    target_d = date.fromisoformat(df)
                    day_start = datetime.combine(target_d, datetime.min.time())
                    day_end = datetime.combine(target_d, datetime.max.time())
                    stmt = stmt.where(Order.created_at >= day_start, Order.created_at <= day_end)
                except ValueError:
                    pass

        if status_filter:
            sf = status_filter.upper()
            if sf in ("VERIFIED", "CLEARED"):
                stmt = stmt.where(
                    Order.is_verified_by_cashier == True,
                    ~Order.payment_status.in_(REFUNDED_PAYMENT_STATUSES)
                )
            elif sf == "PENDING":
                stmt = stmt.where(
                    Order.is_verified_by_cashier == False,
                    Order.verification_status != "CANCELLED",
                    ~Order.payment_status.in_(tuple(sorted(set(REFUNDED_PAYMENT_STATUSES) | {"CANCELLED", "FAILED"})))
                )
            elif sf == "FLAGGED":
                stmt = stmt.where(Order.verification_status == "FLAGGED")
            elif sf in ("REFUNDED", "SIMULATED_REFUNDED"):
                stmt = stmt.where(Order.payment_status.in_(REFUNDED_PAYMENT_STATUSES))
            elif sf in ("PAID", "SIMULATED_SUCCESS"):
                stmt = stmt.where(Order.payment_status.in_(SETTLED_PAYMENT_STATUSES))

        if search:
            s = f"%{search.strip()}%"
            stmt = stmt.where(
                or_(
                    Order.order_number.ilike(s),
                    Order.customer_identifier.ilike(s)
                )
            )

        stmt = stmt.offset(skip).limit(limit)
        res = await db.execute(stmt)
        orders = res.scalars().all()

        results = []
        for o in orders:
            items_list = [
                AdminItemVerificationState(
                    product_barcode=itm.product_barcode,
                    product_name=itm.product_name,
                    expected_quantity=itm.quantity,
                    verified_quantity=itm.verified_quantity or 0,
                    is_matched=(itm.verified_quantity or 0) >= itm.quantity,
                    unit_price=itm.unit_price,
                    total_price=itm.total_price,
                    icon="📦"
                )
                for itm in o.items
            ]
            results.append(
                AdminTransactionSummary(
                    order_number=o.order_number,
                    customer_identifier=o.customer_identifier,
                    total_amount=o.total_amount,
                    items_count=sum(itm.quantity for itm in o.items),
                    payment_method=o.payment_method,
                    payment_status=o.payment_status,
                    payment_mode=getattr(o, "payment_mode", None) or PAYMENT_MODE_DEMO,
                    payment_reference=getattr(o, "payment_reference", None),
                    verification_status=o.verification_status or ("CLEARED" if o.is_verified_by_cashier else "PENDING"),
                    assigned_counter_number=o.assigned_counter_number,
                    verification_duration_seconds=o.verification_duration_seconds,
                    created_at=o.created_at,
                    items=items_list
                )
            )
        return results


admin_service = AdminService()
