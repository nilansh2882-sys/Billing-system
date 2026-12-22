"""WSGI entry point used by the hosted deployment."""

from __future__ import annotations

import os

from billing_app.web import create_app

app = create_app(os.environ.get("BILLING_DATA_DIR", "/data"))
