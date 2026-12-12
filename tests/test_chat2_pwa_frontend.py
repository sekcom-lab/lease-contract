"""Verification tests for Chat 2 PWA Frontend, Manifest, Icons, and PDPA-Safe Service Worker."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"


def test_pwa_routes_and_static_assets() -> None:
    app = create_app()
    client = TestClient(app)

    # 1. Root serves static/index.html with PWA & Apple Web App Meta Tags
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "text/html" in root_res.headers["content-type"]
    html = root_res.text
    assert 'rel="manifest"' in html
    assert 'name="apple-mobile-web-app-capable"' in html
    assert "LeaseFlow TH" in html
    assert "sessionStorage" in html
    # Strict PDPA check: frontend must never access localStorage API
    assert "localStorage." not in html
    assert "localStorage[" not in html

    # 2. Manifest served at both /static/manifest.json and /manifest.json
    for path in ("/static/manifest.json", "/manifest.json"):
        m_res = client.get(path)
        assert m_res.status_code == 200, path
        manifest = json.loads(m_res.text)
        assert manifest["name"] == "LeaseFlow TH"
        assert manifest["display"] == "standalone"
        assert manifest["theme_color"] == "#1e3a5f"
        icon_srcs = {item["src"] for item in manifest["icons"]}
        assert "/static/icon-192.png" in icon_srcs
        assert "/static/icon-512.png" in icon_srcs

    # 3. Icons & favicon exist and return valid PNG magic bytes
    for icon_path in ("/static/icon-192.png", "/static/icon-512.png", "/favicon.ico"):
        icon_res = client.get(icon_path)
        assert icon_res.status_code == 200, icon_path
        assert icon_res.content.startswith(b"\x89PNG\r\n\x1a\n")

    # 4. Service Worker served at /sw.js (with Service-Worker-Allowed: /) & /static/sw.js
    sw_res = client.get("/sw.js")
    assert sw_res.status_code == 200
    assert sw_res.headers.get("service-worker-allowed") == "/"
    assert "no-cache" in sw_res.headers.get("cache-control", "")
    sw_text = sw_res.text
    assert "/api/" in sw_text
    assert "x-amz-signature=" in sw_text.lower()
    assert "token=" in sw_text.lower()

    static_sw_res = client.get("/static/sw.js")
    assert static_sw_res.status_code == 200


def test_frontend_wires_all_required_api_endpoints_and_error_codes() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    # Verify all required Same-Origin API paths are wired
    required_paths = [
        "/api/v1/auth/login",
        "/api/v1/auth/register",
        "/api/v1/auth/me",
        "/api/v1/properties",
        "/api/v1/contracts",
        "/parties",
        "/invite-link",
        "/payments",
        "/qr",
        "/slip",
        "/slip/signed-url",
        "/verify",
        "/consents",
        "/attachments",
        "/attachments/signed-urls",
        "/attachments/reorder",
        "/submit",
        "/sign/request-otp",
        "/sign",
        "/pdf/status",
        "/pdf/signed-url",
        "/pdf/retry",
        "/audit-logs",
        "/convert-to-lease",
    ]
    for path in required_paths:
        assert path in html, f"Missing API path in static/index.html: {path}"

    # Verify all required backend error codes have dedicated messages
    required_errors = [
        "CONTRACT_LOCKED",
        "PROPERTY_ALREADY_BOOKED",
        "OCPB_DEPOSIT_EXCEEDED",
        "PDPA_CONSENT_REQUIRED",
        "ATTACHMENT_LIMIT_REACHED",
        "INVALID_SIGNING_ORDER",
        "SIGNING_ORDER_NOT_READY",
        "OTP_LOCKED",
    ]
    for err_code in required_errors:
        assert err_code in html, f"Missing error code handler in static/index.html: {err_code}"
