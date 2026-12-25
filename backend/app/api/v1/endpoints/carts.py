import asyncio
from contextlib import nullcontext
import weakref

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy import select, update
from app.db.session import get_db
from app.models.cart import Cart, CartItem
from app.models.product import Product
from app.models.user import User
from app.core.auth import get_current_user
from app.core.money import calc_basket_totals
from app.api.v1.endpoints.products import find_active_product_by_barcode
from app.schemas.cart import (
    CartRead,
    CartItemCreate,
    CartItemUpdate
)
from app.schemas.ws import WebSocketMessage
from app.services.shopping_session_service import touch_session_for_cart
from app.services.websocket_manager import ws_manager

router = APIRouter(prefix="/carts", tags=["Carts"])

# Serializes SQLite cart writes per event loop to avoid busy-timeout stalls and lost updates.
# PostgreSQL uses row-level SELECT ... FOR UPDATE plus atomic UPDATE ... RETURNING across workers.
_sqlite_cart_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _cart_lock(db: AsyncSession):
    if "sqlite" not in db.get_bind().dialect.name.lower():
        return nullcontext()
    loop = asyncio.get_running_loop()
    lock = _sqlite_cart_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sqlite_cart_locks[loop] = lock
    return lock


async def _broadcast_cart_update(cart: Cart):
    """Broadcasts cart changes to listening customer or monitor channels."""
    try:
        subtotal, _, _, _ = calc_basket_totals((itm.unit_price, itm.quantity) for itm in cart.items)
        await ws_manager.broadcast_to_channel(
            f"cart:{cart.id}",
            WebSocketMessage(
                event="CART_UPDATED",
                data={
                    "cart_id": cart.id,
                    "customer_identifier": cart.customer_identifier,
                    "status": cart.status,
                    "items_count": len(cart.items),
                    "subtotal": subtotal
                }
            )
        )
    except Exception:
        pass


async def _ensure_cart_for_mutation(db: AsyncSession, cart_id: str, user: User) -> Cart:
    """Fetches/creates a cart safely under concurrency, locking the row on PostgreSQL."""
    is_pg = "postgres" in db.get_bind().dialect.name.lower()
    stmt = select(Cart).where(Cart.id == cart_id)
    if is_pg:
        stmt = stmt.with_for_update()
    cart = (await db.execute(stmt)).scalars().first()
    if not cart:
        try:
            async with db.begin_nested():
                cart = Cart(
                    id=cart_id,
                    customer_identifier=user.username,
                    user_id=user.id if user.role == "customer" else None,
                    status="ACTIVE",
                )
                db.add(cart)
                await db.flush()
        except IntegrityError:
            cart = (await db.execute(stmt)).scalars().first()
            if not cart:
                raise
    is_owner = (
        (cart.user_id == user.id)
        if cart.user_id is not None
        else (not cart.customer_identifier or cart.customer_identifier == user.username)
    )
    if not is_owner and user.role not in ("admin", "staff", "store_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. This cart belongs to another user."
        )
    if not cart.customer_identifier:
        cart.customer_identifier = user.username
    if cart.user_id is None and user.role == "customer":
        cart.user_id = user.id
    return cart


async def _load_cart_items_read(db: AsyncSession, cart: Cart) -> Cart:
    """Populates fresh items and live product attributes (price, name, active stock) on a Cart object."""
    items_stmt = select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.id.asc())
    items = list((await db.execute(items_stmt)).scalars().all())
    barcodes = list({itm.product_barcode for itm in items})
    products_by_bc = {}
    if barcodes:
        prods = (await db.execute(select(Product).where(Product.barcode.in_(barcodes)))).scalars().all()
        products_by_bc = {p.barcode: p for p in prods}
    for itm in items:
        prod = products_by_bc.get(itm.product_barcode)
        if prod and prod.is_active:
            itm.unit_price = prod.price
            itm.product_name = prod.name
            itm.category = prod.category
            itm.icon = prod.icon
            itm.stock_qty = prod.stock_qty
        else:
            # Inactive or removed products must expose 0 purchasable stock instead of fake availability.
            itm.stock_qty = 0
    # Bypass relationship history tracking so SQLAlchemy never triggers a lazy load after commit.
    set_committed_value(cart, "items", items)
    return cart


async def _get_cart_with_items(db: AsyncSession, cart_id: str, user: User) -> Cart:
    """Helper to fetch or create a cart session with ownership checks and fresh items list."""
    async with _cart_lock(db):
        cart = await _ensure_cart_for_mutation(db, cart_id, user)
        await db.commit()
    return await _load_cart_items_read(db, cart)


