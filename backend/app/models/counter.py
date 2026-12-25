from datetime import datetime
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import String, Integer, Boolean, Float, DateTime
from typing import List, Optional, TYPE_CHECKING
from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.queue import QueueTicket
    from app.models.order import Order

COUNTER_OPERATIONAL_STATUSES = ("ACTIVE", "BUSY", "PAUSED", "OFFLINE", "MAINTENANCE")
COUNTER_ELIGIBLE_STATUSES = ("ACTIVE", "BUSY")


class Counter(Base, TimestampMixin):
    __tablename__ = "counters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    counter_number: Mapped[str] = mapped_column(String(16), unique=True, index=True, nullable=False) # e.g. "01", "03"
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # ACTIVE, BUSY, PAUSED, OFFLINE, MAINTENANCE (is_active kept in sync for compatibility)
    operational_status: Mapped[str] = mapped_column(String(24), default="ACTIVE", nullable=False)
    is_express: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    max_queue_capacity: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    max_active_orders: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    avg_scan_speed_factor: Mapped[float] = mapped_column(Float, default=1.0, nullable=False) # Cashier speed efficiency
    last_activity_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)
    
    # Relationships
    queue_tickets: Mapped[List["QueueTicket"]] = relationship("QueueTicket", back_populates="counter", lazy="selectin")
    orders: Mapped[List["Order"]] = relationship("Order", back_populates="counter", lazy="noload")
