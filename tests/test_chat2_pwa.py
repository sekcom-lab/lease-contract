"""Verification tests for Chat 2 PWA & OTP-Free Frontend Integration:
- GET / returns 200 HTML with PWA manifest link, Apple Web App meta tags, and zero OTP/debug_otp strings
- GET /static/manifest.json returns 200 valid JSON (LeaseFlow TH, standalone, 192 & 512 icons)
- GET /sw.js returns 200 with PDPA bypass rules (/api/, X-Amz-Signature=, token=, .pdf)
- GET /static/icon-192.png and /static/icon-512.png return 200 PNG
- GET /health returns 200 when database is connected
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient


def test_pwa_assets_health_and_zero_otp(integration_ctx, monkeypatch) -> None:
    client: TestClient = integration_ctx["client"]
    monkeypatch.setattr("app.main.check_db_health", lambda: True)

    # 1. /health returns 200 ok when DB is connected
    health_res = client.get("/health")
    assert health_res.status_code == 200, health_res.text
    health_data = health_res.json()
    assert health_data["status"] == "ok"
    assert health_data["database"] == "connected"

    # 2. / returns 200 static/index.html with PWA tags & zero OTP/debug_otp
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "text/html" in root_res.headers.get("content-type", "")
    html = root_res.text
    assert 'rel="manifest"' in html
    assert "/static/manifest.json" in html
    assert 'name="apple-mobile-web-app-capable"' in html
    assert 'rel="apple-touch-icon"' in html
    assert not re.search(r"otp|debug_otp", html, re.IGNORECASE), "Found residual OTP reference in static/index.html"

    # Verify required Chat 2 features exist in static/index.html
    for marker in (
        "sign_token",
        "/invite-link",
        "/purge-identity",
        "/convert-to-lease",
        "firstSignerImmutabilityWarn",
        "purgeIdentityModal",
        "signature_image_base64",
        "accepted_terms",
    ):
        assert marker in html, f"Missing expected marker '{marker}' in static/index.html"

    # 3. /static/manifest.json returns 200 valid PWA manifest
    manifest_res = client.get("/static/manifest.json")
    assert manifest_res.status_code == 200
    manifest = manifest_res.json()
    assert manifest["name"] == "LeaseFlow TH"
    assert manifest["display"] == "standalone"
    icon_srcs = {item["src"] for item in manifest["icons"]}
    assert "/static/icon-192.png" in icon_srcs
    assert "/static/icon-512.png" in icon_srcs
    assert not re.search(r"otp|debug_otp", manifest_res.text, re.IGNORECASE)

    # 4. /sw.js returns 200 with PDPA no-cache bypass guards
    sw_res = client.get("/sw.js")
    assert sw_res.status_code == 200
    assert sw_res.headers.get("service-worker-allowed") == "/"
    sw_lower = sw_res.text.lower()
    for must_bypass in ("/api/", "x-amz-signature=", "token=", ".pdf"):
        assert must_bypass in sw_lower, f"Missing PDPA bypass rule '{must_bypass}' in static/sw.js"
    assert not re.search(r"otp|debug_otp", sw_res.text, re.IGNORECASE)

    # 5. PWA Icons return 200 PNG
    for icon_path in ("/static/icon-192.png", "/static/icon-512.png"):
        icon_res = client.get(icon_path)
        assert icon_res.status_code == 200
        assert icon_res.content.startswith(b"\x89PNG\r\n\x1a\n")