@router.get("/{cart_id}", response_model=CartRead)
async def get_cart(
    cart_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Retrieve customer cart and its active items with authentication and ownership verification."""
    return await _get_cart_with_items(db, cart_id, current_user)


@router.post("/{cart_id}/items", response_model=CartRead, status_code=status.HTTP_200_OK)
async def add_item_to_cart(
    cart_id: str,
    payload: CartItemCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Core Barcode Scanner -> DB -> Cart integration.
    Validates barcode, quantity (>0), and stock; enforces server-stored price;
    and atomically increments quantity on concurrent duplicate scans.
    """
    barcode = payload.barcode.strip()
    if not barcode:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Barcode cannot be empty."
        )
    if payload.quantity <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Quantity must be at least 1."
        )

    qty_to_add = payload.quantity

    async with _cart_lock(db):
        try:
            # 1. Search products table by barcode (with 12/13-digit EAN-13 fallback)
            product = await find_active_product_by_barcode(db, barcode)
            if not product:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Product with barcode '{barcode}' not found."
                )
            if product.stock_qty <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Product '{product.name}' is out of stock."
                )
            if qty_to_add > product.stock_qty:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Cannot add {qty_to_add} units. Only {product.stock_qty} available in stock."
                )

            cart = await _ensure_cart_for_mutation(db, cart_id, current_user)
            if cart.status == "COMPLETED":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This cart has already been checked out. Please start a new shopping session."
                )

            # 2. Atomic increment when item already exists; otherwise insert safely with conflict retry
            upd_stmt = (
                update(CartItem)
                .where(
                    CartItem.cart_id == cart.id,
                    CartItem.product_barcode == product.barcode,
                    (CartItem.quantity + qty_to_add) <= product.stock_qty,
                )
                .values(
                    quantity=CartItem.quantity + qty_to_add,
                    unit_price=product.price,
                    product_name=product.name,
                )
                .returning(CartItem.quantity)
            )
            new_qty = (await db.execute(upd_stmt)).scalar_one_or_none()
            if new_qty is None:
                exists_stmt = select(CartItem.quantity).where(
                    CartItem.cart_id == cart.id,
                    CartItem.product_barcode == product.barcode,
                )
                existing_qty = (await db.execute(exists_stmt)).scalar_one_or_none()
                if existing_qty is not None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Cannot add {qty_to_add} more '{product.name}'. Only {product.stock_qty} available in stock."
                    )
                try:
                    async with db.begin_nested():
                        db.add(CartItem(
                            cart_id=cart.id,
                            product_id=product.id,
                            product_barcode=product.barcode,
                            product_name=product.name,
                            unit_price=product.price,
                            quantity=qty_to_add,
                            category=product.category,
                            icon=product.icon,
                        ))
                        await db.flush()
                except IntegrityError:
                    # Another transaction inserted the same row first; retry atomic increment
                    retry_qty = (await db.execute(upd_stmt)).scalar_one_or_none()
                    if retry_qty is None:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Cannot add {qty_to_add} more '{product.name}'. Only {product.stock_qty} available in stock."
                        )

            await touch_session_for_cart(db, current_user, cart)
            await db.commit()
        except HTTPException:
            await db.rollback()
            raise
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent cart update conflict. Please retry."
            )
        except SQLAlchemyError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database busy while updating cart. Please retry."
            )

    cart = await _load_cart_items_read(db, cart)
    await _broadcast_cart_update(cart)
    return cart


@router.patch("/{cart_id}/items/{barcode}", response_model=CartRead)
async def update_cart_item_quantity(
    cart_id: str,
    barcode: str,
    payload: CartItemUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Updates quantity for an item in the cart (+ / -).
    If target quantity == 0, deletes the item from the cart.
    Negative quantities are rejected by validation.
    """
    if payload.quantity < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Quantity cannot be negative."
        )

    async with _cart_lock(db):
        try:
            cart = await _ensure_cart_for_mutation(db, cart_id, current_user)
            if cart.status == "COMPLETED":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This cart has already been checked out. Please start a new shopping session."
                )
            stmt = select(CartItem).where(CartItem.cart_id == cart.id, CartItem.product_barcode == barcode)
            item = (await db.execute(stmt)).scalars().first()
            if not item:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Item with barcode '{barcode}' not found in cart."
                )

            if payload.quantity == 0:
                await db.delete(item)
            else:
                product = (await db.execute(select(Product).where(Product.barcode == barcode))).scalars().first()
                if not product or not product.is_active:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="This product is no longer active and cannot be updated in cart."
                    )
                if payload.quantity > product.stock_qty:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Cannot set quantity to {payload.quantity}. Only {product.stock_qty} available in stock."
                    )
                item.quantity = payload.quantity
                item.unit_price = product.price
                item.product_name = product.name
            await touch_session_for_cart(db, current_user, cart)
            await db.commit()
        except HTTPException:
            await db.rollback()
            raise
        except SQLAlchemyError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database busy while updating cart. Please retry."
            )

    cart = await _load_cart_items_read(db, cart)
    await _broadcast_cart_update(cart)
    return cart


@router.delete("/{cart_id}/items/{barcode}", response_model=CartRead)
async def remove_cart_item(
    cart_id: str,
    barcode: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Deletes an item from the customer cart."""
    async with _cart_lock(db):
        try:
            cart = await _ensure_cart_for_mutation(db, cart_id, current_user)
            if cart.status == "COMPLETED":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This cart has already been checked out. Please start a new shopping session."
                )
            stmt = select(CartItem).where(CartItem.cart_id == cart.id, CartItem.product_barcode == barcode)
            item = (await db.execute(stmt)).scalars().first()
            if item:
                await db.delete(item)
            await touch_session_for_cart(db, current_user, cart)
            await db.commit()
        except HTTPException:
            await db.rollback()
            raise
        except SQLAlchemyError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database busy while updating cart. Please retry."
            )

    cart = await _load_cart_items_read(db, cart)
    await _broadcast_cart_update(cart)
    return cart


@router.delete("/{cart_id}", response_model=CartRead)
async def clear_cart(
    cart_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Clears all items in the customer cart."""
    async with _cart_lock(db):
        try:
            cart = await _ensure_cart_for_mutation(db, cart_id, current_user)
            if cart.status == "COMPLETED":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This cart has already been checked out. Please start a new shopping session."
                )
            stmt = select(CartItem).where(CartItem.cart_id == cart.id)
            for item in (await db.execute(stmt)).scalars().all():
                await db.delete(item)
            await touch_session_for_cart(db, current_user, cart)
            await db.commit()
        except HTTPException:
            await db.rollback()
            raise
        except SQLAlchemyError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database busy while clearing cart. Please retry."
            )

    cart = await _load_cart_items_read(db, cart)
    await _broadcast_cart_update(cart)
    return cart
