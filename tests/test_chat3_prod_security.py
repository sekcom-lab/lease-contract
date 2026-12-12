"""Chat 3 Production Hardening, Resend OTP, GitHub Actions & Security Audit Tests."""

from __future__ import annotations

from pathlib import Path

import yaml

from scripts.verify_prod_security import (
    check_config_defaults,
    check_pdpa_cron_and_otp_and_security,
    check_yaml_workflows,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_github_actions_workflows_yaml_and_security() -> None:
    check_yaml_workflows()


def test_production_config_hygiene_and_defaults() -> None:
    check_config_defaults()


def test_pdpa_cron_auth_resend_otp_and_security_regressions() -> None:
    check_pdpa_cron_and_otp_and_security()


def test_frontend_and_sw_security_hardening() -> None:
    html = (PROJECT_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    sw = (PROJECT_ROOT / "static" / "sw.js").read_text(encoding="utf-8")

    # OTP Spam/Junk folder guidance + debugOtpBar hidden when debug_otp absent
    assert "Spam/Junk" in html
    assert "MAIL_SERVICE_NOT_CONFIGURED" in html
    assert "isSafeHttpOrRelativeUrl" in html
    # QR rendered safely via DOM element + data:image/png;base64, check (no raw innerHTML sink)
    assert 'startsWith("data:image/png;base64,")' in html
    assert "wrap.replaceChildren(qrImg)" in html
    # Never uses localStorage
    assert "localStorage." not in html
    assert "localStorage[" not in html

    # Service Worker excludes /api/, signed URLs, tokens, PDFs, private images
    for pattern in ("/api/", "x-amz-signature=", "token=", ".pdf", ".jpg", ".webp", ".heic"):
        assert pattern in sw.lower(), f"Missing SW exclusion pattern: {pattern}"

    # Render YAML parses cleanly
    render_doc = yaml.safe_load((PROJECT_ROOT / "render.yaml").read_text(encoding="utf-8"))
    assert render_doc["services"][0]["plan"] == "free"
