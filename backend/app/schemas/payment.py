from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, field_validator
from app.schemas.order import OrderRead


class DemoPaymentRequest(BaseModel):
    """Client input for confirming simulated Demo Payment.

    Server ignores any extra fields (such as amount, payment_status, or payment_reference)
    and derives the payable amount and payment outcome solely from persisted DB records.
    """
    payment_method: str = "DEMO"
    idempotency_key: Optional[str] = None

    @field_validator("payment_method")
    @classmethod
    def must_be_demo(cls, v: str) -> str:
        val = (v or "").strip().upper()
        if val != "DEMO":
            raise ValueError("Only 'DEMO' payment_method is supported in demo payment mode.")
        return val


class PaymentRead(BaseModel):
    id: int
    order_id: int
    order_number: Optional[str] = None
    customer_id: Optional[int] = None
    payment_reference: str
    payment_method: str
    payment_mode: str
    amount: float
    currency: str
    payment_status: str
    idempotency_key: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DemoPaymentResponse(BaseModel):
    payment: PaymentRead
    order: OrderRead
    message: str
    demo_mode: bool = True
