from datetime import datetime
from typing import Optional
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import String, Integer, Boolean, DateTime
from app.models.base import Base, TimestampMixin

STAFF_AVAILABILITY_STATUSES = ("AVAILABLE", "BUSY", "BREAK", "OFFLINE")
STAFF_ELIGIBLE_AVAILABILITY = ("AVAILABLE", "BUSY")


class User(Base, TimestampMixin):
    """Authenticated user — either a customer or admin/counter staff."""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    pin_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    pin_salt: Mapped[str] = mapped_column(String(64), nullable=False)
    # "customer", "admin" (counter staff), or "store_admin" (store-wide administrator)
    role: Mapped[str] = mapped_column(String(16), default="customer", nullable=False)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # For counter staff — which counter register they operate (e.g. "01", "02", "03")
    counter_number: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Staff operational availability: AVAILABLE, BUSY, BREAK, OFFLINE
    availability_status: Mapped[str] = mapped_column(String(24), default="AVAILABLE", nullable=False)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)

    sessions: Mapped[list["UserSession"]] = relationship(
        "UserSession", back_populates="user", cascade="all, delete-orphan", lazy="noload"
    )
