from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path

from billing_app.admin import AdminRepository
from billing_app.repository import BillingRepository
from billing_app.web import create_app


class WebAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = create_app(self.root, testing=True, admin_password="test-admin-password-only")
        self.client = self.app.test_client()
        self.admin_repository: AdminRepository = self.app.extensions["admin_repository"]
        account, self.shop_key = self.admin_repository.create_shop(
            "Test Retail", self.app.extensions["tenant_data_directory"]
        )
        self.shop = account
        self.repository = BillingRepository(
            self.app.extensions["tenant_data_directory"] / account.id / "billing.sqlite3"
        )
        self.login_shop(self.client, self.shop_key)

    def tearDown(self) -> None:
        self.temp.cleanup()

    @staticmethod
    def csrf(client) -> str:
        with client.session_transaction() as session:
            return session["csrf_token"]

    def login_shop(self, client, key: str) -> None:
        response = client.get("/login")
        self.assertIn(response.status_code, (200, 302))
        response.close()
        response = client.post(
            "/login", data={"csrf_token": self.csrf(client), "shop_key": key}, follow_redirects=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Create invoice", response.data)
        response.close()

    def admin_client_and_key(self, name: str):
        client = self.app.test_client()
        client.get("/admin/login").close()
        login = client.post(
            "/admin/login",
            data={"csrf_token": self.csrf(client), "password": "test-admin-password-only"},
        )
        self.assertEqual(login.status_code, 302)
        login.close()
        created = client.post(
            "/admin/shops",
            data={"csrf_token": self.csrf(client), "shop_name": name},
        )
        self.assertEqual(created.status_code, 201)
        match = re.search(rb'id="issued-key">([^<]+)</code>', created.data)
        self.assertIsNotNone(match)
        key = match.group(1).decode("ascii")  # type: ignore[union-attr]
        created.close()
        return client, key

    def test_anonymous_users_cannot_open_shop_pages(self) -> None:
        anonymous = self.app.test_client()
        response = anonymous.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        response.close()

    def test_shop_key_login_cart_save_history_and_download(self) -> None:
        product = self.repository.list_products("main")[0]
        token = self.csrf(self.client)
        response = self.client.post(
            "/cart/add",
            data={"csrf_token": token, "product_id": product.id, "quantity": "2"},
        )
        self.assertEqual(response.status_code, 302)
        response.close()
        home = self.client.get("/")
        self.assertIn(product.name.encode(), home.data)
        self.assertIn(self.shop.name.encode(), home.data)
        home.close()

        invoice_response = self.client.post(
            "/invoice/save",
            data={"csrf_token": token, "customer_name": "Browser Buyer", "customer_phone": "123"},
            follow_redirects=True,
        )
        self.assertEqual(invoice_response.status_code, 200)
        self.assertIn(b"INV-0001", invoice_response.data)
        invoices = self.repository.search_invoices("Browser Buyer")
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0].lines[0].quantity, 2)
        invoice_response.close()
        downloaded = self.client.get(f"/invoices/{invoices[0].id}/export")
        self.assertEqual(downloaded.status_code, 200)
        self.assertIn(b"Browser Buyer", downloaded.data)
        downloaded.close()
        history = self.client.get("/history?q=Browser")
        self.assertIn(b"INV-0001", history.data)
        history.close()

    def test_admin_only_creates_keys_and_admin_data_has_no_invoice_tables(self) -> None:
        admin, second_key = self.admin_client_and_key("Second Retail")
        self.assertTrue(second_key.startswith("shop_"))
        self.assertIsNone(self.admin_repository.authenticate_shop_key("not-a-valid-key"))
        admin_page = admin.get("/admin")
        self.assertIn(b"Second Retail", admin_page.data)
        self.assertNotIn(b"INV-0001", admin_page.data)
        admin_page.close()
        with closing(sqlite3.connect(self.root / "admin.sqlite3")) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            stored = connection.execute("SELECT key_hash FROM shops WHERE name = 'Second Retail'").fetchone()[0]
        self.assertNotIn("invoices", tables)
        self.assertNotEqual(stored, second_key)

    def test_shop_tenant_databases_are_isolated(self) -> None:
        self.repository.list_products("main")
        admin, second_key = self.admin_client_and_key("Other Shop")
        other = self.app.test_client()
        self.login_shop(other, second_key)
        item = self.repository.list_products("main")[0]
        self.client.post(
            "/cart/add", data={"csrf_token": self.csrf(self.client), "product_id": item.id, "quantity": "1"}
        ).close()
        self.client.post(
            "/invoice/save", data={"csrf_token": self.csrf(self.client), "customer_name": "Alpha Customer"}
        ).close()
        other_history = other.get("/history?q=Alpha")
        self.assertNotIn(b"Alpha Customer", other_history.data)
        self.assertIn(b"0 lines", other.get("/").data)
        other_history.close()

    def test_key_rotation_and_revocation_end_existing_sessions(self) -> None:
        rotated = self.admin_repository.rotate_key(self.shop.id)
        self.assertIsNotNone(rotated)
        assert rotated is not None
        account, new_key = rotated
        self.assertEqual(account.status, "active")
        self.assertIsNone(self.admin_repository.authenticate_shop_key(self.shop_key))
        stale = self.client.get("/")
        self.assertEqual(stale.status_code, 302)
        stale.close()
        new_login = self.client.post(
            "/login", data={"csrf_token": self.csrf(self.client), "shop_key": new_key}
        )
        self.assertEqual(new_login.status_code, 302)
        new_login.close()

        admin = self.app.test_client()
        admin.get("/admin/login").close()
        admin.post(
            "/admin/login",
            data={"csrf_token": self.csrf(admin), "password": "test-admin-password-only"},
        ).close()
        revoked = admin.post(
            f"/admin/shops/{self.shop.id}/revoke", data={"csrf_token": self.csrf(admin)}
        )
        self.assertEqual(revoked.status_code, 302)
        revoked.close()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        response.close()

    def test_csrf_theme_security_settings_and_import_preview(self) -> None:
        missing_token = self.client.post("/cart/clear")
        self.assertEqual(missing_token.status_code, 400)
        missing_token.close()

        home = self.client.get("/")
        self.assertIn(b"Switch color theme", home.data)
        self.assertEqual(home.headers["X-Frame-Options"], "DENY")
        home.close()
        asset = self.client.get("/static/app.css")
        self.assertIn(b"html[data-theme=\"dark\"]", asset.data[:5000])
        asset.close()

        token = self.csrf(self.client)
        settings_response = self.client.post(
            "/settings",
            data={
                "csrf_token": token,
                "tax_rate": "7.5",
                "currency": "USD",
                "business_name": "Web Shop",
                "business_address": "Main Street",
                "business_phone": "555",
            },
            follow_redirects=True,
        )
        self.assertEqual(settings_response.status_code, 200)
        self.assertIn(b"Settings saved", settings_response.data)
        settings_response.close()

        preview = self.client.post(
            "/catalog/import",
            data={
                "csrf_token": token,
                "catalog": (BytesIO(b"Price,Product,Category\n12.50,bolt,Hardware\n"), "catalog.csv"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"Check catalog changes", preview.data)
        with self.client.session_transaction() as session:
            import_token = session["pending_import"]
        preview.close()
        applied = self.client.post(
            "/catalog/import/confirm",
            data={"csrf_token": token, "token": import_token, "mode": "merge"},
            follow_redirects=True,
        )
        self.assertEqual(applied.status_code, 200)
        self.assertEqual(len(self.repository.list_products(query="bolt")), 1)
        applied.close()

    def test_shop_backup_download(self) -> None:
        response = self.client.post("/backup", data={"csrf_token": self.csrf(self.client)})
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"{self.shop.id[:8]}-billing-backup.sqlite3", response.headers.get("Content-Disposition", ""))
        response.close()

    def test_shop_route_sweep_all_pages_actions_and_upload_limit(self) -> None:
        for path in ("/", "/history", "/settings", "/catalog/import"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

        admin_page = self.client.get("/admin")
        self.assertEqual(admin_page.status_code, 302)
        self.assertIn("/admin/login", admin_page.headers["Location"])
        admin_page.close()

        product = self.repository.list_products("main")[0]
        token = self.csrf(self.client)
        for path, data in (
            ("/cart/add", {"product_id": str(product.id), "quantity": "2"}),
            ("/cart/update", {"product_id": str(product.id), "quantity": "3"}),
            ("/cart/remove", {"product_id": str(product.id)}),
            ("/cart/add", {"product_id": str(product.id), "quantity": "1"}),
        ):
            response = self.client.post(path, data={"csrf_token": token, **data})
            self.assertEqual(response.status_code, 302, path)
            response.close()

        saved = self.client.post(
            "/invoice/save",
            data={"csrf_token": token, "customer_name": "Route Sweep Buyer"},
            follow_redirects=True,
        )
        self.assertEqual(saved.status_code, 200)
        invoice = self.repository.search_invoices("Route Sweep Buyer")[0]
        saved.close()
        for path in (f"/invoices/{invoice.id}", f"/invoices/{invoice.id}/export"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()
        missing = self.client.get("/invoices/999999")
        self.assertEqual(missing.status_code, 404)
        missing.close()

        settings = self.client.post(
            "/settings",
            data={
                "csrf_token": token,
                "tax_rate": "5",
                "currency": "INR",
                "business_name": "Route Sweep Shop",
            },
        )
        self.assertEqual(settings.status_code, 302)
        settings.close()

        preview = self.client.post(
            "/catalog/import",
            data={
                "csrf_token": token,
                "catalog": (BytesIO(b"Category,Product,Price\nTools,Route Sweep Item,19.50\n"), "items.csv"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(preview.status_code, 200)
        with self.client.session_transaction() as session:
            import_token = session["pending_import"]
        preview.close()
        cancelled = self.client.post(
            "/catalog/import/cancel", data={"csrf_token": token}
        )
        self.assertEqual(cancelled.status_code, 302)
        cancelled.close()
        stale_preview = self.client.post(
            "/catalog/import/confirm",
            data={"csrf_token": token, "token": import_token, "mode": "merge"},
        )
        self.assertEqual(stale_preview.status_code, 404)
        stale_preview.close()

        large_upload = self.client.post(
            "/catalog/import",
            data={
                "csrf_token": token,
                "catalog": (BytesIO(b"x" * (10 * 1024 * 1024 + 1)), "too-large.csv"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(large_upload.status_code, 413)
        large_upload.close()

        cleared = self.client.post("/cart/clear", data={"csrf_token": token})
        self.assertEqual(cleared.status_code, 302)
        cleared.close()
        backup = self.client.post("/backup", data={"csrf_token": token})
        self.assertEqual(backup.status_code, 200)
        backup.close()
        signed_out = self.client.post("/logout", data={"csrf_token": token})
        self.assertEqual(signed_out.status_code, 302)
        signed_out.close()
        anonymous_after_logout = self.client.get("/")
        self.assertEqual(anonymous_after_logout.status_code, 302)
        self.assertIn("/login", anonymous_after_logout.headers["Location"])
        anonymous_after_logout.close()

    def test_admin_route_sweep_create_rotate_revoke_password_and_logout(self) -> None:
        admin = self.app.test_client()
        login_page = admin.get("/admin/login")
        self.assertEqual(login_page.status_code, 200)
        login_page.close()
        token = self.csrf(admin)
        invalid_login = admin.post(
            "/admin/login", data={"csrf_token": token, "password": "wrong-admin-password"}
        )
        self.assertEqual(invalid_login.status_code, 401)
        invalid_login.close()
        valid_login = admin.post(
            "/admin/login", data={"csrf_token": token, "password": "test-admin-password-only"}
        )
        self.assertEqual(valid_login.status_code, 302)
        valid_login.close()

        page = admin.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Test Retail", page.data)
        page.close()
        shop_home = admin.get("/")
        self.assertEqual(shop_home.status_code, 302)
        self.assertIn("/admin", shop_home.headers["Location"])
        shop_home.close()

        created = admin.post(
            "/admin/shops", data={"csrf_token": self.csrf(admin), "shop_name": "Sweep Shop"}
        )
        self.assertEqual(created.status_code, 201)
        match = re.search(rb'id="issued-key">([^<]+)</code>', created.data)
        self.assertIsNotNone(match)
        first_key = match.group(1).decode("ascii")  # type: ignore[union-attr]
        created.close()

        new_shop = next(shop for shop in self.admin_repository.list_shops() if shop.name == "Sweep Shop")
        rotated = admin.post(
            f"/admin/shops/{new_shop.id}/rotate", data={"csrf_token": self.csrf(admin)}
        )
        self.assertEqual(rotated.status_code, 200)
        match = re.search(rb'id="issued-key">([^<]+)</code>', rotated.data)
        self.assertIsNotNone(match)
        active_key = match.group(1).decode("ascii")  # type: ignore[union-attr]
        self.assertNotEqual(first_key, active_key)
        rotated.close()

        shop_client = self.app.test_client()
        shop_login = shop_client.get("/login")
        shop_login.close()
        bad_key = shop_client.post(
            "/login", data={"csrf_token": self.csrf(shop_client), "shop_key": first_key}
        )
        self.assertEqual(bad_key.status_code, 401)
        bad_key.close()
        good_key = shop_client.post(
            "/login", data={"csrf_token": self.csrf(shop_client), "shop_key": active_key}
        )
        self.assertEqual(good_key.status_code, 302)
        good_key.close()

        revoked = admin.post(
            f"/admin/shops/{new_shop.id}/revoke", data={"csrf_token": self.csrf(admin)}
        )
        self.assertEqual(revoked.status_code, 302)
        revoked.close()
        revoked_shop_page = shop_client.get("/")
        self.assertEqual(revoked_shop_page.status_code, 302)
        self.assertIn("/login", revoked_shop_page.headers["Location"])
        revoked_shop_page.close()

        changed = admin.post(
            "/admin/password",
            data={
                "csrf_token": self.csrf(admin),
                "current_password": "test-admin-password-only",
                "new_password": "new-admin-password-over-12",
                "confirm_password": "new-admin-password-over-12",
            },
        )
        self.assertEqual(changed.status_code, 302)
        changed.close()
        signed_out = admin.post("/admin/logout", data={"csrf_token": self.csrf(admin)})
        self.assertEqual(signed_out.status_code, 302)
        signed_out.close()
        after_logout = admin.get("/admin")
        self.assertEqual(after_logout.status_code, 302)
        self.assertIn("/admin/login", after_logout.headers["Location"])
        after_logout.close()

        new_admin_login_page = admin.get("/admin/login")
        new_admin_login_page.close()
        final_login = admin.post(
            "/admin/login",
            data={"csrf_token": self.csrf(admin), "password": "new-admin-password-over-12"},
        )
        self.assertEqual(final_login.status_code, 302)
        final_login.close()

    def test_shop_and_admin_login_throttles_after_eight_failures(self) -> None:
        client = self.app.test_client()
        client.get("/login", environ_overrides={"REMOTE_ADDR": "203.0.113.11"}).close()
        token = self.csrf(client)
        for attempt in range(8):
            response = client.post(
                "/login",
                data={"csrf_token": token, "shop_key": f"bad-shop-key-{attempt}"},
                environ_overrides={"REMOTE_ADDR": "203.0.113.11"},
            )
            self.assertEqual(response.status_code, 401)
            response.close()
        blocked_shop = client.post(
            "/login",
            data={"csrf_token": token, "shop_key": self.shop_key},
            environ_overrides={"REMOTE_ADDR": "203.0.113.11"},
        )
        self.assertEqual(blocked_shop.status_code, 429)
        blocked_shop.close()

        admin = self.app.test_client()
        admin.get("/admin/login", environ_overrides={"REMOTE_ADDR": "203.0.113.12"}).close()
        admin_token = self.csrf(admin)
        for _attempt in range(8):
            response = admin.post(
                "/admin/login",
                data={"csrf_token": admin_token, "password": "bad-admin-password"},
                environ_overrides={"REMOTE_ADDR": "203.0.113.12"},
            )
            self.assertEqual(response.status_code, 401)
            response.close()
        blocked_admin = admin.post(
            "/admin/login",
            data={"csrf_token": admin_token, "password": "test-admin-password-only"},
            environ_overrides={"REMOTE_ADDR": "203.0.113.12"},
        )
        self.assertEqual(blocked_admin.status_code, 429)
        blocked_admin.close()


if __name__ == "__main__":
    unittest.main()
