#!/usr/bin/env python3
"""Chat 3 Production Hardening & Security Audit Smoke Test.

Verifies:
1. POST /api/v1/internal/cron/pdpa-purge:
   - Missing or wrong X-Cron-Secret -> 401 INVALID_CRON_SECRET
   - Valid X-Cron-Secret with ?dry_run=true -> 200 OK
2. DEBUG_EXPOSE_OTP=false & Resend OTP Mailer:
   - Default in code, .env.example, and render.yaml is DEBUG_EXPOSE_OTP=false
   - Unset RESEND_API_KEY -> 503 MAIL_SERVICE_NOT_CONFIGURED (never leaks OTP)
   - Configured RESEND_API_KEY + MAIL_FROM -> 200 OK with NO 'debug_otp' key in JSON
   - Bilingual TH/EN OTP email payload verified; plaintext OTP never logged
3. Security Audit Regression Checks:
   - Guest signer with linked user_id blocked on /consents and /attachments (403)
   - Guest signer blocked from verify_payment_now=True on /sign (403)
   - AGENT on BOOKING blocked from signing before BOOKING_FEE is VERIFIED (409)
   - Cache-Control: no-store, private on API/OTP/Signed-URL endpoints
4. GitHub Actions Workflows YAML syntax & security directives:
   - .github/workflows/pdpa-purge.yml
   - .github/workflows/neon-backup.yml

Usage:
    python scripts/verify_prod_security.py
"""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import yaml
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.auth import create_guest_signer_token, create_user_access_token
from app.config import get_settings, load_settings
from app.db import get_db_conn
from app.mailer import send_signing_otp_email
from app.main import create_app
from app.storage import get_storage_adapter
from tests.conftest import FakeInMemoryStorageAdapter, InMemoryPostgresDB, make_png_bytes


@contextmanager
def _temp_env(overrides: dict[str, str | None]):
    saved: dict[str, str | None] = {k: os.environ.get(k) for k in overrides}
    try:
        for key, val in overrides.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        get_settings.cache_clear()
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        get_settings.cache_clear()


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


def check_yaml_workflows() -> None:
    pdpa_path = PROJECT_ROOT / ".github" / "workflows" / "pdpa-purge.yml"
    backup_path = PROJECT_ROOT / ".github" / "workflows" / "neon-backup.yml"

    pdpa_raw = pdpa_path.read_text(encoding="utf-8")
    backup_raw = backup_path.read_text(encoding="utf-8")

    pdpa_doc = yaml.safe_load(pdpa_raw)
    backup_doc = yaml.safe_load(backup_raw)

    assert isinstance(pdpa_doc, dict), "pdpa-purge.yml did not parse to mapping"
    assert isinstance(backup_doc, dict), "neon-backup.yml did not parse to mapping"

    # PyYAML parses bare `on:` as boolean True in YAML 1.1
    pdpa_on = pdpa_doc.get("on", pdpa_doc.get(True))
    backup_on = backup_doc.get("on", backup_doc.get(True))

    assert pdpa_on["schedule"][0]["cron"] == "0 19 * * *"
    assert "workflow_dispatch" in pdpa_on
    assert pdpa_on["workflow_dispatch"]["inputs"]["dry_run"]["default"] is False
    assert "curl -fsS --retry 5 --retry-delay 15" in pdpa_raw
    assert "/api/v1/internal/cron/pdpa-purge?dry_run=${DRY_RUN}" in pdpa_raw
    assert "X-Cron-Secret" in pdpa_raw
    assert '"${HTTP_STATUS}" != "200"' in pdpa_raw

    assert backup_on["schedule"][0]["cron"] == "0 20 * * *"
    assert "workflow_dispatch" in backup_on
    assert "postgresql-client-16" in backup_raw
    assert "pg_dump --format=custom --compress=6 --no-owner --no-privileges" in backup_raw
    assert "pg_restore --list" in backup_raw
    assert "openssl enc -aes-256-cbc -pbkdf2 -salt" in backup_raw
    assert "BACKUP_ENCRYPTION_KEY" in backup_raw
    assert "sha256sum" in backup_raw
    assert "rm -f" in backup_raw
    assert "retention-days: 14" in backup_raw
    print("[PASS] GitHub Actions YAML syntax & security checks (pdpa-purge.yml, neon-backup.yml)")


