"""Billing, import validation, and text export workflows."""

from __future__ import annotations

import csv
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable

from .models import (
    BillingSettings,
    CartLine,
    CatalogEntry,
    Invoice,
    InvoiceLine,
    Product,
    as_decimal,
    calculate_totals,
    money,
)
from .repository import BillingRepository

MAX_QUANTITY = 999_999
DEFAULT_CATALOG = (
    CatalogEntry("main", "aluminium", Decimal("340")),
    CatalogEntry("main", "clip", Decimal("95")),
    CatalogEntry("main", "rubber", Decimal("50")),
    CatalogEntry("main", "jali", Decimal("65")),
    CatalogEntry("hardware", 'chatkani 4"', Decimal("25")),
    CatalogEntry("hardware", 'chatkani 6"', Decimal("30")),
    CatalogEntry("hardware", 'handle 6"', Decimal("30")),
    CatalogEntry("hardware", 'handle 8"', Decimal("35")),
    CatalogEntry("hardware", "screw 75x8", Decimal("250")),
    CatalogEntry("hardware", "screw 75x6", Decimal("230")),
    CatalogEntry("hardware", "screw 75x10", Decimal("250")),
    CatalogEntry("hardware", "screw 19x8", Decimal("220")),
    CatalogEntry("hardware", "screw self tapping", Decimal("250")),
    CatalogEntry("hardware", "door closer", Decimal("750")),
    CatalogEntry("hardware", "lock 25 mm", Decimal("60")),
    CatalogEntry("hardware", "bearing", Decimal("15")),
    CatalogEntry("hardware", "bearing set", Decimal("200")),
    CatalogEntry("sheet", "ivory", Decimal("33")),
    CatalogEntry("sheet", "brown", Decimal("33")),
    CatalogEntry("sheet", "wooden", Decimal("45")),
)


class ValidationError(ValueError):
    """A message suitable for display to the user."""


@dataclass(frozen=True)
class ImportIssue:
    row_number: int
    message: str


@dataclass(frozen=True)
class ImportPreview:
    entries: tuple[CatalogEntry, ...]
    issues: tuple[ImportIssue, ...]
    source: str


@dataclass(frozen=True)
class ImportResult:
    inserted: int
    updated: int
    skipped: int


