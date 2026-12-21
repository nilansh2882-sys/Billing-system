from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from billing_app.models import CatalogEntry, Invoice, InvoiceLine
from billing_app.repository import BillingRepository
from billing_app.services import CatalogImportService, InvoiceExportService, ValidationError


class ImportExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.repository = BillingRepository(self.directory / "billing.sqlite3")
        self.importer = CatalogImportService(self.repository)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_csv_named_columns_can_be_reordered(self) -> None:
        path = self.directory / "products.csv"
        path.write_text("Price,Product,Category\n12.50,bolt,Hardware\n", encoding="utf-8")
        preview = self.importer.preview(path)
        self.assertEqual(preview.entries, (CatalogEntry("Hardware", "bolt", Decimal("12.50")),))
        result = self.importer.apply(preview, "merge")
        self.assertEqual((result.inserted, result.updated, result.skipped), (1, 0, 0))

    def test_headerless_csv_and_invalid_rows_are_reported(self) -> None:
        path = self.directory / "products.csv"
        path.write_text(
            "Hardware,bolt,12.50\nHardware,nail,-2\nHardware,bolt,15\nHardware,bearing,Infinity\n",
            encoding="utf-8",
        )
        preview = self.importer.preview(path)
        self.assertEqual(len(preview.entries), 1)
        self.assertEqual(len(preview.issues), 3)
        result = self.importer.apply(preview, "merge")
        self.assertEqual(result.skipped, 3)

    def test_text_export_is_unique_and_does_not_overwrite(self) -> None:
        invoice = Invoice(
            1,
            "INV-0001",
            "2026-12-22T10:00:00+05:30",
            "Buyer",
            "",
            (InvoiceLine("hardware", "bolt", Decimal("10.00"), 2, Decimal("20.00")),),
            Decimal("20.00"),
            Decimal("18"),
            Decimal("3.60"),
            Decimal("23.60"),
        )
        exporter = InvoiceExportService(self.directory / "bills")
        path = exporter.export(invoice)
        self.assertIn("Grand total: INR 23.60", path.read_text(encoding="utf-8"))
        self.assertEqual(exporter.export(invoice), path)
        path.write_text("do not replace", encoding="utf-8")
        with self.assertRaises(ValidationError):
            exporter.export(invoice)
        self.assertEqual(path.read_text(encoding="utf-8"), "do not replace")

    def test_export_rejects_untrusted_filename(self) -> None:
        invoice = Invoice(
            1,
            "../../outside",
            "2026-12-22",
            "",
            "",
            (),
            Decimal("0.00"),
            Decimal("18"),
            Decimal("0.00"),
            Decimal("0.00"),
        )
        exporter = InvoiceExportService(self.directory / "bills")
        with self.assertRaises(ValidationError):
            exporter.export(invoice)


if __name__ == "__main__":
    unittest.main()