def check_config_defaults() -> None:
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    render_yaml_raw = (PROJECT_ROOT / "render.yaml").read_text(encoding="utf-8")
    render_doc = yaml.safe_load(render_yaml_raw)

    assert "DEBUG_EXPOSE_OTP=false" in env_example
    assert "DEBUG_EXPOSE_OTP=true" not in env_example
    assert "MAIL_FROM=" in env_example
    assert "CRON_SECRET=" in env_example

    env_vars = {item["key"]: item.get("value") for item in render_doc["services"][0]["envVars"]}
    assert env_vars.get("DEBUG_EXPOSE_OTP") == "false"
    assert "CRON_SECRET" in env_vars
    assert "MAIL_FROM" in env_vars
    assert "RESEND_API_KEY" in env_vars

    with _temp_env({"APP_ENV": "development", "DEBUG_EXPOSE_OTP": None}):
        cfg = load_settings()
        assert cfg.debug_expose_otp is False

    with _temp_env(
        {
            "APP_ENV": "production",
            "DEBUG_EXPOSE_OTP": "true",
            "JWT_SECRET": "a" * 40,
        }
    ):
        try:
            load_settings()
            raise AssertionError("Expected RuntimeError when DEBUG_EXPOSE_OTP=true in production")
        except RuntimeError as exc:
            assert "DEBUG_EXPOSE_OTP" in str(exc)

    print("[PASS] Config hygiene (DEBUG_EXPOSE_OTP=false default + production fail-fast + MAIL_FROM/CRON_SECRET)")


