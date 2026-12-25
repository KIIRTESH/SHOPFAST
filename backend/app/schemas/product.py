from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator
from typing import Optional


class ProductBase(BaseModel):
    barcode: str
    name: str
    description: Optional[str] = None
    price: float
    category: str = "General"
    icon: str = "📦"
    stock_qty: int = 100
    initial_stock_qty: int = 100


class ProductCreate(ProductBase):
    price: float = Field(..., gt=0.0, allow_inf_nan=False)

    @field_validator("price", mode="before")
    @classmethod
    def reject_bool_price(cls, v):
        if isinstance(v, bool):
            raise ValueError("Price must be a positive number.")
        return v


class ProductRead(ProductBase):
    id: int
    is_active: bool

    @computed_field
    @property
    def stock(self) -> int:
        return self.stock_qty

    @computed_field
    @property
    def stock_change(self) -> int:
        return self.stock_qty - self.initial_stock_qty
    
    model_config = ConfigDict(from_attributes=True)
