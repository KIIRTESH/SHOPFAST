from datetime import datetime, timezone
from typing import Dict, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import quantize_money
from app.models.inventory_audit_log import InventoryAuditLog
from app.models.order import Order, OrderItem
from app.models.payment import PAYMENT_STATUS_PENDING
from app.models.product import Product
from app.models.product_price_history import ProductPriceHistory


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def record_stock_movement(
    db: AsyncSession,
    *,
    product: Optional[Product] = None,
    product_id: Optional[int] = None,
    barcode: str,
    product_name: str,
    movement_type: str,
    previous_stock: int,
    new_stock: int,
    reason: str,
    actor_username: str,
    actor_user_id: Optional[int] = None,
    order_number: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> InventoryAuditLog:
    row = InventoryAuditLog(
        product_id=product.id if product else product_id,
        barcode=barcode,
        product_name=product_name,
        movement_type=movement_type,
        order_number=order_number,
        idempotency_key=(idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None),
        previous_stock=int(previous_stock),
        delta=int(new_stock) - int(previous_stock),
        new_stock=int(new_stock),
        reason=(reason or movement_type)[:255],
        actor_user_id=actor_user_id,
        actor_username=actor_username,
        created_at=_now_naive(),
    )
    db.add(row)
    return row


def record_price_change(
    db: AsyncSession,
    *,
    product: Product,
    previous_price: object,
    new_price: object,
    reason: str,
    actor_username: str,
    actor_user_id: Optional[int] = None,
) -> Optional[ProductPriceHistory]:
    prev_r = quantize_money(previous_price)
    new_r = quantize_money(new_price)
    if prev_r == new_r:
        return None
    row = ProductPriceHistory(
        product_id=product.id,
        barcode=product.barcode,
        product_name=product.name,
        previous_price=prev_r,
        new_price=new_r,
        reason=(reason or "Catalog price update")[:255],
        actor_user_id=actor_user_id,
        actor_username=actor_username,
        created_at=_now_naive(),
    )
    db.add(row)
    return row


async def get_reserved_stock_map(
    db: AsyncSession,
    barcodes: Optional[Iterable[str]] = None,
) -> Dict[str, int]:
    """Sum quantities held in active unpaid PENDING orders (stock_released_at IS NULL).

    In ShopFast, Product.stock_qty represents AVAILABLE stock immediately sellable to new shoppers;
    PHYSICAL stock on shelves = available_stock + reserved_stock.
    """
    stmt = (
        select(OrderItem.product_barcode, func.coalesce(func.sum(OrderItem.quantity), 0))
        .join(Order, Order.id == OrderItem.order_id)
        .where(
            Order.payment_status == PAYMENT_STATUS_PENDING,
            Order.verification_status != "CANCELLED",
            Order.stock_released_at.is_(None),
        )
        .group_by(OrderItem.product_barcode)
    )
    if barcodes is not None:
        bc_list = [b for b in barcodes if b]
        if not bc_list:
            return {}
        stmt = stmt.where(OrderItem.product_barcode.in_(bc_list))
    rows = (await db.execute(stmt)).all()
    return {str(bc): int(qty) for bc, qty in rows if int(qty) > 0}
