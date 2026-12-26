from pydantic import BaseModel, ConfigDict, field_validator
from typing import List, Optional
from datetime import datetime


class OrderItemCreate(BaseModel):
    product_barcode: str
    product_name: str
    unit_price: float
    quantity: int = 1


class OrderItemRead(OrderItemCreate):
    id: int
    total_price: float
    
    model_config = ConfigDict(from_attributes=True)


ALLOWED_PAYMENT_METHODS = ("DEMO", "UPI", "CARD", "NETBANKING", "CASH")


class OrderCreate(BaseModel):
    customer_identifier: str = "Customer #A104"
    items: List[OrderItemCreate]
    payment_method: str = "UPI"  # DEMO, UPI, CARD, NETBANKING, CASH
    # NOTE: payment_status is intentionally NOT accepted from the client.
    # The server decides it (see create_order). Extra fields sent by older
    # clients are ignored by pydantic.
    # When True, creates the order with payment_status="PENDING" so the customer
    # explicitly confirms via POST /api/v1/orders/{order_number}/pay.
    defer_payment: bool = False
    preferred_counter: Optional[str] = None
    cart_id: Optional[str] = None
    idempotency_key: Optional[str] = None

    @field_validator("payment_method")
    @classmethod
    def payment_method_allowed(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in ALLOWED_PAYMENT_METHODS:
            raise ValueError(
                f"payment_method must be one of: {', '.join(ALLOWED_PAYMENT_METHODS)}."
            )
        return v


class OrderRead(BaseModel):
    id: int
    order_number: str
    customer_identifier: str
    subtotal: float
    tax_amount: float
    discount_amount: float
    total_amount: float
    payment_status: str
    payment_method: str
    payment_mode: str = "DEMO"
    tax_mode: str = "DEMO_FLAT_5PCT_SIMULATED"
    is_tax_invoice: bool = False
    payment_reference: Optional[str] = None
    assigned_counter_number: Optional[str] = None
    is_verified_by_cashier: bool = False
    verification_status: str = "PENDING"
    verification_duration_seconds: Optional[int] = None
    verified_at: Optional[datetime] = None
    idempotency_key: Optional[str] = None
    qr_token: str
    created_at: datetime
    items: List[OrderItemRead]

    model_config = ConfigDict(from_attributes=True)


class QRVerificationRequest(BaseModel):
    qr_token: str
    cashier_counter_number: str


class QRVerificationResponse(BaseModel):
    valid: bool
    order: Optional[OrderRead] = None
    message: str
