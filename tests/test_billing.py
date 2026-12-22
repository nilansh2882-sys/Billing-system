from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from billing_app.models import BillingSettings, CatalogEntry, calculate_totals
from billing_app.repository import BillingRepository
from billing_app.services import BillingService, ValidationError


class BillingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "billing.sqlite3"
        self.repository = BillingRepository(self.db_path)
        self.service = BillingService(self.repository)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_decimal_rounding_and_tax_exclusive_total(self) -> None:
        self.service.save_settings(BillingSettings(tax_rate=Decimal("18.5")))
        product = self.service.products("main")[0]
        self.service.add_item(product.id, 1)
        subtotal, tax, total = self.service.totals()
        self.assertEqual(subtotal, Decimal("340.00"))
        self.assertEqual(tax, Decimal("62.90"))
        self.assertEqual(total, Decimal("402.90"))
        self.assertEqual(calculate_totals([], Decimal("18")), (Decimal("0.00"),) * 3)

    def test_invalid_quantity_and_settings_are_rejected(self) -> None:
        product = self.service.products("main")[0]
        for quantity in (0, -1, True, 1.5):
            with self.subTest(quantity=quantity), self.assertRaises(ValidationError):
                self.service.add_item(product.id, quantity)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            self.service.save_settings(BillingSettings(tax_rate=Decimal("101")))

    def test_same_name_in_different_categories_is_separate(self) -> None:
        self.repository.apply_catalog(
            [
                CatalogEntry("one", "same", Decimal("10.00")),
                CatalogEntry("two", "same", Decimal("20.00")),
            ],
            "merge",
        )
        products = self.service.products(query="same")
        self.assertEqual(len(products), 2)
        for product in products:
            self.service.add_item(product.id, 1)
        self.assertEqual(len(self.service.cart), 2)
        self.assertEqual(self.service.totals()[0], Decimal("30.00"))

    def test_add_increments_and_update_sets_quantity(self) -> None:
        product = self.service.products("main")[0]
        self.service.add_item(product.id, 2)
        self.service.add_item(product.id, 3)
        self.assertEqual(self.service.cart[0].quantity, 5)
        self.service.update_item(product.id, 4)
        self.assertEqual(self.service.cart[0].quantity, 4)

    def test_catalog_price_change_requires_explicit_cart_readd(self) -> None:
        product = self.service.products("main")[0]
        self.service.add_item(product.id, 2)
        self.repository.apply_catalog(
            [CatalogEntry(product.category, product.name, Decimal("999.00"))], "merge"
        )
        with self.assertRaises(ValidationError):
            self.service.add_item(product.id, 1)
        self.assertEqual(self.service.cart[0].unit_price, product.unit_price)

    def test_invoice_numbers_persist_and_item_snapshots_do_not_change(self) -> None:
        self.service.save_settings(
            BillingSettings(
                tax_rate=Decimal("18.5"),
                business_name="Example Shop",
                business_address="Old address",
            )
        )
        product = self.service.products("main")[0]
        self.service.add_item(product.id, 2)
        first = self.service.save_invoice("Customer", "123")
        self.assertEqual(first.number, "INV-0001")
        self.repository.apply_catalog(
            [CatalogEntry(product.category, product.name, Decimal("999.00"))], "merge"
        )
        saved = self.repository.get_invoice(first.id)
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertEqual(saved.lines[0].unit_price, product.unit_price)
        self.assertEqual(saved.business_name, "Example Shop")
        self.assertEqual(saved.business_address, "Old address")
        reopened_service = BillingService(BillingRepository(self.db_path))
        reopened_service.save_settings(
            BillingSettings(tax_rate=Decimal("5"), business_name="New Shop", business_address="New address")
        )
        saved_again = reopened_service.invoice(first.id)
        assert saved_again is not None
        self.assertEqual(saved_again.business_name, "Example Shop")
        self.assertEqual(saved_again.tax_rate, Decimal("18.5"))
        from billing_app.services import InvoiceExportService

        rendered = InvoiceExportService(Path(self.temp.name) / "bills").render(saved_again)
        self.assertIn("Example Shop", rendered)
        self.assertIn("INR 680.00", rendered)
        self.assertIn("Tax (18.5%)", rendered)

        reopened = reopened_service
        next_product = reopened.products("main")[0]
        reopened.add_item(next_product.id, 1)
        second = reopened.save_invoice()
        self.assertEqual(second.number, "INV-0002")
        self.assertEqual(len(reopened.search_invoices()), 2)

    def test_catalog_merge_and_replace(self) -> None:
        existing = self.service.products("main")[0]
        inserted, updated = self.repository.apply_catalog(
            [
                CatalogEntry(existing.category, existing.name, Decimal("400.00")),
                CatalogEntry("new", "new product", Decimal("5.00")),
            ],
            "merge",
        )
        self.assertEqual((inserted, updated), (1, 1))
        self.assertEqual(self.repository.list_products(existing.category)[0].unit_price, Decimal("400.00"))
        self.repository.apply_catalog([CatalogEntry("only", "one", Decimal("2.00"))], "replace")
        self.assertEqual(self.repository.list_categories(), ["only"])

    def test_first_run_seed_does_not_overwrite_existing_catalog(self) -> None:
        path = Path(self.temp.name) / "existing.sqlite3"
        repository = BillingRepository(path)
        repository.apply_catalog([CatalogEntry("custom", "item", Decimal("7.00"))], "merge")
        BillingService(repository)
        products = repository.list_products()
        self.assertEqual([(item.category, item.name) for item in products], [("custom", "item")])

    def test_database_backup_is_readable(self) -> None:
        backup_path = Path(self.temp.name) / "backup.sqlite3"
        self.repository.backup_to(backup_path)
        backup = BillingRepository(backup_path)
        self.assertEqual(len(backup.list_categories()), len(self.repository.list_categories()))

    def test_schema_v1_is_upgraded_to_invoice_setting_snapshots(self) -> None:
        import sqlite3

        old_path = Path(self.temp.name) / "old.sqlite3"
        with closing(sqlite3.connect(old_path)) as connection:
            with connection:
                connection.executescript(
                    """
                    CREATE TABLE invoices (
                        id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                        customer_name TEXT NOT NULL, customer_phone TEXT NOT NULL, subtotal TEXT NOT NULL,
                        tax_rate TEXT NOT NULL, tax TEXT NOT NULL, grand_total TEXT NOT NULL
                    );
                    INSERT INTO invoices
                        (number, created_at, customer_name, customer_phone, subtotal, tax_rate, tax, grand_total)
                        VALUES ('INV-0007', '2026-12-22T10:00:00+05:30', '', '', '0.00', '18', '0.00', '0.00');
                    PRAGMA user_version = 1;
                    """
                )
        migrated = BillingRepository(old_path)
        with closing(sqlite3.connect(old_path)) as connection:
            names = {row[1] for row in connection.execute("PRAGMA table_info(invoices)")}
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        self.assertTrue({"currency", "business_name", "business_address", "business_phone"} <= names)
        self.assertEqual(version, 4)
        self.assertEqual(migrated.list_categories(), [])
        next_invoice = migrated.save_invoice(
            created_at=datetime.now().astimezone(),
            customer_name="",
            customer_phone="",
            lines=(),
            subtotal=Decimal("0.00"),
            tax_rate=Decimal("18"),
            tax=Decimal("0.00"),
            grand_total=Decimal("0.00"),
            settings=BillingSettings(),
        )
        self.assertEqual(next_invoice.number, "INV-0008")

    def test_browser_draft_isolated_and_survives_catalog_replace(self) -> None:
        first = self.service.products("main")[0]
        self.service.add_item(first.id, 2)
        self.repository.save_draft_lines("browser-a", self.service.cart)
        self.assertEqual(self.repository.get_draft_lines("browser-b"), ())
        self.repository.apply_catalog([CatalogEntry("new", "item", Decimal("8.00"))], "replace")
        draft = self.repository.get_draft_lines("browser-a")
        self.assertEqual(draft[0].product_name, first.name)
        self.assertEqual(draft[0].unit_price, first.unit_price)
        self.assertNotEqual(self.repository.list_products()[0].id, first.id)

    def test_previous_desktop_database_keeps_its_catalog(self) -> None:
        import sqlite3

        legacy_path = Path(self.temp.name) / "desktop.sqlite3"
        with closing(sqlite3.connect(legacy_path)) as connection:
            with connection:
                connection.executescript(
                    """
                    CREATE TABLE products (
                        id INTEGER PRIMARY KEY, category TEXT NOT NULL, category_key TEXT NOT NULL,
                        name TEXT NOT NULL, name_key TEXT NOT NULL, unit_price TEXT NOT NULL,
                        UNIQUE(category_key, name_key)
                    );
                    INSERT INTO products VALUES (1, 'custom', 'custom', 'part', 'part', '7.25');
                    PRAGMA user_version = 2;
                    """
                )
        legacy = BillingRepository(legacy_path)
        BillingService(legacy)
        products = legacy.list_products()
        self.assertEqual([(item.category, item.name, item.unit_price) for item in products], [("custom", "part", Decimal("7.25"))])


if __name__ == "__main__":
    unittest.main()
