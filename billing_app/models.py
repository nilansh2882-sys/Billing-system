"""Typed billing values and currency-safe calculation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def as_decimal(value: Decimal | str | int | float) -> Decimal:
    """Convert user or database input without importing binary float noise."""
    if isinstance(value, Decimal):
        result = value
    else:
        result = Decimal(str(value).strip())
    if not result.is_finite():
        raise ValueError("Amount must be a finite number.")
    return result


def money(value: Decimal | str | int | float) -> Decimal:
    try:
        return as_decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Enter a valid monetary amount.") from exc


@dataclass(frozen=True)
class Product:
    id: int
    category: str
    name: str
    unit_price: Decimal


@dataclass(frozen=True)
class CatalogEntry:
    category: str
    name: str
    unit_price: Decimal


@dataclass(frozen=True)
class CartLine:
    product_id: int
    category: str
    product_name: str
    unit_price: Decimal
    quantity: int

    @property
    def line_total(self) -> Decimal:
        return money(self.unit_price * self.quantity)


@dataclass(frozen=True)
class InvoiceLine:
    category: str
    product_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


@dataclass(frozen=True)
class BillingSettings:
    tax_rate: Decimal = Decimal("18")
    currency: str = "INR"
    business_name: str = ""
    business_address: str = ""
    business_phone: str = ""


@dataclass(frozen=True)
class Invoice:
    id: int
    number: str
    created_at: str
    customer_name: str
    customer_phone: str
    lines: tuple[InvoiceLine, ...]
    subtotal: Decimal
    tax_rate: Decimal
    tax: Decimal
    grand_total: Decimal
    currency: str = "INR"
    business_name: str = ""
    business_address: str = ""
    business_phone: str = ""


def calculate_totals(
    lines: tuple[CartLine, ...] | list[CartLine], tax_rate: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    if not lines:
        return ZERO, ZERO, ZERO
    subtotal = money(sum((line.line_total for line in lines), ZERO))
    tax = money(subtotal * tax_rate / Decimal("100"))
    return subtotal, tax, money(subtotal + tax)