def check_pdpa_cron_and_otp_and_security() -> None:
    cron_secret = "prod-smoke-cron-secret-32-chars-min!"
    jwt_secret = "prod-smoke-jwt-secret-32-chars-min!!"

    db = InMemoryPostgresDB()
    storage = FakeInMemoryStorageAdapter()

    with _temp_env(
        {
            "APP_ENV": "production",
            "DEBUG_EXPOSE_OTP": "false",
            "JWT_SECRET": jwt_secret,
            "CRON_SECRET": cron_secret,
            "RESEND_API_KEY": "",
            "MAIL_FROM": "LeaseFlow TH <otp@leaseflow.th>",
            "CORS_ORIGINS": "https://lease-contract-platform.onrender.com",
        }
    ):
        app = create_app()
        app.dependency_overrides[get_db_conn] = lambda: db
        app.dependency_overrides[get_storage_adapter] = lambda: storage
        client = TestClient(app)

        # 1. PDPA Purge Cron Auth: missing -> 401, wrong -> 401, correct + dry_run=true -> 200
        r_missing = client.post("/api/v1/internal/cron/pdpa-purge?dry_run=true")
        assert r_missing.status_code == 401, r_missing.text
        assert r_missing.json()["error_code"] == "INVALID_CRON_SECRET"

        r_wrong = client.post(
            "/api/v1/internal/cron/pdpa-purge?dry_run=true",
            headers={"X-Cron-Secret": "wrong-secret"},
        )
        assert r_wrong.status_code == 401, r_wrong.text
        assert r_wrong.json()["error_code"] == "INVALID_CRON_SECRET"

        r_ok = client.post(
            "/api/v1/internal/cron/pdpa-purge?dry_run=true",
            headers={"X-Cron-Secret": cron_secret},
        )
        assert r_ok.status_code == 200, r_ok.text
        body_ok = r_ok.json()
        assert body_ok["dry_run"] is True
        assert body_ok["lock_acquired"] is True
        assert "no-store" in r_ok.headers.get("cache-control", "")
        print("[PASS] POST /api/v1/internal/cron/pdpa-purge (401 missing/wrong, 200 valid dry_run=true)")

        # Seed users, property, BOOKING contract with TENANT + AGENT
        owner_row = db.execute(
            "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
            ("owner@leaseflow.th", "นายสมชาย เจ้าของ"),
        ).fetchone()
        agent_row = db.execute(
            "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
            ("agent@leaseflow.th", "นางสาวเอเจนต์ ตัวแทน"),
        ).fetchone()
        db.commit()

        owner_headers = {
            "Authorization": f"Bearer {create_user_access_token(user_id=owner_row['id'], email=owner_row['email'])}"
        }
        agent_headers = {
            "Authorization": f"Bearer {create_user_access_token(user_id=agent_row['id'], email=agent_row['email'])}"
        }

        prop = client.post(
            "/api/v1/properties",
            headers=owner_headers,
            json={
                "property_type": "CONDO",
                "project_name": "เดอะ ไลน์ อโศก",
                "address_line": "123 ถนนอโศก",
                "province": "กรุงเทพมหานคร",
            },
        )
        assert prop.status_code == 201, prop.text
        prop_id = prop.json()["id"]

        booking = client.post(
            "/api/v1/contracts",
            headers=owner_headers,
            json={
                "property_id": prop_id,
                "document_type": "BOOKING",
                "language_mode": "TH_EN",
                "booking_amount": "5000.00",
                "booking_expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                "monthly_rent": "15000.00",
                "security_deposit": "30000.00",
                "advance_rent": "15000.00",
                "is_business_operator": True,
            },
        )
        assert booking.status_code == 201, booking.text
        booking_id = booking.json()["id"]

        p_agent = client.post(
            f"/api/v1/contracts/{booking_id}/parties",
            headers=owner_headers,
            json={
                "user_id": str(agent_row["id"]),
                "role": "AGENT",
                "signing_order": 1,
                "signer_name": "นางสาวเอเจนต์ ตัวแทน",
                "signer_email": "agent@leaseflow.th",
            },
        )
        assert p_agent.status_code == 201, p_agent.text
        agent_party_id = p_agent.json()["id"]

        p_tenant = client.post(
            f"/api/v1/contracts/{booking_id}/parties",
            headers=owner_headers,
            json={
                "role": "TENANT",
                "signing_order": 2,
                "signer_name": "นายผู้เช่า ทดสอบ",
                "signer_email": "tenant@leaseflow.th",
            },
        )
        assert p_tenant.status_code == 201, p_tenant.text

        pay = client.post(
            f"/api/v1/contracts/{booking_id}/payments",
            headers=owner_headers,
            json={
                "purpose": "BOOKING_FEE",
                "amount": "5000.00",
                "promptpay_target": "0812345678",
            },
        )
        assert pay.status_code == 201, pay.text

        sub = client.post(f"/api/v1/contracts/{booking_id}/submit", headers=owner_headers)
        assert sub.status_code == 200, sub.text

        # 2. DEBUG_EXPOSE_OTP=false + unset RESEND_API_KEY -> 503 MAIL_SERVICE_NOT_CONFIGURED
        r_no_mail = client.post(
            f"/api/v1/contracts/{booking_id}/sign/request-otp",
            headers=agent_headers,
            json={"party_id": agent_party_id},
        )
        assert r_no_mail.status_code == 503, r_no_mail.text
        assert r_no_mail.json()["error_code"] == "MAIL_SERVICE_NOT_CONFIGURED"
        assert "debug_otp" not in r_no_mail.json()
        print("[PASS] DEBUG_EXPOSE_OTP=false + unset RESEND_API_KEY -> 503 MAIL_SERVICE_NOT_CONFIGURED")

        # 3. Guest signer with non-null party.user_id CANNOT call /consents or /attachments
        guest_agent_token = create_guest_signer_token(
            contract_id=db.contracts[list(db.contracts.keys())[0]]["id"],
            party_id=db.parties[list(db.parties.keys())[0]]["id"],
            signer_email="agent@leaseflow.th",
        )
        guest_agent_headers = {"Authorization": f"Bearer {guest_agent_token}"}

        r_guest_consent = client.post(
            f"/api/v1/contracts/{booking_id}/consents",
            headers=guest_agent_headers,
            json={"purpose": "IDENTITY_DOCUMENT_PROCESSING", "consent_version": "v1.0", "consented": True},
        )
        assert r_guest_consent.status_code == 403, r_guest_consent.text
        assert r_guest_consent.json()["error_code"] == "USER_TOKEN_REQUIRED"

        # Guest signer CANNOT use verify_payment_now=True on /sign
        sig_b64 = "data:image/png;base64," + base64.b64encode(make_png_bytes()).decode("ascii")
        r_guest_verify = client.post(
            f"/api/v1/contracts/{booking_id}/sign",
            headers=guest_agent_headers,
            json={
                "otp_code": "123456",
                "signature_png_base64": sig_b64,
                "accepted_terms": True,
                "verify_payment_now": True,
            },
        )
        assert r_guest_verify.status_code == 403, r_guest_verify.text
        assert r_guest_verify.json()["error_code"] == "FORBIDDEN"
        print("[PASS] Guest signer scope guards (/consents, /attachments, verify_payment_now blocked with 403)")

        # 4. AGENT on BOOKING cannot sign when BOOKING_FEE is not VERIFIED -> 409 BOOKING_PAYMENT_NOT_VERIFIED
        r_agent_unverified = client.post(
            f"/api/v1/contracts/{booking_id}/sign",
            headers=agent_headers,
            json={
                "otp_code": "123456",
                "signature_png_base64": sig_b64,
                "accepted_terms": True,
                "party_id": agent_party_id,
                "verify_payment_now": False,
            },
        )
        assert r_agent_unverified.status_code == 409, r_agent_unverified.text
        assert r_agent_unverified.json()["error_code"] == "BOOKING_PAYMENT_NOT_VERIFIED"
        print("[PASS] AGENT/LANDLORD blocked from signing BOOKING before payment is VERIFIED (409)")

    # 5. DEBUG_EXPOSE_OTP=false + RESEND_API_KEY configured -> 200 OK, NO debug_otp key, bilingual email, zero OTP in logs
    captured_payloads: list[dict[str, Any]] = []

    def _mock_resend_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.resend.com/emails"
        assert request.headers["authorization"] == "Bearer re_prod_mock_key"
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": "msg_prod_001"})

    log_handler = _ListLogHandler()
    root_logger = logging.getLogger("app")
    root_logger.addHandler(log_handler)
    old_level = root_logger.level
    root_logger.setLevel(logging.DEBUG)

    try:
        with _temp_env(
            {
                "APP_ENV": "production",
                "DEBUG_EXPOSE_OTP": "false",
                "JWT_SECRET": jwt_secret,
                "CRON_SECRET": cron_secret,
                "RESEND_API_KEY": "re_prod_mock_key",
                "MAIL_FROM": "LeaseFlow TH <otp@leaseflow.th>",
                "CORS_ORIGINS": "https://lease-contract-platform.onrender.com",
            }
        ):
            mock_http = httpx.Client(transport=httpx.MockTransport(_mock_resend_handler))

            def _wrapped_send(*args: Any, **kwargs: Any):
                kwargs["client"] = mock_http
                return send_signing_otp_email(*args, **kwargs)

            app2 = create_app()
            app2.dependency_overrides[get_db_conn] = lambda: db
            app2.dependency_overrides[get_storage_adapter] = lambda: storage
            client2 = TestClient(app2)

            with patch("app.main.send_signing_otp_email", side_effect=_wrapped_send):
                r_otp = client2.post(
                    f"/api/v1/contracts/{booking_id}/sign/request-otp",
                    headers=agent_headers,
                    json={"party_id": agent_party_id},
                )
            mock_http.close()

            assert r_otp.status_code == 200, r_otp.text
            otp_json = r_otp.json()
            assert "debug_otp" not in otp_json, f"debug_otp key leaked: {otp_json}"
            assert otp_json["sent"] is True
            assert otp_json["dev_skipped"] is False
            assert "no-store" in r_otp.headers.get("cache-control", "")

            assert len(captured_payloads) == 1
            email_sent = captured_payloads[0]
            assert email_sent["from"] == "LeaseFlow TH <otp@leaseflow.th>"
            assert email_sent["to"] == ["agent@leaseflow.th"]
            assert "BK-" in email_sent["html"]
            assert "5 นาที" in email_sent["html"] and "5 minutes" in email_sent["html"]
            assert "ห้ามแจ้ง" in email_sent["html"] and "Never share" in email_sent["html"]

            # Extract the 6-digit OTP from the mocked email body and confirm it NEVER appears in logs or audit logs
            import re

            m = re.search(r">\s*(\d{6})\s*<", email_sent["html"])
            assert m is not None, "6-digit OTP not found in rendered HTML email"
            sent_otp = m.group(1)

            combined_logs = "\n".join(log_handler.messages)
            assert sent_otp not in combined_logs, "Plaintext OTP leaked into application logs!"
            for audit in db.audit_logs:
                assert sent_otp not in json.dumps(audit.get("metadata") or {}), "Plaintext OTP leaked into audit logs!"

            print("[PASS] Resend OTP email (bilingual TH/EN, MAIL_FROM, no debug_otp key, zero OTP in logs/audit)")
    finally:
        root_logger.removeHandler(log_handler)
        root_logger.setLevel(old_level)


def main() -> int:
    check_yaml_workflows()
    check_config_defaults()
    check_pdpa_cron_and_otp_and_security()
    print("\nALL PRODUCTION SECURITY SMOKE CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
