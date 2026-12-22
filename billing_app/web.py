"""Hosted, multi-shop browser application with isolated tenant databases."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from flask import (
    Flask,
    abort,
    after_this_request,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

from .admin import AdminRepository, ShopAccount
from .models import BillingSettings
from .paths import data_directory
from .repository import BillingRepository, DraftConsumedError
from .services import BillingService, CatalogImportService, InvoiceExportService, ValidationError

LOG = logging.getLogger(__name__)


def _secret_key(app_data: Path, *, testing: bool) -> str:
    configured = os.environ.get("BILLING_SECRET_KEY")
    if configured:
        if not testing and len(configured) < 32:
            raise RuntimeError("BILLING_SECRET_KEY must contain at least 32 characters.")
        return configured
    key_path = app_data / "web-secret.key"
    try:
        descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        key = key_path.read_text(encoding="ascii").strip()
        if len(key) < 64:
            raise RuntimeError("The local web signing key is invalid. Restore it or set BILLING_SECRET_KEY.")
        return key
    key = secrets.token_hex(32)
    with os.fdopen(descriptor, "w", encoding="ascii") as stream:
        stream.write(key)
    return key


def create_app(
    app_data: str | Path | None = None,
    *,
    testing: bool = False,
    admin_password: str | None = None,
) -> Flask:
    root = Path(app_data) if app_data is not None else data_directory()
    root.mkdir(parents=True, exist_ok=True)
    staging = root / "import-staging"
    tenant_root = root / "tenants"
    staging.mkdir(parents=True, exist_ok=True)
    tenant_root.mkdir(parents=True, exist_ok=True)

    admin_repository = AdminRepository(root / "admin.sqlite3")
    if not admin_repository.has_admin_password():
        initial_password = admin_password or os.environ.get("BILLING_ADMIN_PASSWORD")
        if testing and not initial_password:
            initial_password = "test-admin-password-only"
        if not initial_password:
            raise RuntimeError(
                "Set BILLING_ADMIN_PASSWORD to a strong initial admin password before first startup."
            )
        if not testing and len(initial_password) < 12:
            raise RuntimeError("BILLING_ADMIN_PASSWORD must contain at least 12 characters.")
        admin_repository.initialize_admin(initial_password)

    # Run tenant migrations at startup, not during ordinary page requests.
    for account in admin_repository.list_shops():
        tenant_database = tenant_root / account.id / "billing.sqlite3"
        if tenant_database.is_file():
            BillingRepository(tenant_database)

    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.update(
        SECRET_KEY=_secret_key(root, testing=testing),
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(
            os.environ.get("BILLING_SECURE_COOKIES", "").casefold() in {"1", "true", "yes"}
        ),
        TESTING=testing,
    )
    app.permanent_session_lifetime = timedelta(hours=8)
    if os.environ.get("BILLING_TRUST_PROXY", "").casefold() in {"1", "true", "yes"}:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    legacy_database = root / "billing.sqlite3"
    app.extensions["admin_repository"] = admin_repository
    app.extensions["billing_data_directory"] = root
    app.extensions["tenant_data_directory"] = tenant_root

    for staged in staging.iterdir():
        try:
            if staged.is_file() and staged.stat().st_mtime < time.time() - 24 * 60 * 60:
                staged.unlink()
        except OSError:
            LOG.warning("Could not clean old catalog import staging file %s", staged.name)

    @app.before_request
    def protect_forms() -> None:
        session.setdefault("csrf_token", secrets.token_urlsafe(32))
        if request.method == "POST":
            submitted = request.form.get("csrf_token", "")
            expected = session.get("csrf_token", "")
            if not submitted or not hmac.compare_digest(submitted, expected):
                abort(400, "The form expired. Reload the page and try again.")

    @app.after_request
    def response_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; form-action 'self'; base-uri 'self'; frame-ancestors 'none'",
        )
        response.headers.setdefault("Cache-Control", "no-store")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.context_processor
    def inject_template_helpers() -> dict[str, Any]:
        return {"csrf_token": lambda: session.get("csrf_token", "")}

    @app.template_filter("money")
    def format_money(value, currency="INR") -> str:
        return f"{currency} {value:,.2f}"

    @app.template_filter("pretty_date")
    def pretty_date(value: str) -> str:
        try:
            return datetime.fromisoformat(value).astimezone().strftime("%d %b %Y, %H:%M")
        except (TypeError, ValueError):
            return value

    def _auth_bucket(kind: str) -> str:
        material = f"{kind}:{request.remote_addr or 'unknown'}".encode("utf-8")
        return hmac.new(app.secret_key.encode("utf-8"), material, hashlib.sha256).hexdigest()

    def _shop_context() -> tuple[ShopAccount, BillingRepository] | None:
        shop_id = session.get("shop_id")
        credential_version = session.get("credential_version")
        if not isinstance(shop_id, str) or not re.fullmatch(r"[a-f0-9]{32}", shop_id):
            return None
        account = admin_repository.get_shop(shop_id)
        if (
            account is None
            or account.status != "active"
            or credential_version != account.credential_version
        ):
            session.pop("shop_id", None)
            session.pop("credential_version", None)
            flash("This shop key was revoked or rotated. Sign in with an active key.", "error")
            return None
        database_path = tenant_root / account.id / "billing.sqlite3"
        if not database_path.is_file():
            LOG.error("Tenant database is missing for shop %s", account.id)
            abort(503, "Shop data is temporarily unavailable. Contact the administrator.")
        return account, BillingRepository(database_path, initialize=False)

    def shop_required(view: Callable):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if session.get("admin_authenticated"):
                return redirect(url_for("admin_home"))
            context = _shop_context()
            if context is None:
                return redirect(url_for("shop_login"))
            g.shop, g.shop_repository = context
            return view(*args, **kwargs)

        return wrapped

    def admin_required(view: Callable):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin_authenticated"):
                return redirect(url_for("admin_login"))
            if session.get("shop_id"):
                session.pop("shop_id", None)
                session.pop("credential_version", None)
            return view(*args, **kwargs)

        return wrapped

    def current_billing() -> BillingService:
        service = BillingService(g.shop_repository, seed_catalog=False)
        service.restore_cart(g.shop_repository.get_draft_lines(_draft_id()))
        return service

    def _draft_id() -> str:
        value = session.get("draft_id")
        owner = session.get("draft_owner_shop_id")
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[a-f0-9]{32}", value)
            or owner != g.shop.id
        ):
            value = secrets.token_hex(16)
            session["draft_id"] = value
            session["draft_owner_shop_id"] = g.shop.id
        return value

    def save_cart(service: BillingService) -> None:
        g.shop_repository.save_draft_lines(_draft_id(), service.cart)

    def staged_path(token: str | None = None) -> Path:
        expected = session.get("pending_import")
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
            abort(404)
        if not isinstance(expected, str) or not hmac.compare_digest(token, expected):
            abort(404)
        matches = list(staging.glob(f"{token}.*"))
        if len(matches) != 1 or not matches[0].is_file():
            abort(404)
        return matches[0]

    def render_admin(*, issued_key: str | None = None, status: int = 200):
        return (
            render_template(
                "admin.html",
                shops=admin_repository.list_shops(),
                issued_key=issued_key,
                legacy_available=legacy_database.is_file(),
            ),
            status,
        )

    @app.get("/login")
    def shop_login():
        if session.get("admin_authenticated"):
            return redirect(url_for("admin_home"))
        if session.get("shop_id") and _shop_context() is not None:
            return redirect(url_for("home"))
        return render_template("login.html")

    @app.post("/login")
    def shop_login_submit():
        bucket = _auth_bucket("shop")
        now = time.time()
        if not admin_repository.login_allowed(bucket, now):
            flash("Too many attempts. Wait 15 minutes before trying again.", "error")
            return render_template("login.html"), 429
        key = request.form.get("shop_key", "")
        account = admin_repository.authenticate_shop_key(key)
        if account is None:
            admin_repository.record_login_failure(bucket, now)
            flash("That shop key is invalid or has been revoked.", "error")
            return render_template("login.html"), 401
        admin_repository.clear_login_failures(bucket)
        previous_draft = session.get("draft_id")
        previous_owner = session.get("draft_owner_shop_id")
        session.clear()
        session.permanent = True
        session["csrf_token"] = secrets.token_urlsafe(32)
        session["shop_id"] = account.id
        session["credential_version"] = account.credential_version
        if previous_draft and previous_owner == account.id and re.fullmatch(r"[a-f0-9]{32}", str(previous_draft)):
            session["draft_id"] = previous_draft
            session["draft_owner_shop_id"] = previous_owner
        return redirect(url_for("home"))

    @app.post("/logout")
    def shop_logout():
        previous_draft = session.get("draft_id")
        previous_owner = session.get("draft_owner_shop_id", session.get("shop_id"))
        session.clear()
        if isinstance(previous_draft, str) and re.fullmatch(r"[a-f0-9]{32}", previous_draft):
            session["draft_id"] = previous_draft
            session["draft_owner_shop_id"] = previous_owner
            session["csrf_token"] = secrets.token_urlsafe(32)
        flash("You have signed out.", "info")
        return redirect(url_for("shop_login"))

    @app.get("/admin/login")
    def admin_login():
        if session.get("admin_authenticated"):
            return redirect(url_for("admin_home"))
        return render_template("admin_login.html")

    @app.post("/admin/login")
    def admin_login_submit():
        bucket = _auth_bucket("admin")
        now = time.time()
        if not admin_repository.login_allowed(bucket, now):
            flash("Too many attempts. Wait 15 minutes before trying again.", "error")
            return render_template("admin_login.html"), 429
        if not admin_repository.verify_admin_password(request.form.get("password", "")):
            admin_repository.record_login_failure(bucket, now)
            flash("Admin password is incorrect.", "error")
            return render_template("admin_login.html"), 401
        admin_repository.clear_login_failures(bucket)
        session.clear()
        session.permanent = True
        session["csrf_token"] = secrets.token_urlsafe(32)
        session["admin_authenticated"] = True
        return redirect(url_for("admin_home"))

    @app.get("/admin")
    @admin_required
    def admin_home():
        return render_admin()

    @app.post("/admin/shops")
    @admin_required
    def create_shop():
        try:
            account, issued_key = admin_repository.create_shop(
                request.form.get("shop_name", ""),
                tenant_root,
                legacy_database=legacy_database,
                import_legacy=request.form.get("import_legacy") == "yes",
            )
            LOG.info("Admin created tenant shop %s", account.id)
            return render_admin(issued_key=issued_key, status=201)
        except ValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("admin_home"))
        except Exception:
            LOG.exception("Shop account creation failed")
            flash("Shop account could not be created. Check the server log and try again.", "error")
            return redirect(url_for("admin_home"))

    @app.post("/admin/shops/<shop_id>/rotate")
    @admin_required
    def rotate_shop_key(shop_id: str):
        if not re.fullmatch(r"[a-f0-9]{32}", shop_id):
            abort(404)
        result = admin_repository.rotate_key(shop_id)
        if result is None:
            abort(404)
        account, issued_key = result
        LOG.info("Admin rotated access key for shop %s", account.id)
        return render_admin(issued_key=issued_key)

    @app.post("/admin/shops/<shop_id>/revoke")
    @admin_required
    def revoke_shop_key(shop_id: str):
        if not re.fullmatch(r"[a-f0-9]{32}", shop_id):
            abort(404)
        if admin_repository.revoke_shop(shop_id):
            flash("Shop key revoked. Existing sessions have been signed out.", "success")
        else:
            flash("Shop is already revoked or could not be found.", "info")
        return redirect(url_for("admin_home"))

    @app.post("/admin/password")
    @admin_required
    def change_admin_password():
        try:
            new_password = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            if not hmac.compare_digest(new_password, confirm):
                raise ValidationError("New password and confirmation do not match.")
            admin_repository.change_admin_password(request.form.get("current_password", ""), new_password)
            flash("Admin password changed.", "success")
        except ValidationError as exc:
            flash(str(exc), "error")
        return redirect(url_for("admin_home"))

    @app.post("/admin/logout")
    @admin_required
    def admin_logout():
        session.clear()
        flash("Admin signed out.", "info")
        return redirect(url_for("admin_login"))

    @app.get("/")
    @shop_required
    def home():
        service = current_billing()
        category = request.args.get("category", "").strip()
        query = request.args.get("q", "").strip()
        categories = service.categories()
        if category not in categories:
            category = ""
        products = service.products(category or None, query)
        subtotal, tax, grand_total = service.totals()
        return render_template(
            "home.html",
            shop=g.shop,
            categories=categories,
            products=products,
            cart=service.cart,
            category=category,
            query=query,
            subtotal=subtotal,
            tax=tax,
            grand_total=grand_total,
            settings=service.settings,
        )

    @app.post("/cart/add")
    @shop_required
    def add_item():
        service = current_billing()
        try:
            product_id = int(request.form.get("product_id", ""))
            quantity = int(request.form.get("quantity", "1"))
            service.add_item(product_id, quantity)
            save_cart(service)
            flash("Item added to the invoice.", "success")
        except (ValueError, ValidationError) as exc:
            flash(str(exc) or "Enter a valid product and quantity.", "error")
        return redirect(url_for("home", category=request.form.get("category", ""), q=request.form.get("q", "")))

    @app.post("/cart/update")
    @shop_required
    def update_item():
        service = current_billing()
        try:
            product_id = int(request.form.get("product_id", ""))
            quantity = int(request.form.get("quantity", ""))
            service.update_item(product_id, quantity)
            save_cart(service)
        except (ValueError, ValidationError) as exc:
            flash(str(exc) or "Enter a valid quantity.", "error")
        return redirect(url_for("home"))

    @app.post("/cart/remove")
    @shop_required
    def remove_item():
        service = current_billing()
        try:
            service.remove_item(int(request.form.get("product_id", "")))
            save_cart(service)
        except ValueError:
            flash("That cart item could not be found.", "error")
        return redirect(url_for("home"))

    @app.post("/cart/clear")
    @shop_required
    def clear_cart():
        service = current_billing()
        service.clear_cart()
        save_cart(service)
        flash("Cart cleared.", "success")
        return redirect(url_for("home"))

    @app.post("/invoice/save")
    @shop_required
    def save_invoice():
        service = current_billing()
        draft_id = _draft_id()
        try:
            invoice = service.save_invoice(
                request.form.get("customer_name", ""),
                request.form.get("customer_phone", ""),
                draft_id=draft_id,
            )
        except (DraftConsumedError, ValidationError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("home"))
        session.pop("draft_id", None)
        session.pop("draft_owner_shop_id", None)
        try:
            service_exporter().export(invoice)
            flash(f"Invoice {invoice.number} saved and exported.", "success")
        except ValidationError as exc:
            LOG.exception("Invoice saved but text export failed")
            flash(f"Invoice {invoice.number} is saved in history; export failed: {exc}", "warning")
        return redirect(url_for("invoice_detail", invoice_id=invoice.id))

    def service_exporter() -> InvoiceExportService:
        return InvoiceExportService(tenant_root / g.shop.id / "bills")

    @app.get("/history")
    @shop_required
    def history():
        query = request.args.get("q", "").strip()
        service = current_billing()
        return render_template("history.html", shop=g.shop, invoices=service.search_invoices(query), query=query)

    @app.get("/invoices/<int:invoice_id>")
    @shop_required
    def invoice_detail(invoice_id: int):
        invoice = current_billing().invoice(invoice_id)
        if invoice is None:
            abort(404)
        exporter = service_exporter()
        return render_template(
            "invoice.html", shop=g.shop, invoice=invoice, invoice_text=exporter.render(invoice)
        )

    @app.get("/invoices/<int:invoice_id>/export")
    @shop_required
    def export_invoice(invoice_id: int):
        invoice = current_billing().invoice(invoice_id)
        if invoice is None:
            abort(404)
        try:
            path = service_exporter().export(invoice)
        except ValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("invoice_detail", invoice_id=invoice_id))
        return send_file(path, as_attachment=True, download_name=path.name, mimetype="text/plain; charset=utf-8")

    @app.route("/settings", methods=["GET", "POST"])
    @shop_required
    def settings():
        service = current_billing()
        if request.method == "POST":
            try:
                service.save_settings(
                    BillingSettings(
                        tax_rate=Decimal(request.form.get("tax_rate", "18").strip()),
                        currency=request.form.get("currency", "INR"),
                        business_name=request.form.get("business_name", ""),
                        business_address=request.form.get("business_address", ""),
                        business_phone=request.form.get("business_phone", ""),
                    )
                )
                flash("Settings saved.", "success")
                return redirect(url_for("settings"))
            except (InvalidOperation, ValidationError) as exc:
                flash(str(exc) or "Enter a valid tax rate.", "error")
        return render_template("settings.html", shop=g.shop, settings=service.settings)

    @app.route("/catalog/import", methods=["GET", "POST"])
    @shop_required
    def catalog_import():
        importer = CatalogImportService(g.shop_repository)
        if request.method == "GET":
            return render_template("import.html", shop=g.shop)
        upload = request.files.get("catalog")
        if upload is None or not upload.filename:
            flash("Choose a CSV or Excel catalog file.", "error")
            return redirect(url_for("catalog_import"))
        suffix = Path(upload.filename).suffix.casefold()
        if suffix not in {".csv", ".xlsx", ".xls"}:
            flash("Choose a CSV, XLSX, or XLS file.", "error")
            return redirect(url_for("catalog_import"))
        token = secrets.token_hex(16)
        target = staging / f"{token}{suffix}"
        try:
            upload.save(target)
            preview = importer.preview(target)
        except ValidationError as exc:
            target.unlink(missing_ok=True)
            flash(str(exc), "error")
            return redirect(url_for("catalog_import"))
        except OSError:
            target.unlink(missing_ok=True)
            LOG.exception("Catalog upload could not be staged")
            flash("The catalog file could not be stored for review.", "error")
            return redirect(url_for("catalog_import"))
        session["pending_import"] = token
        return render_template(
            "import_review.html",
            shop=g.shop,
            preview=preview,
            token=token,
            settings=BillingService(g.shop_repository, seed_catalog=False).settings,
        )

    @app.post("/catalog/import/confirm")
    @shop_required
    def catalog_import_confirm():
        token = request.form.get("token", "")
        path = staged_path(token)
        importer = CatalogImportService(g.shop_repository)
        try:
            preview = importer.preview(path)
            mode = request.form.get("mode", "merge")
            if mode not in {"merge", "replace"}:
                raise ValidationError("Choose merge or replace for this import.")
            result = importer.apply(preview, mode)
            flash(
                f"Catalog import complete: {result.inserted} added, {result.updated} updated, "
                f"{result.skipped} invalid or duplicate rows skipped.",
                "success",
            )
        except ValidationError as exc:
            flash(str(exc), "error")
        finally:
            path.unlink(missing_ok=True)
            session.pop("pending_import", None)
        return redirect(url_for("home"))

    @app.post("/catalog/import/cancel")
    @shop_required
    def catalog_import_cancel():
        token = session.pop("pending_import", None)
        if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token):
            for path in staging.glob(f"{token}.*"):
                path.unlink(missing_ok=True)
        flash("Catalog import cancelled.", "info")
        return redirect(url_for("catalog_import"))

    @app.post("/backup")
    @shop_required
    def backup_database():
        descriptor, filename = tempfile.mkstemp(
            prefix="billing-backup-", suffix=".sqlite3", dir=root
        )
        os.close(descriptor)
        path = Path(filename)
        try:
            g.shop_repository.backup_to(path)
        except Exception:
            path.unlink(missing_ok=True)
            LOG.exception("Shop database backup failed for %s", g.shop.id)
            flash("Could not create the backup. Check the server log and try again.", "error")
            return redirect(url_for("home"))

        @after_this_request
        def remove_temporary_backup(response):
            response.call_on_close(lambda: path.unlink(missing_ok=True))
            return response

        return send_file(
            path,
            as_attachment=True,
            download_name=f"{g.shop.id[:8]}-billing-backup.sqlite3",
            mimetype="application/octet-stream",
        )

    @app.errorhandler(RequestEntityTooLarge)
    def upload_too_large(_error):
        return render_template("error.html", title="File too large", message="Catalog files must be 10 MB or smaller."), 413

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("error.html", title="Not found", message="That page or record could not be found."), 404

    @app.errorhandler(400)
    def bad_request(error):
        return render_template(
            "error.html", title="Request expired", message=getattr(error, "description", "Reload the page and try again.")
        ), 400

    @app.errorhandler(503)
    def service_unavailable(error):
        return render_template(
            "error.html", title="Shop data unavailable", message=getattr(error, "description", "Please contact the administrator.")
        ), 503

    return app


def run() -> None:
    from logging.handlers import RotatingFileHandler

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
    app = create_app(app_data)
    host = "127.0.0.1"
    with socket.socket() as probe:
        probe.bind((host, 0))
        port = probe.getsockname()[1]
    address = f"http://{host}:{port}/admin/login"
    try:
        from waitress import serve

        server = threading.Thread(
            target=serve,
            args=(app,),
            kwargs={"host": host, "port": port, "threads": 4},
            daemon=True,
        )
    except ImportError:
        LOG.warning("Waitress is unavailable; using the loopback-only Werkzeug fallback server")
        from werkzeug.serving import make_server

        local_server = make_server(host, port, app, threaded=True)
        server = threading.Thread(target=local_server.serve_forever, daemon=True)

    server.start()
    ready = False
    for _ in range(40):
        try:
            with urllib.request.urlopen(address, timeout=0.25):
                ready = True
                break
        except Exception:
            time.sleep(0.1)
    if not ready:
        LOG.error("Billing web server did not start at %s", address)
        print("Billing System could not start its local web server. Check billing.log for details.")
        return
    webbrowser.open_new_tab(address)
    print(f"Billing System is running at {address} (Ctrl+C to stop).")
    try:
        server.join()
    except KeyboardInterrupt:
        LOG.info("Billing web server stopped by user")
