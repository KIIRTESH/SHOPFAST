from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.db.session import get_db
from app.models.product import Product
from app.schemas.product import ProductRead, ProductCreate
from app.core.auth import require_store_admin
from app.core.money import quantize_money, round_money
from app.models.user import User
from app.schemas.ws import WebSocketMessage
from app.services.websocket_manager import ws_manager

router = APIRouter(prefix="/products", tags=["Products"])


@router.get("", response_model=List[ProductRead])
async def list_products(
    db: AsyncSession = Depends(get_db),
    search: str = "",
    skip: int = 0,
    limit: int = 50
):
    """Retrieve available retail products, optionally filtered by name/barcode search."""
    from sqlalchemy import or_
    stmt = select(Product).where(Product.is_active == True)
    if search.strip():
        q = f"%{search.strip().lower()}%"
        stmt = stmt.where(
            or_(
                Product.name.ilike(q),
                Product.barcode.ilike(q),
                Product.category.ilike(q)
            )
        )
    stmt = stmt.offset(skip).limit(limit)
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    payload: ProductCreate,
    current_admin: User = Depends(require_store_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Register or update a product in the live catalog (Store Admin only).
    """
    stmt = select(Product).where(Product.barcode == payload.barcode)
    result = await db.execute(stmt)
    existing = result.scalars().first()

    from app.services.inventory_service import record_price_change, record_stock_movement
    if existing:
        prev_stock = int(existing.stock_qty)
        prev_price = quantize_money(existing.price)
        existing.name = payload.name
        existing.description = payload.description
        existing.price = quantize_money(payload.price)
        existing.category = payload.category
        existing.icon = payload.icon
        existing.stock_qty = payload.stock_qty
        existing.is_active = True
        if prev_stock != int(payload.stock_qty):
            record_stock_movement(
                db,
                product=existing,
                barcode=existing.barcode,
                product_name=existing.name,
                movement_type="MANUAL_INCREASE" if int(payload.stock_qty) > prev_stock else "MANUAL_DECREASE",
                previous_stock=prev_stock,
                new_stock=int(payload.stock_qty),
                reason="Product catalog upsert stock update",
                actor_username=current_admin.username,
                actor_user_id=current_admin.id,
            )
        record_price_change(
            db,
            product=existing,
            previous_price=prev_price,
            new_price=quantize_money(payload.price),
            reason="Product catalog upsert price update",
            actor_username=current_admin.username,
            actor_user_id=current_admin.id,
        )
        await db.commit()
        await db.refresh(existing)
        product = existing
    else:
        product = Product(
            barcode=payload.barcode,
            name=payload.name,
            description=payload.description,
            price=quantize_money(payload.price),
            category=payload.category,
            icon=payload.icon,
            stock_qty=payload.stock_qty,
            initial_stock_qty=payload.stock_qty,
            is_active=True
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
                    "initial_stock_qty": getattr(product, "initial_stock_qty", 100) or 100,
                    "stock_change": product.stock_qty - (getattr(product, "initial_stock_qty", 100) or 100),
                    "price": round_money(product.price),
                }]
            }
        )
    )
    return product


async def find_active_product_by_barcode(db: AsyncSession, barcode: str) -> Product | None:
    """Look up an active product by barcode, with numeric 12/13-digit EAN-13 fallback."""
    from sqlalchemy import func
    barcode = barcode.strip()
    stmt = select(Product).where(Product.barcode == barcode, Product.is_active == True)
    result = await db.execute(stmt)
    product = result.scalars().first()

    if not product and barcode.isdigit():
        if len(barcode) == 13:
            fallback_stmt = select(Product).where(Product.barcode == barcode[:12], Product.is_active == True)
            product = (await db.execute(fallback_stmt)).scalars().first()
        elif len(barcode) == 12:
            fallback_stmt = select(Product).where(
                func.length(Product.barcode) == 13,
                Product.barcode.startswith(barcode),
                Product.is_active == True,
            )
            product = (await db.execute(fallback_stmt)).scalars().first()
    return product


@router.get("/barcode/{barcode}", response_model=ProductRead)
async def get_product_by_barcode(
    barcode: str,
    db: AsyncSession = Depends(get_db)
):
    """Instant barcode lookup for in-aisle customer smartphone scanning."""
    barcode = barcode.strip()
    product = await find_active_product_by_barcode(db, barcode)

    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product with barcode '{barcode}' not found in catalog."
        )
    return product
