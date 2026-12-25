from decimal import Decimal
from typing import Optional, TYPE_CHECKING
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import String, Integer, ForeignKey, Index, text
from app.core.money import MoneyNumeric
from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.user import User

PAYMENT_MODE_DEMO = "DEMO"
PAYMENT_STATUS_PENDING = "PENDING"
PAYMENT_STATUS_SIMULATED_SUCCESS = "SIMULATED_SUCCESS"
PAYMENT_STATUS_FAILED = "FAILED"
PAYMENT_STATUS_SIMULATED_REFUNDED = "SIMULATED_REFUNDED"

# Legacy API orders store "PAID"/"REFUNDED"; new demo-payment orders store "SIMULATED_SUCCESS"/"SIMULATED_REFUNDED".
SETTLED_PAYMENT_STATUSES = ("PAID", PAYMENT_STATUS_SIMULATED_SUCCESS)
REFUNDED_PAYMENT_STATUSES = ("REFUNDED", PAYMENT_STATUS_SIMULATED_REFUNDED)


class Payment(Base, TimestampMixin):
    __tablename__ = "payments"
    __table_args__ = (
        # Database-level guard: at most one settled simulated payment per order on SQLite & PostgreSQL.
        Index(
            "uq_payments_order_simulated_success",
            "order_id",
            unique=True,
            sqlite_where=text("payment_status = 'SIMULATED_SUCCESS'"),
            postgresql_where=text("payment_status = 'SIMULATED_SUCCESS'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    payment_reference: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(32), default=PAYMENT_MODE_DEMO, nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(16), default=PAYMENT_MODE_DEMO, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MoneyNumeric, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="INR", nullable=False)
    payment_status: Mapped[str] = mapped_column(
        String(32), default=PAYMENT_STATUS_PENDING, nullable=False, index=True
    )
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(64), unique=True, index=True, nullable=True)

    order: Mapped["Order"] = relationship("Order", back_populates="payments")
    customer: Mapped[Optional["User"]] = relationship("User", lazy="noload")
