"""Exact Decimal monetary storage TypeDecorator, integer-paise helpers, and GST rounding rules.

NOTE ON TAX COMPLIANCE (`BUG-IND-007`):
SHOPFAST currently uses a clearly labelled flat 5% simulated demo GST rule across all items
with no HSN/per-SKU GST rate classification. It must NOT be presented as a legally validated
multi-rate tax invoice until verified SKU tax metadata and finance approval are configured.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable, Optional, Tuple
import math

from sqlalchemy import Numeric, TypeDecorator

GST_RATE = Decimal("0.05")
PROMO_DISCOUNT = Decimal("15.00")
PROMO_MIN_SUBTOTAL = Decimal("50.00")
ZERO_MONEY = Decimal("0.00")
TAX_MODE_DEMO = "DEMO_FLAT_5PCT_SIMULATED"


def to_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value if value is not None else 0))


def quantize_money(value: object) -> Decimal:
    return to_decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def to_paise(value: object) -> int:
    return int((to_decimal(value) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_paise(paise: int) -> Decimal:
    return (Decimal(int(paise)) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def parse_money(raw: object) -> Decimal:
    """Strictly parse CSV/API decimal price text into quantized positive-safe Decimal."""
    if isinstance(raw, bool):
        raise ValueError("Price cannot be boolean.")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ValueError("Price must be finite.")
    text = str(raw).strip()
    if not text:
        raise ValueError("Price cannot be empty.")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Invalid decimal monetary value.") from exc
    if not dec.is_finite():
        raise ValueError("Price must be finite.")
    return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def sum_money(values: Iterable[object]) -> Decimal:
    total = ZERO_MONEY
    for v in values:
        total += quantize_money(v)
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_money(value: object) -> str:
    return f"{quantize_money(value):.2f}"


def round_money(value: object) -> float:
    return float(quantize_money(value))


def divide_money(total: object, count: int) -> Optional[float]:
    if not count or count <= 0:
        return None
    return float((quantize_money(total) / Decimal(int(count))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def calc_line_total_decimal(unit_price: object, quantity: int) -> Decimal:
    qty = max(0, int(quantity))
    return (to_decimal(unit_price) * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calc_basket_totals_decimal(items: Iterable[Tuple[object, int]]) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return exact Decimal (subtotal, tax_amount, discount_amount, total_amount) using commercial half-up GST rounding."""
    sub = ZERO_MONEY
    total_units = 0
    for price, qty in items:
        q = int(qty)
        total_units += q
        line = (to_decimal(price) * q).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        sub += line
    sub = sub.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    tax = (sub * GST_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if sub > ZERO_MONEY else ZERO_MONEY
    disc = PROMO_DISCOUNT if (total_units > 0 and sub > PROMO_MIN_SUBTOTAL) else ZERO_MONEY
    total = max(ZERO_MONEY, (sub + tax - disc).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return sub, tax, disc, total


def calc_line_total(unit_price: object, quantity: int) -> float:
    return float(calc_line_total_decimal(unit_price, quantity))


def calc_basket_totals(items: Iterable[Tuple[object, int]]) -> Tuple[float, float, float, float]:
    """Return (subtotal, tax_amount, discount_amount, total_amount) for JSON API serialization."""
    sub, tax, disc, total = calc_basket_totals_decimal(items)
    return float(sub), float(tax), float(disc), float(total)


class MoneyNumeric(TypeDecorator):
    """Exact base-10 NUMERIC(12, 2) SQL column returning Decimal('0.01') without float drift."""

    impl = Numeric(12, 2)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return quantize_money(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return quantize_money(value)
