"""SQLite persistence for products, settings, invoice history, and backups."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Iterator

from .models import BillingSettings, CartLine, CatalogEntry, Invoice, InvoiceLine, Product

SCHEMA_VERSION = 4


class DraftConsumedError(RuntimeError):
    """A browser draft was already saved or discarded by another request."""


class BillingRepository:
    def __init__(self, path: str | Path, *, initialize: bool = True) -> None:
        self.path = Path(path)
        if initialize:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connection() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database version {version} is newer than this application supports."
                )
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY,
                    category TEXT NOT NULL,
                    category_key TEXT NOT NULL,
                    name TEXT NOT NULL,
                    name_key TEXT NOT NULL,
                    unit_price TEXT NOT NULL CHECK (CAST(unit_price AS REAL) > 0),
                    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    UNIQUE(category_key, name_key)
                );
                CREATE TABLE IF NOT EXISTS app_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invoice_counter (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    next_value INTEGER NOT NULL CHECK (next_value > 0)
                );
                INSERT OR IGNORE INTO invoice_counter(id, next_value) VALUES (1, 1);
                CREATE TABLE IF NOT EXISTS invoices (
                    id INTEGER PRIMARY KEY,
                    number TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    customer_phone TEXT NOT NULL,
                    subtotal TEXT NOT NULL,
                    tax_rate TEXT NOT NULL,
                    tax TEXT NOT NULL,
                    grand_total TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'INR',
                    business_name TEXT NOT NULL DEFAULT '',
                    business_address TEXT NOT NULL DEFAULT '',
                    business_phone TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS invoices_created_at_idx
                    ON invoices(created_at DESC);
                CREATE INDEX IF NOT EXISTS invoices_customer_idx
                    ON invoices(customer_name COLLATE NOCASE);
                CREATE TABLE IF NOT EXISTS invoice_lines (
                    id INTEGER PRIMARY KEY,
                    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
                    category TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    unit_price TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK (quantity > 0),
                    line_total TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS draft_carts (
                    id TEXT PRIMARY KEY,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS draft_lines (
                    draft_id TEXT NOT NULL REFERENCES draft_carts(id) ON DELETE CASCADE,
                    product_id INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    unit_price TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK (quantity > 0),
                    PRIMARY KEY(draft_id, product_id)
                );
                """
            )
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(invoices)").fetchall()
            }
            for name, definition in (
                ("currency", "TEXT NOT NULL DEFAULT 'INR'"),
                ("business_name", "TEXT NOT NULL DEFAULT ''"),
                ("business_address", "TEXT NOT NULL DEFAULT ''"),
                ("business_phone", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in columns:
                    connection.execute(f"ALTER TABLE invoices ADD COLUMN {name} {definition}")
            product_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(products)").fetchall()
            }
            if "active" not in product_columns:
                connection.execute("ALTER TABLE products ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
            used_numbers = connection.execute(
                "SELECT number FROM invoices WHERE number LIKE 'INV-%'"
            ).fetchall()
            used_values = [
                int(match.group(1))
                for row in used_numbers
                if (match := re.fullmatch(r"INV-([0-9]+)", row["number"])) is not None
            ]
            required_next = max(used_values, default=0) + 1
            connection.execute(
                "UPDATE invoice_counter SET next_value = MAX(next_value, ?) WHERE id = 1",
                (required_next,),
            )
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def seed_catalog_once(self, entries: Iterable[CatalogEntry]) -> bool:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT setting_value FROM app_settings WHERE setting_key = 'catalog_seeded'"
            ).fetchone()
            if row:
                return False
            has_products = connection.execute(
                "SELECT 1 FROM products WHERE active = 1 LIMIT 1"
            ).fetchone() is not None
            if not has_products:
                for entry in entries:
                    self._upsert_product(connection, entry)
            connection.execute(
                "INSERT INTO app_settings(setting_key, setting_value) VALUES ('catalog_seeded', '1')"
            )
            return not has_products

    @staticmethod
    def _key(value: str) -> str:
        return " ".join(value.split()).casefold()

    @classmethod
    def _upsert_product(cls, connection: sqlite3.Connection, entry: CatalogEntry) -> None:
        connection.execute(
            """INSERT INTO products(category, category_key, name, name_key, unit_price, active)
               VALUES (?, ?, ?, ?, ?, 1)
               ON CONFLICT(category_key, name_key) DO UPDATE SET
                   category = excluded.category,
                   name = excluded.name,
                   unit_price = excluded.unit_price,
                   active = 1""",
            (
                entry.category,
                cls._key(entry.category),
                entry.name,
                cls._key(entry.name),
                str(entry.unit_price),
            ),
        )

    def list_categories(self) -> list[str]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT category FROM products WHERE active = 1 ORDER BY category COLLATE NOCASE"
            ).fetchall()
        return [row[0] for row in rows]

    def list_products(self, category: str | None = None, query: str = "") -> list[Product]:
        sql = "SELECT id, category, name, unit_price FROM products"
        where: list[str] = ["active = 1"]
        values: list[str] = []
        if category:
            where.append("category_key = ?")
            values.append(self._key(category))
        if query.strip():
            where.append("name LIKE ? ESCAPE '\\'")
            escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            values.append(f"%{escaped}%")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY name COLLATE NOCASE"
        with self._connection() as connection:
            rows = connection.execute(sql, values).fetchall()
        return [Product(row["id"], row["category"], row["name"], Decimal(row["unit_price"])) for row in rows]

    def apply_catalog(self, entries: Iterable[CatalogEntry], mode: str) -> tuple[int, int]:
        if mode not in {"merge", "replace"}:
            raise ValueError("Import mode must be 'merge' or 'replace'.")
        entry_list = list(entries)
        inserted = updated = 0
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if mode == "replace":
                # Retain tombstones so IDs used by open browser drafts cannot be reused.
                connection.execute("UPDATE products SET active = 0")
            for entry in entry_list:
                existed = connection.execute(
                    "SELECT active FROM products WHERE category_key = ? AND name_key = ?",
                    (self._key(entry.category), self._key(entry.name)),
                ).fetchone()
                self._upsert_product(connection, entry)
                if existed and existed["active"]:
                    updated += 1
                else:
                    inserted += 1
        return inserted, updated

    def get_draft_lines(self, draft_id: str) -> tuple[CartLine, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT product_id, category, product_name, unit_price, quantity
                   FROM draft_lines WHERE draft_id = ? ORDER BY rowid""",
                (draft_id,),
            ).fetchall()
        return tuple(
            CartLine(
                row["product_id"],
                row["category"],
                row["product_name"],
                Decimal(row["unit_price"]),
                row["quantity"],
            )
            for row in rows
        )

    def save_draft_lines(self, draft_id: str, lines: Iterable[CartLine]) -> None:
        line_list = list(lines)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT INTO draft_carts(id, updated_at) VALUES (?, ?)
                   ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at""",
                (draft_id, now),
            )
            connection.execute("DELETE FROM draft_lines WHERE draft_id = ?", (draft_id,))
            connection.executemany(
                """INSERT INTO draft_lines
                   (draft_id, product_id, category, product_name, unit_price, quantity)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        draft_id,
                        line.product_id,
                        line.category,
                        line.product_name,
                        str(line.unit_price),
                        line.quantity,
                    )
                    for line in line_list
                ],
            )

    def delete_draft(self, draft_id: str) -> None:
        with self._connection() as connection:
            connection.execute("DELETE FROM draft_carts WHERE id = ?", (draft_id,))

    def prune_drafts(self, older_than: str) -> int:
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM draft_carts WHERE updated_at < ?", (older_than,))
            return cursor.rowcount

    def get_settings(self) -> BillingSettings:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT setting_key, setting_value FROM app_settings"
            ).fetchall()
        values = {row["setting_key"]: row["setting_value"] for row in rows}
        try:
            tax_rate = Decimal(values.get("tax_rate", "18"))
            if not tax_rate.is_finite() or not Decimal("0") <= tax_rate <= Decimal("100"):
                tax_rate = Decimal("18")
        except Exception:
            tax_rate = Decimal("18")
        currency = values.get("currency", "INR").strip().upper() or "INR"
        if len(currency) != 3 or not currency.isalpha():
            currency = "INR"
        return BillingSettings(
            tax_rate=tax_rate,
            currency=currency,
            business_name=values.get("business_name", ""),
            business_address=values.get("business_address", ""),
            business_phone=values.get("business_phone", ""),
        )

    def save_settings(self, settings: BillingSettings) -> None:
        values = {
            "tax_rate": str(settings.tax_rate),
            "currency": settings.currency,
            "business_name": settings.business_name,
            "business_address": settings.business_address,
            "business_phone": settings.business_phone,
        }
        with self._connection() as connection:
            connection.executemany(
                """INSERT INTO app_settings(setting_key, setting_value) VALUES (?, ?)
                   ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value""",
                values.items(),
            )

    def save_invoice(
        self,
        *,
        created_at: datetime,
        customer_name: str,
        customer_phone: str,
        lines: tuple[InvoiceLine, ...],
        subtotal: Decimal,
        tax_rate: Decimal,
        tax: Decimal,
        grand_total: Decimal,
        settings: BillingSettings,
        draft_id: str | None = None,
    ) -> Invoice:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if draft_id is not None:
                exists = connection.execute(
                    "SELECT 1 FROM draft_carts WHERE id = ?", (draft_id,)
                ).fetchone()
                if exists is None:
                    raise DraftConsumedError("This draft has already been saved or expired. Start a new invoice.")
            next_value = connection.execute(
                "SELECT next_value FROM invoice_counter WHERE id = 1"
            ).fetchone()[0]
            number = f"INV-{next_value:04d}"
            connection.execute(
                "UPDATE invoice_counter SET next_value = ? WHERE id = 1", (next_value + 1,)
            )
            cursor = connection.execute(
                """INSERT INTO invoices
                   (number, created_at, customer_name, customer_phone, subtotal, tax_rate, tax,
                    grand_total, currency, business_name, business_address, business_phone)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    number,
                    created_at.isoformat(timespec="seconds"),
                    customer_name,
                    customer_phone,
                    str(subtotal),
                    str(tax_rate),
                    str(tax),
                    str(grand_total),
                    settings.currency,
                    settings.business_name,
                    settings.business_address,
                    settings.business_phone,
                ),
            )
            invoice_id = int(cursor.lastrowid)
            connection.executemany(
                """INSERT INTO invoice_lines
                   (invoice_id, category, product_name, unit_price, quantity, line_total)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        invoice_id,
                        line.category,
                        line.product_name,
                        str(line.unit_price),
                        line.quantity,
                        str(line.line_total),
                    )
                    for line in lines
                ],
            )
            if draft_id is not None:
                connection.execute("DELETE FROM draft_carts WHERE id = ?", (draft_id,))
        return Invoice(
            invoice_id,
            number,
            created_at.isoformat(timespec="seconds"),
            customer_name,
            customer_phone,
            lines,
            subtotal,
            tax_rate,
            tax,
            grand_total,
            settings.currency,
            settings.business_name,
            settings.business_address,
            settings.business_phone,
        )

    @staticmethod
    def _invoice_from_row(connection: sqlite3.Connection, row: sqlite3.Row) -> Invoice:
        line_rows = connection.execute(
            """SELECT category, product_name, unit_price, quantity, line_total
               FROM invoice_lines WHERE invoice_id = ? ORDER BY id""",
            (row["id"],),
        ).fetchall()
        lines = tuple(
            InvoiceLine(
                item["category"],
                item["product_name"],
                Decimal(item["unit_price"]),
                item["quantity"],
                Decimal(item["line_total"]),
            )
            for item in line_rows
        )
        return Invoice(
            row["id"],
            row["number"],
            row["created_at"],
            row["customer_name"],
            row["customer_phone"],
            lines,
            Decimal(row["subtotal"]),
            Decimal(row["tax_rate"]),
            Decimal(row["tax"]),
            Decimal(row["grand_total"]),
            row["currency"],
            row["business_name"],
            row["business_address"],
            row["business_phone"],
        )

    def get_invoice(self, invoice_id: int) -> Invoice | None:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
            return self._invoice_from_row(connection, row) if row else None

    def search_invoices(self, query: str = "", limit: int = 500) -> list[Invoice]:
        query = query.strip()
        with self._connection() as connection:
            if query:
                rows = connection.execute(
                    """SELECT * FROM invoices
                       WHERE number LIKE ? OR customer_name LIKE ? OR customer_phone LIKE ?
                       ORDER BY id DESC LIMIT ?""",
                    (f"%{query}%", f"%{query}%", f"%{query}%", limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM invoices ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [self._invoice_from_row(connection, row) for row in rows]

    def backup_to(self, destination: str | Path) -> Path:
        target = Path(destination)
        if target.resolve() == self.path.resolve():
            raise ValueError("Choose a different file for the backup.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as source:
            with closing(sqlite3.connect(target)) as backup:
                with backup:
                    source.backup(backup)
        return target
