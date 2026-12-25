from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.models.counter import COUNTER_OPERATIONAL_STATUSES
from app.models.user import STAFF_AVAILABILITY_STATUSES


class StaffAvailabilityUpdateRequest(BaseModel):
    availability_status: str

    @field_validator("availability_status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        val = (v or "").strip().upper()
        if val not in STAFF_AVAILABILITY_STATUSES:
            raise ValueError(f"availability_status must be one of: {', '.join(STAFF_AVAILABILITY_STATUSES)}")
        return val


class CounterAssignRequest(BaseModel):
    counter_number: str
    reason: str = Field(..., min_length=3, max_length=255)


class OrderAssignmentLogRead(BaseModel):
    id: int
    order_id: int
    order_number: str
    from_counter_number: Optional[str] = None
    to_counter_number: Optional[str] = None
    action: str
    reason: str
    performed_by_username: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class QueueOrderEntry(BaseModel):
    queue_position: int
    order_number: str
    customer_identifier: str
    assigned_counter_number: str
    payment_status: str
    payment_mode: str = "DEMO"
    payment_reference: Optional[str] = None
    verification_status: str
    items_count: int
    total_amount: float
    waiting_seconds: int
    estimated_effort_seconds: float
    priority_score: float
    priority_reason: str
    assigned_at: Optional[datetime] = None
    accepted_at: Optional[datetime] = None
    assignment_reason: Optional[str] = None
    created_at: datetime
