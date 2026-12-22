"""Admin-only shop registry and credential management."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

from werkzeug.security import check_password_hash, generate_password_hash

from .repository import BillingRepository
from .services import BillingService, ValidationError


@dataclass(frozen=True)
class ShopAccount:
    id: str
    name: str
    key_prefix: str
    status: str
    credential_version: int
    created_at: str
    last_login: str | None


class AdminRepository:
    """Stores admin credentials and shop access metadata, never shop billing data."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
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
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS admin_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shops (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
                    credential_version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_login TEXT
                );
                CREATE INDEX IF NOT EXISTS shops_status_idx ON shops(status);
                CREATE TABLE IF NOT EXISTS auth_attempts (
                    bucket TEXT PRIMARY KEY,
                    failures INTEGER NOT NULL,
                    window_started REAL NOT NULL,
                    blocked_until REAL NOT NULL DEFAULT 0
                );
                """
            )

    @staticmethod
    def _key_digest(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    @staticmethod
    def _account(row: sqlite3.Row) -> ShopAccount:
        return ShopAccount(
            row["id"], row["name"], row["key_prefix"], row["status"],
            row["credential_version"], row["created_at"], row["last_login"],
        )

    def has_admin_password(self) -> bool:
        with self._connection() as connection:
            return connection.execute(
                "SELECT 1 FROM admin_settings WHERE setting_key = 'password_hash'"
            ).fetchone() is not None

    def initialize_admin(self, password: str) -> None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM admin_settings WHERE setting_key = 'password_hash'"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO admin_settings(setting_key, setting_value) VALUES ('password_hash', ?)",
                    (generate_password_hash(password),),
                )

    def verify_admin_password(self, password: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT setting_value FROM admin_settings WHERE setting_key = 'password_hash'"
            ).fetchone()
        return bool(row and check_password_hash(row["setting_value"], password))

    def change_admin_password(self, current: str, new: str) -> None:
        if len(new) < 12:
            raise ValidationError("Admin password must be at least 12 characters.")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT setting_value FROM admin_settings WHERE setting_key = 'password_hash'"
            ).fetchone()
            if row is None or not check_password_hash(row["setting_value"], current):
                raise ValidationError("Current admin password is incorrect.")
            connection.execute(
                "UPDATE admin_settings SET setting_value = ? WHERE setting_key = 'password_hash'",
                (generate_password_hash(new),),
            )

    def create_shop(
        self,
        name: str,
        tenant_directory: str | Path,
        *,
        legacy_database: str | Path | None = None,
        import_legacy: bool = False,
    ) -> tuple[ShopAccount, str]:
        name = " ".join(name.split())
        if not name:
            raise ValidationError("Shop name is required.")
        if len(name) > 120:
            raise ValidationError("Shop name must be 120 characters or fewer.")
        legacy_path = Path(legacy_database) if legacy_database else None
        if import_legacy and (legacy_path is None or not legacy_path.is_file()):
            raise ValidationError("The existing local billing database could not be found.")

        shop_id = secrets.token_hex(16)
        key = "shop_" + secrets.token_urlsafe(32)
        key_hash = self._key_digest(key)
        prefix = key[:12] + "…"
        tenant_root = Path(tenant_directory) / shop_id
        tenant_root.mkdir(parents=True, exist_ok=False)
        tenant_database = tenant_root / "billing.sqlite3"
        try:
            if import_legacy and legacy_path is not None:
                BillingRepository(legacy_path).backup_to(tenant_database)
            repo = BillingRepository(tenant_database)
            BillingService(repo)
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            with self._connection() as connection:
                connection.execute(
                    """INSERT INTO shops
                       (id, name, key_hash, key_prefix, status, credential_version, created_at)
                       VALUES (?, ?, ?, ?, 'active', 1, ?)""",
                    (shop_id, name, key_hash, prefix, now),
                )
            account = self.get_shop(shop_id)
            if account is None:
                raise RuntimeError("The newly created shop could not be loaded.")
            return account, key
        except Exception:
            try:
                tenant_database.unlink(missing_ok=True)
                tenant_root.rmdir()
            except OSError:
                pass
            raise

    def get_shop(self, shop_id: str) -> ShopAccount | None:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM shops WHERE id = ?", (shop_id,)).fetchone()
        return self._account(row) if row else None

    def list_shops(self) -> list[ShopAccount]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM shops ORDER BY created_at DESC, name COLLATE NOCASE"
            ).fetchall()
        return [self._account(row) for row in rows]

    def authenticate_shop_key(self, key: str) -> ShopAccount | None:
        key_hash = self._key_digest(key.strip())
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM shops WHERE key_hash = ? AND status = 'active'", (key_hash,)
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE shops SET last_login = ? WHERE id = ?",
                (datetime.now().astimezone().isoformat(timespec="seconds"), row["id"]),
            )
        return self._account(row)

    def rotate_key(self, shop_id: str) -> tuple[ShopAccount, str] | None:
        key = "shop_" + secrets.token_urlsafe(32)
        with self._connection() as connection:
            cursor = connection.execute(
                """UPDATE shops SET key_hash = ?, key_prefix = ?, status = 'active',
                   credential_version = credential_version + 1 WHERE id = ?""",
                (self._key_digest(key), key[:12] + "…", shop_id),
            )
            if cursor.rowcount != 1:
                return None
        account = self.get_shop(shop_id)
        if account is None:
            return None
        return account, key

    def revoke_shop(self, shop_id: str) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """UPDATE shops SET status = 'revoked', credential_version = credential_version + 1
                   WHERE id = ? AND status = 'active'""",
                (shop_id,),
            )
        return cursor.rowcount == 1

    def login_allowed(self, bucket: str, now: float, *, window_seconds: int = 900) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT failures, window_started, blocked_until FROM auth_attempts WHERE bucket = ?",
                (bucket,),
            ).fetchone()
        if row is None:
            return True
        if row["blocked_until"] > now:
            return False
        return now - row["window_started"] >= window_seconds or row["failures"] < 8

    def record_login_failure(self, bucket: str, now: float, *, window_seconds: int = 900) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT failures, window_started FROM auth_attempts WHERE bucket = ?", (bucket,)
            ).fetchone()
            if row is None or now - row["window_started"] >= window_seconds:
                failures, started = 1, now
            else:
                failures, started = row["failures"] + 1, row["window_started"]
            blocked_until = now + window_seconds if failures >= 8 else 0
            connection.execute(
                """INSERT INTO auth_attempts(bucket, failures, window_started, blocked_until)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(bucket) DO UPDATE SET failures = excluded.failures,
                       window_started = excluded.window_started, blocked_until = excluded.blocked_until""",
                (bucket, failures, started, blocked_until),
            )

    def clear_login_failures(self, bucket: str) -> None:
        with self._connection() as connection:
            connection.execute("DELETE FROM auth_attempts WHERE bucket = ?", (bucket,))
