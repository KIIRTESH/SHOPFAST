from typing import List, Optional
from app.core.money import calc_line_total, round_money
from app.models.order import Order
from app.models.payment import Payment
from app.schemas.ws import WebSocketMessage
from app.services.websocket_manager import ws_manager


async def broadcast_paid_order_events(
    order: Order,
    items_summary: List[dict],
    payment: Optional[Payment] = None,
) -> None:
    """Publish payment and counter-assignment events strictly after DB commit."""
    raw_counter = order.assigned_counter_number
    counter_num = raw_counter if raw_counter and raw_counter != "UNASSIGNED" else None
    payment_ref = payment.payment_reference if payment else order.payment_reference
    payment_mode = payment.payment_mode if payment else getattr(order, "payment_mode", "DEMO")
    payment_status = order.payment_status

    payment_payload = {
        "order_number": order.order_number,
        "payment_reference": payment_ref,
        "payment_method": order.payment_method,
        "payment_mode": payment_mode,
        "payment_status": payment_status,
        "amount": round_money(order.total_amount),
        "currency": payment.currency if payment else "INR",
        "assigned_counter_number": raw_counter,
        "verification_status": order.verification_status,
        "created_at": payment.created_at.isoformat() if payment and payment.created_at else (
            order.created_at.isoformat() if order.created_at else None
        ),
    }

    for ev_name in ("PAYMENT_CREATED", "PAYMENT_SUCCEEDED", "ORDER_PAYMENT_UPDATED"):
        await ws_manager.broadcast_order_event(
            order_number=order.order_number,
            counter_number=counter_num,
            message=WebSocketMessage(
                event=ev_name,
                counter_number=counter_num,
                data=payment_payload,
            ),
        )

    if counter_num:
        assign_data = {
            "order_number": order.order_number,
            "assigned_counter_number": counter_num,
            "verification_status": order.verification_status,
            "assignment_reason": getattr(order, "assignment_reason", None),
        }
        for ev_name in ("COUNTER_ASSIGNED", "ORDER_ASSIGNED", "ORDER_QUEUED"):
            await ws_manager.broadcast_order_event(
                order_number=order.order_number,
                counter_number=counter_num,
                message=WebSocketMessage(
                    event=ev_name,
                    counter_number=counter_num,
                    data=assign_data,
                ),
            )
        order_notification = WebSocketMessage(
            event="NEW_ORDER_ASSIGNED",
            counter_number=counter_num,
            data={
                "order_number": order.order_number,
                "customer": order.customer_identifier,
                "items_count": len(items_summary),
                "total": round_money(order.total_amount),
                "assigned_counter_number": counter_num,
                "payment_reference": payment_ref,
                "payment_mode": payment_mode,
                "payment_status": payment_status,
                "verification_status": order.verification_status,
            },
        )
        await ws_manager.broadcast_order_event(
            order_number=order.order_number,
            counter_number=counter_num,
            message=order_notification,
        )
        await ws_manager.broadcast_to_channel(
            f"counter:{counter_num}",
            WebSocketMessage(
                event="NEW_ORDER",
                counter_number=counter_num,
                data=order_notification.data,
            ),
        )
    else:
        await ws_manager.broadcast_order_event(
            order_number=order.order_number,
            counter_number=None,
            message=WebSocketMessage(
                event="ORDER_UNASSIGNED",
                data={
                    "order_number": order.order_number,
                    "assigned_counter_number": "UNASSIGNED",
                    "reason": getattr(order, "assignment_reason", "No eligible counter available"),
                },
            ),
        )
        await ws_manager.broadcast_to_channel(
            "admin",
            WebSocketMessage(
                event="UNASSIGNED_ORDER_ALERT",
                data={
                    "order_number": order.order_number,
                    "payment_reference": payment_ref,
                    "total_amount": round_money(order.total_amount),
                    "message": "No active checkout counter available after payment. Manual attention required.",
                },
            ),
        )

    tx_event = WebSocketMessage(
        event="NEW_TRANSACTION",
        counter_number=counter_num,
        data={
            "order_number": order.order_number,
            "customer_identifier": order.customer_identifier,
            "total_amount": round_money(order.total_amount),
            "subtotal": round_money(order.subtotal),
            "tax_amount": round_money(order.tax_amount),
            "discount_amount": round_money(order.discount_amount),
            "payment_method": order.payment_method,
            "payment_mode": payment_mode,
            "payment_reference": payment_ref,
            "payment_status": payment_status,
            "verification_status": order.verification_status,
            "assigned_counter_number": raw_counter,
            "items_count": len(items_summary),
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "products": [
                {
                    "barcode": v["barcode"],
                    "name": v["name"],
                    "price": round_money(v["price"]),
                    "quantity": v["quantity"],
                    "subtotal": calc_line_total(v["price"], v["quantity"]),
                }
                for v in items_summary
            ],
        },
    )
    await ws_manager.broadcast_to_channel("admin", tx_event)
    if counter_num:
        await ws_manager.broadcast_to_channel(f"counter:{counter_num}", tx_event)


async def broadcast_reassignment_events(
    order: Order,
    from_counter: Optional[str],
    to_counter: Optional[str],
    reason: str,
    action: str = "REASSIGNED",
) -> None:
    """Notify customer, old counter, new counter, and admin after assignment/reassignment commit."""
    norm_from = from_counter if from_counter and from_counter != "UNASSIGNED" else None
    norm_to = to_counter if to_counter and to_counter != "UNASSIGNED" else None
    event_name = "ORDER_UNASSIGNED" if not norm_to else ("ORDER_ASSIGNED" if not norm_from else "ORDER_REASSIGNED")
    payload = {
        "order_number": order.order_number,
        "from_counter_number": norm_from,
        "assigned_counter_number": to_counter or "UNASSIGNED",
        "verification_status": order.verification_status,
        "reason": reason,
        "action": action,
    }
    msg = WebSocketMessage(event=event_name, counter_number=norm_to, data=payload)
    await ws_manager.broadcast_to_channel("admin", msg)
    await ws_manager.broadcast_to_channel(f"order:{order.order_number}", msg)
    if norm_from:
        await ws_manager.broadcast_to_channel(f"counter:{norm_from}", msg)
    if norm_to and norm_to != norm_from:
        await ws_manager.broadcast_to_channel(f"counter:{norm_to}", msg)
    if not norm_to:
        await ws_manager.broadcast_to_channel(
            "admin",
            WebSocketMessage(
                event="UNASSIGNED_ORDER_ALERT",
                data={
                    "order_number": order.order_number,
                    "payment_reference": order.payment_reference,
                    "total_amount": round_money(order.total_amount),
                    "message": reason,
                },
            ),
        )

