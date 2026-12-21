"""Tkinter user interface for the local billing application."""

from __future__ import annotations

import logging
import tkinter as tk
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .models import BillingSettings, CartLine, Invoice, InvoiceLine
from .repository import BillingRepository
from .services import (
    BillingService,
    CatalogImportService,
    ImportPreview,
    InvoiceExportService,
    ValidationError,
)

LOG = logging.getLogger(__name__)


class BillingSystem:
    def __init__(self, root: tk.Tk, data_directory: Path) -> None:
        self.root = root
        self.data_directory = data_directory
        self.repository = BillingRepository(data_directory / "billing.sqlite3")
        self.billing = BillingService(self.repository)
        self.importer = CatalogImportService(self.repository)
        self.exporter = InvoiceExportService(data_directory / "bills")
        self._saved_invoice: Invoice | None = None
        self._display_products: dict[str, object] = {}

        root.title("Billing System")
        root.geometry("1280x820")
        root.minsize(980, 640)
        root.configure(bg="#f3f5f7")
        self._build()
        self._refresh_categories()
        self._refresh_cart()
        self._refresh_history()
        self._bind_shortcuts()

    def _build(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Header.TLabel", background="#20364b", foreground="white", font=("Segoe UI", 18, "bold"))
        style.configure("Title.TLabel", font=("Segoe UI", 11, "bold"), foreground="#20364b")
        style.configure("Treeview", rowheight=26)
        style.configure("Primary.TButton", padding=(10, 7))

        header = ttk.Frame(self.root, style="Header.TFrame")
        header.pack(fill=tk.X)
        tk.Label(
            header,
            text="Billing System",
            bg="#20364b",
            fg="white",
            font=("Segoe UI", 18, "bold"),
            padx=18,
            pady=12,
        ).pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(header, textvariable=self.status_var, bg="#20364b", fg="#dce6ee", padx=14).pack(side=tk.RIGHT)

        toolbar = ttk.Frame(self.root, padding=(12, 10))
        toolbar.pack(fill=tk.X)
        self.new_button = ttk.Button(toolbar, text="New Invoice", command=self._new_invoice)
        self.new_button.pack(side=tk.LEFT, padx=(0, 6))
        self.save_button = ttk.Button(toolbar, text="Save Invoice", command=self._save_invoice, style="Primary.TButton")
        self.save_button.pack(side=tk.LEFT, padx=6)
        self.export_button = ttk.Button(toolbar, text="Export Text", command=self._export_current, state=tk.DISABLED)
        self.export_button.pack(side=tk.LEFT, padx=6)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        ttk.Button(toolbar, text="Import Catalog", command=self._import_catalog).pack(side=tk.LEFT, padx=6)
        ttk.Button(toolbar, text="Backup Data", command=self._backup_data).pack(side=tk.LEFT, padx=6)
        ttk.Button(toolbar, text="Settings", command=self._open_settings).pack(side=tk.RIGHT, padx=6)

        body = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(0, weight=0, minsize=340)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left = ttk.Frame(body, padding=12, relief=tk.GROOVE)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        customer = ttk.LabelFrame(left, text="Customer", padding=10)
        customer.pack(fill=tk.X, pady=(0, 10))
        customer.columnconfigure(1, weight=1)
        self.customer_name_var = tk.StringVar()
        self.customer_phone_var = tk.StringVar()
        ttk.Label(customer, text="Name").grid(row=0, column=0, sticky="w", pady=4)
        self.customer_name_entry = ttk.Entry(customer, textvariable=self.customer_name_var)
        self.customer_name_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=4)
        ttk.Label(customer, text="Phone").grid(row=1, column=0, sticky="w", pady=4)
        self.customer_phone_entry = ttk.Entry(customer, textvariable=self.customer_phone_var)
        self.customer_phone_entry.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=4)
        self.customer_name_var.trace_add("write", lambda *_: self._refresh_preview())
        self.customer_phone_var.trace_add("write", lambda *_: self._refresh_preview())

        product_frame = ttk.LabelFrame(left, text="Add Item", padding=10)
        product_frame.pack(fill=tk.X, pady=(0, 10))
        product_frame.columnconfigure(1, weight=1)
        self.category_var = tk.StringVar()
        self.search_product_var = tk.StringVar()
        self.product_var = tk.StringVar()
        self.quantity_var = tk.StringVar(value="1")
        self.price_var = tk.StringVar(value="")
        ttk.Label(product_frame, text="Category").grid(row=0, column=0, sticky="w", pady=4)
        self.category_combo = ttk.Combobox(product_frame, textvariable=self.category_var, state="readonly")
        self.category_combo.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=4)
        self.category_combo.bind("<<ComboboxSelected>>", lambda _event: self._refresh_product_choices())
        ttk.Label(product_frame, text="Find product").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(product_frame, textvariable=self.search_product_var).grid(
            row=1, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        self.search_product_var.trace_add("write", lambda *_: self._refresh_product_choices())
        ttk.Label(product_frame, text="Product").grid(row=2, column=0, sticky="w", pady=4)
        self.product_combo = ttk.Combobox(product_frame, textvariable=self.product_var, state="readonly")
        self.product_combo.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=4)
        self.product_combo.bind("<<ComboboxSelected>>", lambda _event: self._fill_price())
        ttk.Label(product_frame, text="Unit price").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Label(product_frame, textvariable=self.price_var).grid(row=3, column=1, sticky="w", padx=(8, 0), pady=4)
        ttk.Label(product_frame, text="Quantity").grid(row=4, column=0, sticky="w", pady=4)
        self.quantity_spin = ttk.Spinbox(product_frame, from_=1, to=999_999, textvariable=self.quantity_var, width=12)
        self.quantity_spin.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=4)
        button_row = ttk.Frame(product_frame)
        button_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(10, 2))
        self.add_button = ttk.Button(button_row, text="Add Item", command=self._add_item)
        self.add_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        self.update_button = ttk.Button(button_row, text="Update Selected", command=self._update_selected)
        self.update_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)
        self.remove_button = ttk.Button(button_row, text="Remove", command=self._remove_selected)
        self.remove_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))
        self.clear_button = ttk.Button(product_frame, text="Clear Cart", command=self._clear_cart)
        self.clear_button.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(5, 0))

        self.notebook = ttk.Notebook(right)
        self.notebook.grid(row=0, column=0, sticky="nsew")
        cart_tab = ttk.Frame(self.notebook, padding=10)
        preview_tab = ttk.Frame(self.notebook, padding=10)
        history_tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(cart_tab, text="Cart")
        self.notebook.add(preview_tab, text="Bill Preview")
        self.notebook.add(history_tab, text="Invoice History")
        cart_tab.columnconfigure(0, weight=1)
        cart_tab.rowconfigure(0, weight=1)
        columns = ("category", "product", "price", "quantity", "total")
        self.cart_table = ttk.Treeview(cart_tab, columns=columns, show="headings", selectmode="browse")
        headings = (("category", "Category", 120), ("product", "Product", 230), ("price", "Unit price", 110), ("quantity", "Qty", 70), ("total", "Line total", 130))
        for key, title, width in headings:
            self.cart_table.heading(key, text=title)
            self.cart_table.column(key, width=width, anchor="w" if key in {"category", "product"} else "e")
        cart_scroll = ttk.Scrollbar(cart_tab, orient=tk.VERTICAL, command=self.cart_table.yview)
        cart_horizontal = ttk.Scrollbar(cart_tab, orient=tk.HORIZONTAL, command=self.cart_table.xview)
        self.cart_table.configure(yscrollcommand=cart_scroll.set, xscrollcommand=cart_horizontal.set)
        self.cart_table.grid(row=0, column=0, sticky="nsew")
        cart_scroll.grid(row=0, column=1, sticky="ns")
        cart_horizontal.grid(row=1, column=0, sticky="ew")
        self.cart_table.bind("<<TreeviewSelect>>", self._select_cart_item)
        self.cart_table.bind("<Delete>", lambda _event: self._remove_selected())

        totals = ttk.LabelFrame(cart_tab, text="Totals", padding=10)
        totals.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        totals.columnconfigure(1, weight=1)
        self.subtotal_var = tk.StringVar()
        self.tax_var = tk.StringVar()
        self.total_var = tk.StringVar()
        ttk.Label(totals, text="Subtotal").grid(row=0, column=0, sticky="w", padx=6, pady=3)
        ttk.Label(totals, textvariable=self.subtotal_var).grid(row=0, column=1, sticky="e", padx=6, pady=3)
        ttk.Label(totals, text="Tax").grid(row=1, column=0, sticky="w", padx=6, pady=3)
        ttk.Label(totals, textvariable=self.tax_var).grid(row=1, column=1, sticky="e", padx=6, pady=3)
        ttk.Label(totals, text="Grand total", style="Title.TLabel").grid(row=2, column=0, sticky="w", padx=6, pady=3)
        ttk.Label(totals, textvariable=self.total_var, style="Title.TLabel").grid(row=2, column=1, sticky="e", padx=6, pady=3)

        preview_tab.columnconfigure(0, weight=1)
        preview_tab.rowconfigure(0, weight=1)
        self.bill_text = tk.Text(preview_tab, wrap=tk.NONE, font=("Consolas", 10), padx=10, pady=10)
        preview_scroll = ttk.Scrollbar(preview_tab, orient=tk.VERTICAL, command=self.bill_text.yview)
        preview_horizontal = ttk.Scrollbar(preview_tab, orient=tk.HORIZONTAL, command=self.bill_text.xview)
        self.bill_text.configure(
            yscrollcommand=preview_scroll.set,
            xscrollcommand=preview_horizontal.set,
            state=tk.DISABLED,
        )
        self.bill_text.grid(row=0, column=0, sticky="nsew")
        preview_scroll.grid(row=0, column=1, sticky="ns")
        preview_horizontal.grid(row=1, column=0, sticky="ew")

        history_tab.columnconfigure(0, weight=1)
        history_tab.rowconfigure(1, weight=1)
        history_top = ttk.Frame(history_tab)
        history_top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        history_top.columnconfigure(1, weight=1)
        ttk.Label(history_top, text="Search invoices").grid(row=0, column=0, padx=(0, 8))
        self.history_query_var = tk.StringVar()
        ttk.Entry(history_top, textvariable=self.history_query_var).grid(row=0, column=1, sticky="ew")
        self.history_query_var.trace_add("write", lambda *_: self._refresh_history())
        self.history_table = ttk.Treeview(
            history_tab,
            columns=("number", "date", "customer", "total"),
            show="headings",
            selectmode="browse",
        )
        for key, title, width in (("number", "Invoice", 130), ("date", "Date", 190), ("customer", "Customer", 220), ("total", "Total", 130)):
            self.history_table.heading(key, text=title)
            self.history_table.column(key, width=width, anchor="e" if key == "total" else "w")
        self.history_table.grid(row=1, column=0, sticky="nsew")
        history_scroll = ttk.Scrollbar(history_tab, orient=tk.VERTICAL, command=self.history_table.yview)
        history_scroll.grid(row=1, column=1, sticky="ns")
        history_horizontal = ttk.Scrollbar(history_tab, orient=tk.HORIZONTAL, command=self.history_table.xview)
        history_horizontal.grid(row=2, column=0, sticky="ew")
        self.history_table.configure(yscrollcommand=history_scroll.set, xscrollcommand=history_horizontal.set)
        self.history_table.bind("<Double-1>", lambda _event: self._view_selected_invoice())
        history_actions = ttk.Frame(history_tab)
        history_actions.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(history_actions, text="View Selected", command=self._view_selected_invoice).pack(side=tk.LEFT)
        ttk.Button(history_actions, text="Export Selected", command=self._export_selected_invoice).pack(side=tk.LEFT, padx=8)

    def _bind_shortcuts(self) -> None:
        self.root.bind_all("<Control-n>", lambda _event: self._new_invoice())
        self.root.bind_all("<Control-N>", lambda _event: self._new_invoice())
        self.root.bind_all("<Control-s>", lambda _event: self._save_invoice())
        self.root.bind_all("<Control-S>", lambda _event: self._save_invoice())
        self.root.bind_all("<Control-Return>", lambda _event: self._add_item())

    def _refresh_categories(self) -> None:
        categories = self.billing.categories()
        self.category_combo.configure(values=categories)
        if categories and self.category_var.get() not in categories:
            self.category_var.set(categories[0])
        self._refresh_product_choices()

    def _refresh_product_choices(self) -> None:
        products = self.billing.products(self.category_var.get() or None, self.search_product_var.get())
        self._display_products = {
            f"{product.name}  ·  {self._format_money(product.unit_price)}": product for product in products
        }
        values = list(self._display_products)
        self.product_combo.configure(values=values)
        if self.product_var.get() not in self._display_products:
            self.product_var.set(values[0] if values else "")
        self._fill_price()

    def _selected_product(self):
        return self._display_products.get(self.product_var.get())

    def _fill_price(self) -> None:
        product = self._selected_product()
        self.price_var.set(self._format_money(product.unit_price) if product else "")

    def _format_money(self, amount: Decimal) -> str:
        return f"{self.billing.settings.currency} {amount:,.2f}"

    def _read_quantity(self) -> int:
        try:
            raw = self.quantity_var.get().strip()
            if not raw or any(char in raw for char in ".eE"):
                raise ValueError
            return int(raw)
        except (ValueError, tk.TclError) as exc:
            raise ValidationError("Quantity must be a whole number greater than zero.") from exc

    def _add_item(self) -> None:
        if self._saved_invoice:
            return
        product = self._selected_product()
        if not product:
            messagebox.showwarning("Select a product", "Choose a product from the catalog first.", parent=self.root)
            return
        try:
            self.billing.add_item(product.id, self._read_quantity())
            self._refresh_cart()
            self.quantity_var.set("1")
            self.status_var.set(f"Added {product.name}")
        except ValidationError as exc:
            messagebox.showwarning("Invalid item", str(exc), parent=self.root)

    def _update_selected(self) -> None:
        selected = self.cart_table.selection()
        if not selected or self._saved_invoice:
            messagebox.showinfo("Update item", "Select a cart row to update.", parent=self.root)
            return
        try:
            self.billing.update_item(int(selected[0]), self._read_quantity())
            self._refresh_cart()
        except (ValidationError, ValueError) as exc:
            messagebox.showwarning("Invalid quantity", str(exc), parent=self.root)

    def _remove_selected(self) -> None:
        selected = self.cart_table.selection()
        if selected and not self._saved_invoice:
            self.billing.remove_item(int(selected[0]))
            self._refresh_cart()

    def _clear_cart(self) -> None:
        if not self.billing.cart or self._saved_invoice:
            return
        if messagebox.askyesno("Clear cart", "Remove all items from this invoice?", parent=self.root):
            self.billing.clear_cart()
            self._refresh_cart()

    def _select_cart_item(self, _event=None) -> None:
        selected = self.cart_table.selection()
        if not selected:
            return
        product_id = int(selected[0])
        line = next((line for line in self.billing.cart if line.product_id == product_id), None)
        if line:
            self.quantity_var.set(str(line.quantity))

    def _refresh_cart(self) -> None:
        for child in self.cart_table.get_children():
            self.cart_table.delete(child)
        for line in self.billing.cart:
            self.cart_table.insert(
                "",
                tk.END,
                iid=str(line.product_id),
                values=(
                    line.category,
                    line.product_name,
                    self._format_money(line.unit_price),
                    line.quantity,
                    self._format_money(line.line_total),
                ),
            )
        subtotal, tax, grand_total = self.billing.totals()
        self.subtotal_var.set(self._format_money(subtotal))
        self.tax_var.set(f"{self._format_money(tax)} ({self.billing.settings.tax_rate}%)")
        self.total_var.set(self._format_money(grand_total))
        self._refresh_preview()

    def _draft_invoice(self) -> Invoice:
        lines = tuple(
            InvoiceLine(line.category, line.product_name, line.unit_price, line.quantity, line.line_total)
            for line in self.billing.cart
        )
        subtotal, tax, grand_total = self.billing.totals()
        from datetime import datetime

        return Invoice(
            0,
            "DRAFT",
            datetime.now().astimezone().isoformat(timespec="seconds"),
            " ".join(self.customer_name_var.get().split()),
            " ".join(self.customer_phone_var.get().split()),
            lines,
            subtotal,
            self.billing.settings.tax_rate,
            tax,
            grand_total,
        )

    def _refresh_preview(self) -> None:
        invoice = self._saved_invoice or self._draft_invoice()
        text = self.exporter.render(invoice)
        self.bill_text.configure(state=tk.NORMAL)
        self.bill_text.delete("1.0", tk.END)
        self.bill_text.insert("1.0", text)
        self.bill_text.configure(state=tk.DISABLED)

    def _save_invoice(self) -> bool:
        if self._saved_invoice:
            messagebox.showinfo("Invoice saved", f"{self._saved_invoice.number} is already saved.", parent=self.root)
            return True
        try:
            invoice = self.billing.save_invoice(self.customer_name_var.get(), self.customer_phone_var.get())
        except ValidationError as exc:
            messagebox.showwarning("Cannot save invoice", str(exc), parent=self.root)
            return False
        except Exception as exc:
            LOG.exception("Invoice database save failed")
            messagebox.showerror("Save failed", f"The invoice could not be saved to history.\n\n{exc}", parent=self.root)
            return False
        self._saved_invoice = invoice
        self.export_button.configure(state=tk.NORMAL)
        self._set_invoice_locked(True)
        self._refresh_preview()
        self._refresh_history()
        try:
            path = self.exporter.export(invoice)
            self.status_var.set(f"Saved {invoice.number}")
            messagebox.showinfo("Invoice saved", f"Saved to history and exported to:\n{path}", parent=self.root)
        except ValidationError as exc:
            LOG.exception("Invoice saved but text export failed")
            self.status_var.set(f"{invoice.number} saved; export needs retry")
            messagebox.showwarning(
                "Invoice saved; export needs retry",
                f"The invoice is safely saved in history, but the text file could not be written.\n\n{exc}\n\nUse Export Text to retry.",
                parent=self.root,
            )
        return True

    def _set_invoice_locked(self, locked: bool) -> None:
        state = tk.DISABLED if locked else tk.NORMAL
        for widget in (
            self.customer_name_entry,
            self.customer_phone_entry,
            self.category_combo,
            self.product_combo,
            self.quantity_spin,
            self.add_button,
            self.update_button,
            self.remove_button,
            self.clear_button,
        ):
            if isinstance(widget, ttk.Combobox):
                widget.configure(state="disabled" if locked else "readonly")
            else:
                widget.configure(state=state)
        self.save_button.configure(state=tk.DISABLED if locked else tk.NORMAL)

    def _new_invoice(self) -> None:
        if not self._saved_invoice and (self.billing.cart or self.customer_name_var.get().strip() or self.customer_phone_var.get().strip()):
            answer = messagebox.askyesnocancel(
                "Start a new invoice?",
                "Save this invoice before starting another? Choose No to discard it.",
                parent=self.root,
            )
            if answer is None:
                return
            if answer and not self._save_invoice():
                return
        self.billing.clear_cart()
        self.customer_name_var.set("")
        self.customer_phone_var.set("")
        self._saved_invoice = None
        self.export_button.configure(state=tk.DISABLED)
        self._set_invoice_locked(False)
        self._refresh_cart()
        self.status_var.set("New invoice")
        self.customer_name_entry.focus_set()

    def _export_current(self) -> None:
        if not self._saved_invoice:
            return
        self._export_invoice(self._saved_invoice)

    def _export_invoice(self, invoice: Invoice) -> None:
        try:
            path = self.exporter.export(invoice)
            self.status_var.set(f"Exported {invoice.number}")
            messagebox.showinfo("Export complete", f"Invoice exported to:\n{path}", parent=self.root)
        except ValidationError as exc:
            messagebox.showwarning("Export failed", str(exc), parent=self.root)

    def _refresh_history(self) -> None:
        if not hasattr(self, "history_table"):
            return
        for child in self.history_table.get_children():
            self.history_table.delete(child)
        try:
            invoices = self.billing.search_invoices(self.history_query_var.get())
        except Exception:
            LOG.exception("Invoice history search failed")
            return
        for invoice in invoices:
            self.history_table.insert(
                "",
                tk.END,
                iid=str(invoice.id),
                values=(invoice.number, _display_date(invoice.created_at), invoice.customer_name or "—", self._format_money(invoice.grand_total)),
            )

    def _selected_history_invoice(self) -> Invoice | None:
        selected = self.history_table.selection()
        if not selected:
            messagebox.showinfo("Invoice history", "Select an invoice first.", parent=self.root)
            return None
        invoice = self.billing.invoice(int(selected[0]))
        if invoice is None:
            messagebox.showerror("Invoice missing", "That invoice could not be found in the database.", parent=self.root)
        return invoice

    def _view_selected_invoice(self) -> None:
        invoice = self._selected_history_invoice()
        if invoice is None:
            return
        window = tk.Toplevel(self.root)
        window.title(invoice.number)
        window.geometry("620x680")
        window.transient(self.root)
        text = tk.Text(window, wrap=tk.NONE, font=("Consolas", 10), padx=12, pady=12)
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        text.insert("1.0", self.exporter.render(invoice))
        text.configure(state=tk.DISABLED)
        ttk.Button(window, text="Export Text", command=lambda: self._export_invoice(invoice)).pack(pady=(0, 10))

    def _export_selected_invoice(self) -> None:
        invoice = self._selected_history_invoice()
        if invoice:
            self._export_invoice(invoice)

    def _import_catalog(self) -> None:
        file_path = filedialog.askopenfilename(
            parent=self.root,
            title="Choose product catalog",
            filetypes=(("Catalog files", "*.csv *.xlsx *.xls"), ("CSV", "*.csv"), ("Excel", "*.xlsx *.xls")),
        )
        if not file_path:
            return
        try:
            preview = self.importer.preview(file_path)
        except ValidationError as exc:
            messagebox.showerror("Import failed", str(exc), parent=self.root)
            return
        if not preview.entries:
            messagebox.showwarning("No valid products", self._format_import_preview(preview), parent=self.root)
            return
        mode = self._ask_import_mode(preview)
        if mode is None:
            return
        if mode == "replace" and self.billing.cart and not self._saved_invoice:
            self._new_invoice()
            if self.billing.cart and not self._saved_invoice:
                return
        if mode == "replace" and not messagebox.askyesno(
            "Replace catalog?", "This removes the existing catalog and replaces it with the valid rows shown. Continue?", parent=self.root
        ):
            return
        try:
            result = self.importer.apply(preview, mode)
            self._refresh_categories()
            self.status_var.set(f"Catalog imported: {result.inserted} added, {result.updated} updated")
            messagebox.showinfo(
                "Import complete",
                f"Added: {result.inserted}\nUpdated: {result.updated}\nSkipped: {result.skipped}",
                parent=self.root,
            )
        except Exception as exc:
            LOG.exception("Catalog import failed")
            messagebox.showerror("Import failed", f"Catalog was not changed.\n\n{exc}", parent=self.root)

    @staticmethod
    def _format_import_preview(preview: ImportPreview) -> str:
        text = f"File: {preview.source}\nValid products: {len(preview.entries)}\nRows with issues: {len(preview.issues)}"
        if preview.issues:
            text += "\n\n" + "\n".join(
                f"Row {issue.row_number}: {issue.message}" for issue in preview.issues[:12]
            )
            if len(preview.issues) > 12:
                text += f"\n… and {len(preview.issues) - 12} more"
        return text

    def _ask_import_mode(self, preview: ImportPreview) -> str | None:
        window = tk.Toplevel(self.root)
        window.title("Review catalog import")
        window.transient(self.root)
        window.grab_set()
        window.resizable(True, True)
        window.geometry("580x420")
        ttk.Label(window, text=self._format_import_preview(preview), justify=tk.LEFT, padding=12).pack(fill=tk.X)
        list_frame = ttk.Frame(window, padding=(12, 0, 12, 12))
        list_frame.pack(fill=tk.BOTH, expand=True)
        details = tk.Text(list_frame, height=10, wrap=tk.WORD)
        scrollbar = ttk.Scrollbar(list_frame, command=details.yview)
        details.configure(yscrollcommand=scrollbar.set)
        details.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        if preview.issues:
            details.insert("1.0", "\n".join(f"Row {issue.row_number}: {issue.message}" for issue in preview.issues))
        else:
            details.insert("1.0", "All rows passed validation.")
        details.configure(state=tk.DISABLED)
        choice: dict[str, str | None] = {"value": None}
        buttons = ttk.Frame(window, padding=12)
        buttons.pack(fill=tk.X)
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="Replace", command=lambda: self._choose_import(window, choice, "replace")).pack(side=tk.RIGHT, padx=6)
        ttk.Button(buttons, text="Merge (default)", command=lambda: self._choose_import(window, choice, "merge")).pack(side=tk.RIGHT, padx=6)
        window.wait_window()
        return choice["value"]

    @staticmethod
    def _choose_import(window: tk.Toplevel, choice: dict[str, str | None], mode: str) -> None:
        choice["value"] = mode
        window.destroy()

    def _open_settings(self) -> None:
        settings = self.billing.settings
        window = tk.Toplevel(self.root)
        window.title("Billing settings")
        window.transient(self.root)
        window.grab_set()
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        fields = (
            ("Tax rate (%)", "tax", str(settings.tax_rate)),
            ("Currency code", "currency", settings.currency),
            ("Business name", "name", settings.business_name),
            ("Business address", "address", settings.business_address),
            ("Business phone", "phone", settings.business_phone),
        )
        variables: dict[str, tk.StringVar] = {}
        for row, (label, key, value) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=5)
            variable = tk.StringVar(value=value)
            variables[key] = variable
            ttk.Entry(frame, textvariable=variable, width=36).grid(row=row, column=1, sticky="ew", pady=5)
        frame.columnconfigure(1, weight=1)

        def save() -> None:
            try:
                new_settings = BillingSettings(
                    Decimal(variables["tax"].get().strip()),
                    variables["currency"].get(),
                    variables["name"].get(),
                    variables["address"].get(),
                    variables["phone"].get(),
                )
                self.billing.save_settings(new_settings)
            except Exception as exc:
                messagebox.showwarning("Invalid settings", str(exc), parent=window)
                return
            self._refresh_cart()
            self._refresh_categories()
            window.destroy()

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(fields), column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(buttons, text="Save Settings", command=save).pack(side=tk.RIGHT)

    def _backup_data(self) -> None:
        destination = filedialog.asksaveasfilename(
            parent=self.root,
            title="Back up billing data",
            defaultextension=".sqlite3",
            initialfile="billing-backup.sqlite3",
            filetypes=(("SQLite database", "*.sqlite3"), ("All files", "*.*")),
        )
        if not destination:
            return
        try:
            path = self.billing.backup_database(destination)
            messagebox.showinfo("Backup complete", f"Billing data backed up to:\n{path}", parent=self.root)
        except Exception as exc:
            LOG.exception("Database backup failed")
            messagebox.showerror("Backup failed", str(exc), parent=self.root)


def main(data_directory: Path) -> None:
    root = tk.Tk()
    try:
        BillingSystem(root, data_directory)
    except Exception as exc:
        LOG.exception("Billing application could not start")
        messagebox.showerror("Startup failed", f"Billing System could not start.\n\n{exc}", parent=root)
        root.destroy()
        return
    root.mainloop()


def run() -> None:
    from logging.handlers import RotatingFileHandler

    from .paths import data_directory

    app_data = data_directory()
    app_data.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            RotatingFileHandler(
                app_data / "billing.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
        ],
    )
    main(app_data)


def _display_date(value: str) -> str:
    from datetime import datetime

    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d %b %Y, %H:%M")
    except ValueError:
        return value
