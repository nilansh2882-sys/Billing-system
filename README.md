# Billing System

A local-first desktop billing app built with Python and Tkinter. It stores the product catalog, settings, and saved invoice history in SQLite, and can export invoices as UTF-8 text files.

## Requirements and start

- Python 3.12 or newer with Tkinter available.
- No required third-party packages.

Run from this directory:

```powershell
python "billing system.py"
```

The original launch filename is kept for compatibility.

## Use

1. Select a category, search for a product, set a quantity, and choose **Add Item**. Adding a product already in the cart increases its quantity.
2. Select a cart row to set its quantity and choose **Update Selected**. Remove and clear actions affect only the current draft.
3. Choose **Settings** to set the tax rate, three-letter currency code, and optional business details. New invoices use the current tax rate; saved invoices retain their original rate and item prices.
4. Choose **Save Invoice** to store the invoice and allocate its persistent invoice number. The app also attempts a text export. If exporting fails, the invoice remains in history and **Export Text** can retry.
5. Use **Invoice History** to search, view, and export saved invoices. **Backup Data** creates a SQLite backup at a location you choose.

Customer name and phone are optional. Prices are tax-exclusive. Monetary values use two decimal places and round half up.

## Catalog import

CSV files work without extra packages. Use columns named `Category`, `Product`, and `Price` in any order. For compatibility, headerless files with those three fields in that order are also accepted. The import review reports invalid rows and lets you merge (default) or replace the catalog. Merge updates a matching category and product; replace removes the existing catalog before applying valid rows.

Optional Excel support:

```powershell
python -m pip install ".[excel]"
```

The extra installs `openpyxl` for `.xlsx` and `xlrd` for `.xls` files.

## Data and logs

Data is stored outside the launch directory:

- Windows: `%LOCALAPPDATA%\BillingSystem`
- macOS: `~/Library/Application Support/BillingSystem`
- Linux: `$XDG_DATA_HOME/billing-system`, or `~/.local/share/billing-system`

The directory contains `billing.sqlite3`, a `bills` folder, and a rotating `billing.log`. Existing text files in a prior `bills` folder are left untouched and are not imported into invoice history.

## Developer checks

Run the standard-library unit suite from the repository root:

```powershell
python -m unittest discover -s tests -v
```