class BillingService:
    def __init__(self, repository: BillingRepository, *, seed_catalog: bool = True) -> None:
        self.repository = repository
        if seed_catalog:
            self.repository.seed_catalog_once(DEFAULT_CATALOG)
        self.settings = repository.get_settings()
        self._cart: dict[int, CartLine] = {}

    @property
    def cart(self) -> tuple[CartLine, ...]:
        return tuple(self._cart.values())

    def restore_cart(self, lines: Iterable[CartLine]) -> None:
        """Load a server-stored draft while preserving its quoted item prices."""
        restored: dict[int, CartLine] = {}
        for line in lines:
            quantity = self._validate_quantity(line.quantity)
            if isinstance(line.product_id, bool) or not isinstance(line.product_id, int) or line.product_id <= 0:
                raise ValidationError("Draft contains an invalid product identifier.")
            category = _clean_text(line.category, "Category", 120)
            product_name = _clean_text(line.product_name, "Product", 160)
            unit_price = money(line.unit_price)
            if not category or not product_name or unit_price <= 0:
                raise ValidationError("Draft contains an invalid product row.")
            if line.product_id in restored:
                raise ValidationError("Draft contains a duplicate product row.")
            restored[line.product_id] = CartLine(
                line.product_id, category, product_name, unit_price, quantity
            )
        self._cart = restored

    def categories(self) -> list[str]:
        return self.repository.list_categories()

    def products(self, category: str | None = None, query: str = "") -> list[Product]:
        return self.repository.list_products(category, query)

    def _validate_quantity(self, quantity: int) -> int:
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise ValidationError("Quantity must be a whole number.")
        if not 1 <= quantity <= MAX_QUANTITY:
            raise ValidationError(f"Quantity must be between 1 and {MAX_QUANTITY:,}.")
        return quantity

    def add_item(self, product_id: int, quantity: int) -> None:
        quantity = self._validate_quantity(quantity)
        matches = [product for product in self.products() if product.id == product_id]
        if not matches:
            raise ValidationError("That product is no longer in the catalog. Refresh the selection.")
        product = matches[0]
        existing = self._cart.get(product_id)
        if existing and existing.unit_price != product.unit_price:
            raise ValidationError(
                "This product's catalog price changed during the draft. Remove the cart row, then add it again."
            )
        total_quantity = quantity + (existing.quantity if existing else 0)
        if total_quantity > MAX_QUANTITY:
            raise ValidationError(f"Quantity cannot exceed {MAX_QUANTITY:,}.")
        self._cart[product_id] = CartLine(
            product.id,
            product.category,
            product.name,
            product.unit_price,
            total_quantity,
        )

    def update_item(self, product_id: int, quantity: int) -> None:
        quantity = self._validate_quantity(quantity)
        existing = self._cart.get(product_id)
        if existing is None:
            raise ValidationError("Select a cart item to update.")
        self._cart[product_id] = CartLine(
            existing.product_id,
            existing.category,
            existing.product_name,
            existing.unit_price,
            quantity,
        )

    def remove_item(self, product_id: int) -> None:
        self._cart.pop(product_id, None)

    def clear_cart(self) -> None:
        self._cart.clear()

    def totals(self) -> tuple[Decimal, Decimal, Decimal]:
        return calculate_totals(self.cart, self.settings.tax_rate)

    def save_settings(self, settings: BillingSettings) -> None:
        try:
            tax_rate = as_decimal(settings.tax_rate)
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("Tax rate must be a valid number from 0 to 100.") from exc
        if not Decimal("0") <= tax_rate <= Decimal("100"):
            raise ValidationError("Tax rate must be between 0 and 100 percent.")
        currency = settings.currency.strip().upper()
        if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            raise ValidationError("Currency must be a three-letter code, such as INR.")
        cleaned = BillingSettings(
            tax_rate=tax_rate,
            currency=currency,
            business_name=_clean_text(settings.business_name, "Business name", 120),
            business_address=_clean_text(settings.business_address, "Business address", 240),
            business_phone=_clean_text(settings.business_phone, "Business phone", 80),
        )
        self.repository.save_settings(cleaned)
        self.settings = cleaned

    def save_invoice(
        self,
        customer_name: str = "",
        customer_phone: str = "",
        *,
        draft_id: str | None = None,
    ) -> Invoice:
        if not self._cart:
            raise ValidationError("Add at least one item before saving the invoice.")
        customer_name = _clean_text(customer_name, "Customer name", 120)
        customer_phone = _clean_text(customer_phone, "Customer phone", 80)
        lines = tuple(
            InvoiceLine(
                line.category,
                line.product_name,
                line.unit_price,
                line.quantity,
                line.line_total,
            )
            for line in self.cart
        )
        subtotal, tax, grand_total = calculate_totals(self.cart, self.settings.tax_rate)
        return self.repository.save_invoice(
            created_at=datetime.now().astimezone(),
            customer_name=customer_name,
            customer_phone=customer_phone,
            lines=lines,
            subtotal=subtotal,
            tax_rate=self.settings.tax_rate,
            tax=tax,
            grand_total=grand_total,
            settings=self.settings,
            draft_id=draft_id,
        )

    def search_invoices(self, query: str = "") -> list[Invoice]:
        return self.repository.search_invoices(query)

    def invoice(self, invoice_id: int) -> Invoice | None:
        return self.repository.get_invoice(invoice_id)

    def backup_database(self, destination: str | Path) -> Path:
        return self.repository.backup_to(destination)


def _clean_text(value: str, field: str, max_length: int) -> str:
    cleaned = " ".join(str(value).split())
    if len(cleaned) > max_length:
        raise ValidationError(f"{field} must be {max_length} characters or fewer.")
    return cleaned


