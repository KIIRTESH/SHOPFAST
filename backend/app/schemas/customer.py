from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, field_validator


def normalize_optional_email(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    s = v.strip().lower()
    if not s:
        return None
    if len(s) > 255 or "@" not in s or "." not in s.split("@")[-1]:
        raise ValueError("Please provide a valid email address.")
    return s


def normalize_optional_phone(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    s = v.strip()
    if not s:
        return None
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15 or len(s) > 32:
        raise ValueError("Please provide a valid phone number (7–15 digits).")
    return s


class CustomerProfileRead(BaseModel):
    user_id: int
    username: str
    display_name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    role: str
    is_guest: bool = False
    is_active: bool = True
    created_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    total_orders: int = 0
    total_sessions: int = 0
    total_demo_spend: float = 0.0

    model_config = ConfigDict(from_attributes=True)


class CustomerProfileUpdate(BaseModel):
    display_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None

    @field_validator("display_name")
    @classmethod
    def check_display_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if len(s) < 2 or len(s) > 64:
            raise ValueError("Display name must be 2–64 characters.")
        return s

    @field_validator("email")
    @classmethod
    def check_email(cls, v: Optional[str]) -> Optional[str]:
        return normalize_optional_email(v)

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: Optional[str]) -> Optional[str]:
        return normalize_optional_phone(v)


class ShoppingSessionRead(BaseModel):
    id: int
    session_code: str
    user_id: int
    is_guest: bool
    cart_id: Optional[str] = None
    order_id: Optional[int] = None
    order_number: Optional[str] = None
    order_status: Optional[str] = None
    order_payment_status: Optional[str] = None
    order_total: Optional[float] = None
    cart_item_count: int = 0
    cart_total: float = 0.0
    status: str
    started_at: datetime
    last_activity_at: datetime
    expires_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class GuestLinkRequest(BaseModel):
    guest_token: str

    @field_validator("guest_token")
    @classmethod
    def non_empty_token(cls, v: str) -> str:
        s = v.strip().removeprefix("Bearer ").strip()
        if not s:
            raise ValueError("guest_token is required.")
        return s


class GuestLinkResponse(BaseModel):
    linked_orders: int
    linked_payments: int
    linked_sessions: int
    linked_carts: int
    merged_items: int
    active_cart_id: Optional[str] = None
    message: str


class AdminCustomerSummary(BaseModel):
    user_id: int
    username: str
    display_name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    is_guest: bool
    is_active: bool
    created_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    sessions_count: int = 0
    active_sessions_count: int = 0
    orders_count: int = 0
    payments_count: int = 0
    active_cart_items: int = 0
    demo_spend: float = 0.0


class AdminTimelineEvent(BaseModel):
    timestamp: datetime
    event_type: str
    title: str
    detail: str
    reference: Optional[str] = None


class AdminCartSummary(BaseModel):
    cart_id: str
    owner_user_id: Optional[int] = None
    owner_username: Optional[str] = None
    owner_display_name: Optional[str] = None
    is_guest: bool = False
    status: str
    session_code: Optional[str] = None
    session_status: Optional[str] = None
    item_count: int
    subtotal: float
    total_amount: float
    items: List[dict] = []
    updated_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class AdminCustomerDetail(BaseModel):
    customer: AdminCustomerSummary
    sessions: List[ShoppingSessionRead]
    carts: List[AdminCartSummary]
    orders: List[dict]
    payments: List[dict]
    timeline: List[AdminTimelineEvent]
