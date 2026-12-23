from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc

from app.core.auth import get_current_user
from app.db.session import get_db
from app.models.order import Order
from app.models.user import User
from app.schemas.order import OrderRead
from app.services.qr_service import qr_service

router = APIRouter(prefix="/customer", tags=["Customer"])


@router.get("/orders", response_model=List[OrderRead])
async def get_customer_order_history(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    skip: int = 0,
    limit: int = 50,
):
    """
    Returns the authenticated customer's order history, newest first.
    A customer can only access their own orders.
    """
    stmt = (
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(desc(Order.created_at))
        .offset(skip)
        .limit(limit)
    )
    res = await db.execute(stmt)
    orders = res.scalars().all()
    return orders


@router.get("/orders/{order_number}", response_model=OrderRead)
async def get_customer_order_detail(
    order_number: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns a specific order's details including all items.
    Enforces ownership — customers can only view their own orders.
    """
    stmt = select(Order).where(Order.order_number == order_number)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    # Ownership check — critical security boundary
    if order.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. This order does not belong to your account.",
        )

    return order


@router.get("/orders/{order_number}/qr-image")
async def get_customer_order_qr(
    order_number: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns the QR image PNG for a specific order.
    Enforces ownership — only the order's customer can retrieve it.
    """
    stmt = select(Order).where(Order.order_number == order_number)
    res = await db.execute(stmt)
    order = res.scalars().first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    if order.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied.",
        )

    png_bytes = await qr_service.generate_qr_bytes(order.qr_token)
    return Response(content=png_bytes, media_type="image/png")