class CatalogImportService:
    def __init__(self, repository: BillingRepository) -> None:
        self.repository = repository

    def preview(self, path: str | Path) -> ImportPreview:
        source = Path(path)
        suffix = source.suffix.casefold()
        if suffix == ".csv":
            rows = self._csv_rows(source)
        elif suffix == ".xlsx":
            rows = self._xlsx_rows(source)
        elif suffix == ".xls":
            rows = self._xls_rows(source)
        else:
            raise ValidationError("Choose a CSV, XLSX, or XLS catalog file.")
        return self._validate_rows(rows, source.name)

    @staticmethod
    def _csv_rows(path: Path) -> list[tuple[int, list[object]]]:
        try:
            with path.open("r", newline="", encoding="utf-8-sig") as stream:
                rows = list(csv.reader(stream))
        except (OSError, UnicodeError, csv.Error) as exc:
            raise ValidationError(f"Could not read the CSV file: {exc}") from exc
        if not rows:
            raise ValidationError("The selected file is empty.")
        first = [str(cell).strip().casefold() for cell in rows[0]]
        required = {"category", "product", "price"}
        recognized = required.intersection(first)
        if recognized and not required.issubset(first):
            raise ValidationError("CSV headers must include Category, Product, and Price.")
        if required.issubset(first):
            index = {name: first.index(name) for name in required}
            return [
                (number, [row[index["category"]], row[index["product"]], row[index["price"]]])
                for number, row in enumerate(rows[1:], start=2)
            ]
        return [(number, row) for number, row in enumerate(rows, start=1)]

    @staticmethod
    def _xlsx_rows(path: Path) -> list[tuple[int, list[object]]]:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ValidationError(
                "XLSX support is optional. Install it with: pip install .[excel]"
            ) from exc
        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
            sheet = workbook.active
            rows = [(number, list(row)) for number, row in enumerate(sheet.iter_rows(values_only=True), start=1)]
            workbook.close()
            return CatalogImportService._normalize_excel_rows(rows)
        except Exception as exc:
            raise ValidationError(f"Could not read the XLSX file: {exc}") from exc

    @staticmethod
    def _xls_rows(path: Path) -> list[tuple[int, list[object]]]:
        try:
            import xlrd
        except ImportError as exc:
            raise ValidationError(
                "XLS support is optional. Install it with: pip install .[excel]"
            ) from exc
        try:
            workbook = xlrd.open_workbook(path, on_demand=True)
            sheet = workbook.sheet_by_index(0)
            rows = [(index + 1, sheet.row_values(index)) for index in range(sheet.nrows)]
            workbook.release_resources()
            return CatalogImportService._normalize_excel_rows(rows)
        except Exception as exc:
            raise ValidationError(f"Could not read the XLS file: {exc}") from exc

    @staticmethod
    def _normalize_excel_rows(rows: list[tuple[int, list[object]]]) -> list[tuple[int, list[object]]]:
        if not rows:
            raise ValidationError("The selected file is empty.")
        first = [str(cell or "").strip().casefold() for cell in rows[0][1]]
        required = {"category", "product", "price"}
        recognized = required.intersection(first)
        if recognized and not required.issubset(first):
            raise ValidationError("Spreadsheet headers must include Category, Product, and Price.")
        if required.issubset(first):
            indexes = {name: first.index(name) for name in required}
            return [
                (
                    number,
                    [
                        row[indexes["category"]] if len(row) > indexes["category"] else "",
                        row[indexes["product"]] if len(row) > indexes["product"] else "",
                        row[indexes["price"]] if len(row) > indexes["price"] else "",
                    ],
                )
                for number, row in rows[1:]
            ]
        return rows

    @staticmethod
    def _validate_rows(rows: list[tuple[int, list[object]]], source: str) -> ImportPreview:
        entries: list[CatalogEntry] = []
        issues: list[ImportIssue] = []
        seen: set[tuple[str, str]] = set()
        for row_number, row in rows:
            if len(row) < 3:
                issues.append(ImportIssue(row_number, "Expected category, product, and price columns."))
                continue
            try:
                category = _clean_text(str(row[0] or ""), "Category", 120)
                product = _clean_text(str(row[1] or ""), "Product", 160)
            except ValidationError as exc:
                issues.append(ImportIssue(row_number, str(exc)))
                continue
            if not category or not product:
                issues.append(ImportIssue(row_number, "Category and product cannot be blank."))
                continue
            try:
                unit_price = money(as_decimal(row[2]))
            except (InvalidOperation, ValueError):
                issues.append(ImportIssue(row_number, "Price must be a valid finite number."))
                continue
            if unit_price <= 0:
                issues.append(ImportIssue(row_number, "Price must be greater than zero."))
                continue
            key = (" ".join(category.split()).casefold(), " ".join(product.split()).casefold())
            if key in seen:
                issues.append(ImportIssue(row_number, "Duplicate product in this file; first row was kept."))
                continue
            seen.add(key)
            entries.append(CatalogEntry(category, product, unit_price))
        return ImportPreview(tuple(entries), tuple(issues), source)

    def apply(self, preview: ImportPreview, mode: str) -> ImportResult:
        inserted, updated = self.repository.apply_catalog(preview.entries, mode)
        return ImportResult(inserted, updated, len(preview.issues))


