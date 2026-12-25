from datetime import datetime
from typing import Optional
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base, TimestampMixin

SESSION_STATUS_ACTIVE = "ACTIVE"
SESSION_STATUS_CHECKOUT = "CHECKOUT"
SESSION_STATUS_COMPLETED = "COMPLETED"
SESSION_STATUS_ABANDONED = "ABANDONED"
SESSION_STATUS_EXPIRED = "EXPIRED"

SHOPPING_SESSION_STATUSES = (
    SESSION_STATUS_ACTIVE,
    SESSION_STATUS_CHECKOUT,
    SESSION_STATUS_COMPLETED,
    SESSION_STATUS_ABANDONED,
    SESSION_STATUS_EXPIRED,
)
RECOVERABLE_SESSION_STATUSES = (SESSION_STATUS_ACTIVE, SESSION_STATUS_CHECKOUT)


class ShoppingSession(Base, TimestampMixin):
    """Tracks one customer or guest in-store shopping trip across refreshes and checkout."""
    __tablename__ = "shopping_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_code: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cart_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("carts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(24), default=SESSION_STATUS_ACTIVE, nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
