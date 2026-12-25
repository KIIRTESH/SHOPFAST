from datetime import datetime
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from typing import Optional, Literal
from app.schemas.customer import normalize_optional_email, normalize_optional_phone


class RegisterRequest(BaseModel):
    username: str
    display_name: str
    pin: str
    email: Optional[str] = None
    phone: Optional[str] = None
    guest_token: Optional[str] = None

    @field_validator("email")
    @classmethod
    def email_valid(cls, v: Optional[str]) -> Optional[str]:
        return normalize_optional_email(v)

    @field_validator("phone")
    @classmethod
    def phone_valid(cls, v: Optional[str]) -> Optional[str]:
        return normalize_optional_phone(v)

    @field_validator("username")
    @classmethod
    def username_valid(cls, v: str) -> str:
        v = v.strip().lower()
        if len(v) < 3 or len(v) > 32:
            raise ValueError("Username must be 3–32 characters.")
        if not v.replace("_", "").replace(".", "").isalnum():
            raise ValueError("Username may only contain letters, numbers, underscores, and dots.")
        return v

    @field_validator("display_name")
    @classmethod
    def display_name_valid(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 2 or len(v) > 64:
            raise ValueError("Display name must be 2–64 characters.")
        return v

    @field_validator("pin")
    @classmethod
    def pin_valid(cls, v: str) -> str:
        v = v.strip()
        if not v.isdigit() or len(v) < 4 or len(v) > 8:
            raise ValueError("PIN must be 4–8 digits.")
        return v


class LoginRequest(BaseModel):
    username: str
    pin: Optional[str] = None
    password: Optional[str] = None
    portal: Optional[Literal["customer", "staff", "admin"]] = None
    guest_token: Optional[str] = None

    @field_validator("username")
    @classmethod
    def normalize_username(cls, v: str) -> str:
        return v.strip().lower()

    @model_validator(mode="after")
    def resolve_secret(self):
        secret = self.password or self.pin
        if not secret:
            raise ValueError("Password or PIN is required.")
        self.pin = str(secret).strip()
        self.password = self.pin
        return self


class AuthResponse(BaseModel):
    token: str
    access_token: Optional[str] = None
    token_type: str = "bearer"
    user_id: int
    username: str
    display_name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    is_guest: bool = False
    role: str
    counter_number: Optional[str] = None
    expires_at: str  # ISO datetime string
    guest_link_summary: Optional[dict] = None


class UserProfile(BaseModel):
    user_id: int
    username: str
    display_name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    is_guest: bool = False
    role: str
    counter_number: Optional[str] = None
    created_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class ChangePinRequest(BaseModel):
    current_pin: str
    new_pin: str

    @field_validator("new_pin")
    @classmethod
    def pin_valid(cls, v: str) -> str:
        v = v.strip()
        if not v.isdigit() or len(v) < 4 or len(v) > 8:
            raise ValueError("PIN must be 4–8 digits.")
        return v