class InvoiceExportService:
    def __init__(self, bills_directory: str | Path) -> None:
        self.bills_directory = Path(bills_directory)

    @staticmethod
    def render(invoice: Invoice) -> str:
        # Invoice settings are snapshots; changing settings later must not rewrite history.
        currency = invoice.currency
        amount = lambda value: f"{currency} {value:,.2f}"
        lines = ["=" * 56]
        lines.append(invoice.business_name or "INVOICE")
        if invoice.business_address:
            lines.append(invoice.business_address)
        if invoice.business_phone:
            lines.append(f"Phone: {invoice.business_phone}")
        try:
            invoice_date = datetime.fromisoformat(invoice.created_at).astimezone().strftime("%d %b %Y, %H:%M")
        except ValueError:
            invoice_date = invoice.created_at
        lines.extend(("=" * 56, f"Invoice: {invoice.number}", f"Date: {invoice_date}"))
        lines.append(f"Customer: {invoice.customer_name or 'N/A'}")
        lines.append(f"Phone: {invoice.customer_phone or 'N/A'}")
        lines.append("-" * 56)
        for line in invoice.lines:
            lines.append(f"{line.category} / {line.product_name}")
            lines.append(
                f"  {line.quantity} x {amount(line.unit_price)} = {amount(line.line_total)}"
            )
        lines.extend(
            (
                "-" * 56,
                f"Subtotal: {amount(invoice.subtotal)}",
                f"Tax ({invoice.tax_rate}%): {amount(invoice.tax)}",
                f"Grand total: {amount(invoice.grand_total)}",
                "=" * 56,
                "",
            )
        )
        return "\n".join(lines)

    def export(self, invoice: Invoice) -> Path:
        if not re.fullmatch(r"INV-[0-9]{4,}", invoice.number):
            raise ValidationError("Invoice number is not valid for a text export.")
        self.bills_directory.mkdir(parents=True, exist_ok=True)
        destination = self.bills_directory / f"{invoice.number}.txt"
        content = self.render(invoice).encode("utf-8")
        if destination.exists():
            try:
                if destination.read_bytes() == content:
                    return destination
            except OSError as exc:
                raise ValidationError(f"Could not read the existing export: {exc}") from exc
            raise ValidationError(f"{destination.name} already exists with different content; it was not overwritten.")
        temporary: Path | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{invoice.number}.", suffix=".tmp", dir=self.bills_directory
            )
            temporary = Path(temporary_name)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # Hard-link creation is atomic and fails when destination already exists.
            os.link(temporary, destination)
            return destination
        except FileExistsError as exc:
            try:
                if destination.read_bytes() == content:
                    return destination
            except OSError:
                pass
            raise ValidationError(
                f"{destination.name} already exists with different content; it was not overwritten."
            ) from exc
        except OSError as exc:
            raise ValidationError(f"Could not export the invoice: {exc}") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
