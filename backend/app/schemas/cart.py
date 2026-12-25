from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, StrictInt, computed_field
from app.core.money import calc_basket_totals, calc_line_total


class CartItemCreate(BaseModel):
    barcode: str
    quantity: StrictInt = Field(default=1, gt=0)


class CartItemUpdate(BaseModel):
    # Zero is kept as an intentional item-removal shorthand used by the customer UI.
    quantity: StrictInt = Field(..., ge=0)


class CartItemRead(BaseModel):
    id: int
    product_id: int
    product_barcode: str
    product_name: str
    unit_price: float
    quantity: int
    category: str = "General"
    icon: str = "📦"
    stock_qty: Optional[int] = None

    @computed_field
    @property
    def total_price(self) -> float:
        return calc_line_total(self.unit_price, self.quantity)

    model_config = ConfigDict(from_attributes=True)


class CartRead(BaseModel):
    id: str
    customer_identifier: Optional[str] = None
    status: str = "ACTIVE"
    items: List[CartItemRead] = []

    @computed_field
    @property
    def item_count(self) -> int:
        return sum(item.quantity for item in self.items)

    @computed_field
    @property
    def subtotal(self) -> float:
        sub, _, _, _ = calc_basket_totals((i.unit_price, i.quantity) for i in self.items)
        return sub

    @computed_field
    @property
    def tax_amount(self) -> float:
        _, tax, _, _ = calc_basket_totals((i.unit_price, i.quantity) for i in self.items)
        return tax

    @computed_field
    @property
    def discount_amount(self) -> float:
        _, _, disc, _ = calc_basket_totals((i.unit_price, i.quantity) for i in self.items)
        return disc

    @computed_field
    @property
    def total_amount(self) -> float:
        _, _, _, total = calc_basket_totals((i.unit_price, i.quantity) for i in self.items)
        return total

    model_config = ConfigDict(from_attributes=True)
