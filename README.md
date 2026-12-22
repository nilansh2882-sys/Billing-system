# Retail Billing System

A browser-based billing service for multiple retail shops. An administrator creates and controls shop access keys. Each shop signs in with its key and works with an isolated billing database.

## Access and data separation

- `/admin/login` is the administrator panel. It can create shops, rotate or revoke keys, change the admin password, and see shop status and last login.
- `/login` is for retailers. A shop needs an active key created by the admin.
- A new key is displayed only once and only its hash is stored. Rotating a key invalidates the old key and signs out existing sessions. Admin records do not contain invoice or catalog tables.
- Billing data is stored in `tenants/<shop-id>/billing.sqlite3`, separate for every shop. Shop routes resolve data only after validating the signed session against the admin registry.
- The former single-shop `billing.sqlite3` is preserved. If it exists, the admin can choose to copy it into one new shop during activation.

## Hosted deployment

The included Docker Compose setup runs one app instance behind Caddy, which obtains HTTPS certificates for the configured domain.

1. Point the domain’s DNS record to the server and allow inbound ports 80 and 443.
2. Copy `.env.example` to `.env`. Set `BILLING_DOMAIN`, a unique admin password with at least 12 characters, and a random signing secret with at least 32 characters. Keep `.env` private.
3. Start the service:

```sh
docker compose up -d --build
```

4. Sign in at `https://<your-domain>/admin/login`, create each shop, and give its one-time key to that shop owner.

The `billing-data` Docker volume holds the admin registry and tenant databases. Back it up regularly. The app binds behind Caddy; the public service uses HTTPS, secure cookies, CSRF checks, rate-limited logins, and security response headers.

This deployment uses SQLite files on one persistent host and one app instance. Do not scale app containers or put the data volume on a network filesystem. For a larger multi-instance service, move tenant persistence to a server database with per-tenant schema or database isolation.

## Local development

Python 3.12 or newer is required.

```powershell
python -m pip install -r requirements.txt
$env:BILLING_ADMIN_PASSWORD = "choose-a-password-with-at-least-12-characters"
python "billing system.py"
```

The local launcher opens the administrator sign-in page and serves on loopback. The password is hashed on first startup; later starts use the stored hash. The admin can change it from the panel.

## Shop features

Retailers can manage products, create and search invoices, import CSV/Excel catalogs with review, change billing settings, download invoice text, and back up their own database. Light and dark themes are available and remembered per browser.

Prices are tax-exclusive. Amounts use two decimal places and round half up. Default tax is 18% and default currency is INR.

To install optional `.xlsx` and `.xls` support locally:

```powershell
python -m pip install -r requirements-excel.txt
```

## Developer checks

```powershell
python -m unittest discover -s tests -v
```
