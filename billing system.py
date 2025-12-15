import os
import csv
import tkinter as tk
from tkinter import messagebox
from tkinter import ttk
from tkinter import filedialog


class BillingSystem:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Billing System")
        self.root.geometry("1200x700")
        self.root.configure(bg="white")
        self.root.resizable(False, False)

        # Only set icon if the file exists to avoid platform-specific errors.
        icon_path = "billing.ico"
        if os.path.exists(icon_path):
            try:
                self.root.iconbitmap(icon_path)
            except Exception:
                pass

        # Data structures
        self.products = {
            "main": [
                ("aluminium", 340),
                ("clip", 95),
                ("rubber", 50),
                ("jali", 65),
            ],
            "hardware": [
                ("chatkani 4\" ", 25),
                ("chatkani 6\" ", 30),
                ("handle 6\" ", 30),
                ("handle 8\" ", 35),
                ("screw 75x8 ", 250),
                ("screw 75x6 ", 230),
                ("screw 75x10 ", 250),
                ("screw 19x8  ", 220),
                ("screw self tapping ", 250),
                ("door closer ", 750),
                ("lock 25 mm  ", 60),
                ("bearing ", 15),
                ("bearing set ", 200),
                
            ],
            "sheet": [
                ("ivory", 33),
                ("brown", 33),
                ("wooden", 45),
            ],
        }
        self.cart_items = []  # Each item: dict with name, price, qty, total

        # StringVars
        self.customer_name = tk.StringVar()
        self.customer_phone = tk.StringVar()
        self.invoice_no = tk.StringVar(value="INV-0001")
        self.selected_category = tk.StringVar()
        self.selected_product = tk.StringVar()
        self.product_price = tk.DoubleVar(value=0.0)
        self.product_qty = tk.IntVar(value=1)
        self.sub_total = tk.DoubleVar(value=0.0)
        self.tax = tk.DoubleVar(value=0.0)
        self.grand_total = tk.DoubleVar(value=0.0)

        self._build_ui()
        self._populate_categories()

    # ------------------------------------------------------------------ UI ---
    def _build_ui(self) -> None:
        header = tk.Label(
            self.root,
            text="Billing System",
            font=("Helvetica", 20, "bold"),
            bg="#2c3e50",
            fg="white",
            padx=10,
            pady=10,
        )
        header.pack(fill=tk.X)

        container = tk.Frame(self.root, bg="white")
        container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        left_frame = tk.Frame(container, bg="white", bd=2, relief=tk.RIDGE)
        left_frame.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 5))

        right_frame = tk.Frame(container, bg="white", bd=2, relief=tk.RIDGE)
        right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        # Customer details
        cust_frame = tk.LabelFrame(
            left_frame,
            text="Customer Details",
            font=("Helvetica", 11, "bold"),
            bg="white",
            fg="#2c3e50",
            padx=10,
            pady=10,
        )
        cust_frame.pack(fill=tk.X, padx=10, pady=10)

        tk.Label(cust_frame, text="Name", bg="white").grid(row=0, column=0, sticky="w")
        tk.Entry(cust_frame, textvariable=self.customer_name, width=22).grid(
            row=0, column=1, padx=5, pady=3
        )

        tk.Label(cust_frame, text="Phone", bg="white").grid(row=1, column=0, sticky="w")
        tk.Entry(cust_frame, textvariable=self.customer_phone, width=22).grid(
            row=1, column=1, padx=5, pady=3
        )

        tk.Label(cust_frame, text="Invoice #", bg="white").grid(
            row=2, column=0, sticky="w"
        )
        tk.Entry(cust_frame, textvariable=self.invoice_no, width=22).grid(
            row=2, column=1, padx=5, pady=3
        )

        # Product selection
        product_frame = tk.LabelFrame(
            left_frame,
            text="Add Item",
            font=("Helvetica", 11, "bold"),
            bg="white",
            fg="#2c3e50",
            padx=10,
            pady=10,
        )
        product_frame.pack(fill=tk.X, padx=10, pady=10)

        tk.Label(product_frame, text="Category", bg="white").grid(
            row=0, column=0, sticky="w"
        )
        self.cat_combo = ttk.Combobox(
            product_frame,
            textvariable=self.selected_category,
            state="readonly",
            width=20,
        )
        self.cat_combo.grid(row=0, column=1, pady=3, padx=5)
        self.cat_combo.bind("<<ComboboxSelected>>", lambda _e: self._populate_products())

        tk.Label(product_frame, text="Product", bg="white").grid(
            row=1, column=0, sticky="w"
        )
        self.prod_combo = ttk.Combobox(
            product_frame,
            textvariable=self.selected_product,
            state="readonly",
            width=20,
        )
        self.prod_combo.grid(row=1, column=1, pady=3, padx=5)
        self.prod_combo.bind("<<ComboboxSelected>>", lambda _e: self._fill_price())

        tk.Label(product_frame, text="Price", bg="white").grid(
            row=2, column=0, sticky="w"
        )
        tk.Entry(
            product_frame,
            textvariable=self.product_price,
            width=22,
            state="readonly",
        ).grid(row=2, column=1, padx=5, pady=3)

        tk.Label(product_frame, text="Quantity", bg="white").grid(
            row=3, column=0, sticky="w"
        )
        tk.Spinbox(
            product_frame,
            from_=1,
            to=100,
            textvariable=self.product_qty,
            width=20,
        ).grid(row=3, column=1, padx=5, pady=3)

        btn_frame = tk.Frame(product_frame, bg="white")
        btn_frame.grid(row=4, column=0, columnspan=2, pady=(8, 0))

        tk.Button(
            btn_frame,
            text="Add/Update",
            command=self._add_item,
            bg="#27ae60",
            fg="white",
            width=12,
        ).grid(row=0, column=0, padx=5)

        tk.Button(
            btn_frame,
            text="Remove",
            command=self._remove_item,
            bg="#c0392b",
            fg="white",
            width=12,
        ).grid(row=0, column=1, padx=5)

        tk.Button(
            btn_frame,
            text="Clear Form",
            command=self._reset_product_form,
            bg="#7f8c8d",
            fg="white",
            width=12,
        ).grid(row=0, column=2, padx=5)

        # Load products from external file (CSV/Excel)
        tk.Button(
            product_frame,
            text="Load Items from File",
            command=self._load_products_from_file,
            bg="#8e44ad",
            fg="white",
            width=20,
        ).grid(row=5, column=0, columnspan=2, pady=(10, 0))

        # Cart table
        cart_frame = tk.LabelFrame(
            right_frame,
            text="Cart",
            font=("Helvetica", 11, "bold"),
            bg="white",
            fg="#2c3e50",
        )
        cart_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 5))

        columns = ("product", "price", "qty", "total")
        self.cart_table = ttk.Treeview(
            cart_frame, columns=columns, show="headings", height=12
        )
        for col, text, width in [
            ("product", "Product", 200),
            ("price", "Price", 80),
            ("qty", "Qty", 60),
            ("total", "Total", 100),
        ]:
            self.cart_table.heading(col, text=text)
            self.cart_table.column(col, width=width, anchor="center")
        self.cart_table.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Totals and actions
        totals_frame = tk.Frame(right_frame, bg="white", bd=2, relief=tk.RIDGE)
        totals_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

        tk.Label(totals_frame, text="Sub Total:", bg="white").grid(
            row=0, column=0, sticky="e", padx=5, pady=5
        )
        tk.Label(totals_frame, textvariable=self.sub_total, bg="white").grid(
            row=0, column=1, sticky="w", padx=5
        )

        tk.Label(totals_frame, text="Tax (18%):", bg="white").grid(
            row=1, column=0, sticky="e", padx=5, pady=5
        )
        tk.Label(totals_frame, textvariable=self.tax, bg="white").grid(
            row=1, column=1, sticky="w", padx=5
        )

        tk.Label(totals_frame, text="Grand Total:", bg="white", font=("bold", 10)).grid(
            row=2, column=0, sticky="e", padx=5, pady=5
        )
        tk.Label(totals_frame, textvariable=self.grand_total, bg="white").grid(
            row=2, column=1, sticky="w", padx=5
        )

        action_frame = tk.Frame(totals_frame, bg="white")
        action_frame.grid(row=0, column=2, rowspan=3, padx=20)

        tk.Button(
            action_frame,
            text="Generate Bill",
            bg="#2980b9",
            fg="white",
            width=14,
            command=self._generate_bill,
        ).pack(pady=3)

        tk.Button(
            action_frame,
            text="Save Bill",
            bg="#16a085",
            fg="white",
            width=14,
            command=self._save_bill,
        ).pack(pady=3)

        tk.Button(
            action_frame,
            text="Clear Cart",
            bg="#d35400",
            fg="white",
            width=14,
            command=self._clear_cart,
        ).pack(pady=3)

        # Bill area
        bill_frame = tk.LabelFrame(
            right_frame,
            text="Bill Preview",
            font=("Helvetica", 11, "bold"),
            bg="white",
            fg="#2c3e50",
        )
        bill_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        self.bill_text = tk.Text(bill_frame, height=12, wrap=tk.WORD)
        self.bill_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self._reset_product_form()
        self._refresh_bill_preview()

    # ------------------------------------------------------------- Helpers ---
    def _populate_categories(self) -> None:
        if not self.products:
            return
        categories = list(self.products.keys())
        self.selected_category.set(categories[0])
        self.cat_combo["values"] = categories
        self.cat_combo.current(0)
        self._populate_products()

    def _load_products_from_file(self) -> None:
        """Load product list from a CSV or Excel file.

        Expected columns:
        - Category
        - Product
        - Price
        (header row recommended)
        """
        file_path = filedialog.askopenfilename(
            title="Select product file",
            filetypes=(
                ("CSV files", "*.csv"),
                ("Excel files", "*.xlsx;*.xls"),
                ("All files", "*.*"),
            ),
        )
        if not file_path:
            return

        ext = os.path.splitext(file_path)[1].lower()
        new_products: dict[str, list[tuple[str, float]]] = {}

        try:
            if ext == ".csv":
                with open(file_path, "r", newline="", encoding="utf-8-sig") as f:
                    reader = csv.reader(f)
                    rows = list(reader)
                if not rows:
                    raise ValueError("File is empty.")

                # Try to detect header
                header = [c.strip().lower() for c in rows[0]]
                has_header = any(h in ("category", "product", "price") for h in header)
                data_rows = rows[1:] if has_header else rows

                for row in data_rows:
                    if len(row) < 3:
                        continue
                    category, product, price = row[0].strip(), row[1].strip(), row[2].strip()
                    if not category or not product:
                        continue
                    try:
                        price_val = float(price)
                    except ValueError:
                        continue
                    new_products.setdefault(category, []).append((product, price_val))

            elif ext in (".xlsx", ".xls"):
                try:
                    import pandas as pd  # type: ignore
                except Exception:
                    messagebox.showerror(
                        "Missing dependency",
                        "Reading Excel files requires the 'pandas' package.\n"
                        "Please install it (e.g. 'pip install pandas openpyxl') or use a CSV file instead.",
                    )
                    return

                df = pd.read_excel(file_path)
                # Normalize column names
                cols = {str(c).strip().lower(): c for c in df.columns}
                cat_col = cols.get("category")
                prod_col = cols.get("product")
                price_col = cols.get("price")
                if not (cat_col and prod_col and price_col):
                    messagebox.showerror(
                        "Invalid format",
                        "Excel file must contain 'Category', 'Product', and 'Price' columns.",
                    )
                    return

                for _, r in df.iterrows():
                    category = str(r[cat_col]).strip()
                    product = str(r[prod_col]).strip()
                    if not category or not product:
                        continue
                    try:
                        price_val = float(r[price_col])
                    except Exception:
                        continue
                    new_products.setdefault(category, []).append((product, price_val))
            else:
                messagebox.showerror("Unsupported file", "Please select a CSV or Excel file.")
                return
        except Exception as exc:
            messagebox.showerror("Error loading file", f"Could not read file:\n{exc}")
            return

        if not new_products:
            messagebox.showwarning(
                "No products found",
                "The selected file did not contain any valid product rows.",
            )
            return

        self.products = new_products
        self._populate_categories()
        messagebox.showinfo("Loaded", "Products loaded successfully from file.")

    def _populate_products(self) -> None:
        category = self.selected_category.get()
        items = self.products.get(category, [])
        product_names = [name for name, _ in items]
        self.selected_product.set(product_names[0] if product_names else "")
        self.prod_combo["values"] = product_names
        if product_names:
            self.prod_combo.current(0)
        self._fill_price()

    def _fill_price(self) -> None:
        category = self.selected_category.get()
        product = self.selected_product.get()
        for name, price in self.products.get(category, []):
            if name == product:
                self.product_price.set(price)
                break

    def _add_item(self) -> None:
        product = self.selected_product.get()
        qty = self.product_qty.get()
        price = self.product_price.get()
        if not product:
            messagebox.showwarning("Missing data", "Please select a product.")
            return
        if qty <= 0:
            messagebox.showwarning("Invalid quantity", "Quantity must be greater than 0.")
            return

        # Update existing or add new
        for item in self.cart_items:
            if item["product"] == product:
                item["qty"] = qty
                item["total"] = round(qty * price, 2)
                break
        else:
            self.cart_items.append(
                {"product": product, "price": price, "qty": qty, "total": round(qty * price, 2)}
            )

        self._refresh_cart()
        self._reset_product_form(focus=False)

    def _remove_item(self) -> None:
        selected = self.cart_table.selection()
        if not selected:
            messagebox.showinfo("Remove item", "Please select an item in the cart.")
            return
        item_index = self.cart_table.index(selected[0])
        self.cart_items.pop(item_index)
        self._refresh_cart()

    def _clear_cart(self) -> None:
        if messagebox.askyesno("Clear cart", "Remove all items from the cart?"):
            self.cart_items.clear()
            self._refresh_cart()

    def _refresh_cart(self) -> None:
        for row in self.cart_table.get_children():
            self.cart_table.delete(row)
        for item in self.cart_items:
            self.cart_table.insert(
                "", tk.END, values=(item["product"], f"{item['price']:.2f}", item["qty"], f"{item['total']:.2f}")
            )
        self._compute_totals()
        self._refresh_bill_preview()

    def _compute_totals(self) -> None:
        subtotal = sum(item["total"] for item in self.cart_items)
        tax = round(subtotal * 0.18, 2)
        grand = round(subtotal + tax, 2)
        self.sub_total.set(round(subtotal, 2))
        self.tax.set(tax)
        self.grand_total.set(grand)

    def _generate_bill_text(self) -> str:
        lines = []
        lines.append("========= BILL =========")
        lines.append(f"Invoice: {self.invoice_no.get()}")
        lines.append(f"Customer: {self.customer_name.get() or 'N/A'}")
        lines.append(f"Phone: {self.customer_phone.get() or 'N/A'}")
        lines.append("------------------------")
        for item in self.cart_items:
            lines.append(
                f"{item['product']:<18} x{item['qty']:<2} @ {item['price']:.2f} = {item['total']:.2f}"
            )
        lines.append("------------------------")
        lines.append(f"Sub Total: {self.sub_total.get():.2f}")
        lines.append(f"Tax (18%): {self.tax.get():.2f}")
        lines.append(f"Grand Total: {self.grand_total.get():.2f}")
        lines.append("========================")
        return "\n".join(lines)

    def _refresh_bill_preview(self) -> None:
        self.bill_text.delete("1.0", tk.END)
        self.bill_text.insert(tk.END, self._generate_bill_text())

    def _generate_bill(self) -> None:
        if not self.cart_items:
            messagebox.showwarning("Empty cart", "Please add items before generating a bill.")
            return
        self._refresh_bill_preview()
        messagebox.showinfo("Bill ready", "Bill generated. You can save it now.")

    def _save_bill(self) -> None:
        if not self.cart_items:
            messagebox.showwarning("Empty cart", "No items to save.")
            return
        bill_content = self._generate_bill_text()
        os.makedirs("bills", exist_ok=True)
        file_path = os.path.join("bills", f"{self.invoice_no.get()}.txt")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(bill_content)
        messagebox.showinfo("Saved", f"Bill saved to {file_path}")

    def _reset_product_form(self, focus: bool = True) -> None:
        self.product_qty.set(1)
        self._fill_price()
        if focus:
            self.root.focus()


def main() -> None:
    root = tk.Tk()
    BillingSystem(root)
    root.mainloop()


if __name__ == "__main__":
    main()
    