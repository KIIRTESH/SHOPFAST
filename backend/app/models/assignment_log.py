from typing import Optional
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import String, Integer, ForeignKey, Text
from app.models.base import Base, TimestampMixin


class OrderAssignmentLog(Base, TimestampMixin):
    """Immutable audit trail of order counter assignments, reassignments, and recoveries."""
    __tablename__ = "order_assignment_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_number: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    from_counter_number: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    to_counter_number: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # AUTO_ASSIGNED, MANUAL_ASSIGNED, REASSIGNED, UNASSIGNED, TIMEOUT_RECOVERED
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    performed_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    performed_by_username: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
