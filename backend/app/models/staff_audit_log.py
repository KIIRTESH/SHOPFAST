from datetime import datetime
from typing import Optional
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base


class StaffAuditLog(Base):
    """Append-only audit and discrepancy log for staff verification and operational actions."""
    __tablename__ = "staff_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_number: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    counter_number: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, index=True)
    actor_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_username: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # ORDER_ACCEPTED, VERIFICATION_STARTED, ITEM_VERIFIED, DISCREPANCY_DETECTED,
    # DISCREPANCY_RESOLVED, ORDER_CLEARED, STAFF_AVAILABILITY_CHANGED, VERIFICATION_RESET
    action: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    barcode: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    product_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    expected_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    actual_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Discrepancy workflow state: OPEN, ESCALATED, RESOLVED (null for non-discrepancy logs)
    status: Mapped[Optional[str]] = mapped_column(String(24), nullable=True, index=True)
    resolution_action: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    resolved_by_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
