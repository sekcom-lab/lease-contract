"""Verification tests for Chat 1 Lightweight Single-Container Backend:
- DATABASE_URL hygiene (stripping quotes, whitespace, newlines, 'psql ' prefix, enforcing sslmode=require)
- STORAGE_PROVIDER=local (.local_storage/ + temporary signed token endpoint with Cache-Control: no-store, private)
- Lightweight Auth: POST /api/v1/auth/register, POST /api/v1/auth/login (PBKDF2-HMAC + JWT), GET /api/v1/auth/me
- 7-day Scoped Signing Link: POST /api/v1/contracts/{id}/parties/{party_id}/invite-link (scope=SIGN_PARTY, role, /?sign_token=...)
- Zero OTP / Zero Cron: /sign/request-otp and /internal/cron/pdpa-purge do not exist (404)
- Booking Flow: PromptPay EMVCo QR -> Guest slip upload -> Guard blocking guest verify -> Direct Atomic E-Sign (NO OTP) ->
  Landlord verify_payment_now + E-Sign -> Background PDF COMPLETED -> Convert-to-Lease with booking deduction
- Manual PDPA Identity Purge: POST /api/v1/contracts/{id}/purge-identity (owner-only, terminal statuses, locked contract exception)
"""

from __future__ import annotations

import base64
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.auth import hash_password, verify_password
from app.db import resolve_neon_dsn, sanitize_database_url
from app.main import create_app
from app.storage import LocalStorageAdapter, get_storage_adapter


def _make_png_base64() -> str:
    img = Image.new("RGBA", (240, 80), (255, 255, 255, 0))
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    finally:
        buf.close()
        img.close()


def _make_jpeg_bytes(color: tuple[int, int, int] = (30, 80, 160)) -> bytes:
    img = Image.new("RGB", (600, 400), color)
    buf = io.BytesIO()
    try:
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()
    finally:
        buf.close()
        img.close()


def test_database_url_hygiene_and_ssl_enforcement() -> None:
    messy_dsn = '  psql "postgresql://user:pass@ep-cool.ap-southeast-1.aws.neon.tech/lease_db?sslmode=require"  \n'
    cleaned = sanitize_database_url(messy_dsn)
    assert cleaned == "postgresql://user:pass@ep-cool.ap-southeast-1.aws.neon.tech/lease_db?sslmode=require"

    resolved, kwargs = resolve_neon_dsn(messy_dsn)
    assert resolved == cleaned
    assert kwargs["row_factory"] is not None

    # Auto-enforces sslmode=require when missing from query string
    resolved_no_ssl, kwargs_no_ssl = resolve_neon_dsn(
        "  'postgresql://user:pass@ep-cool.neon.tech/lease_db'  "
    )
    assert resolved_no_ssl == "postgresql://user:pass@ep-cool.neon.tech/lease_db"
    assert kwargs_no_ssl.get("sslmode") == "require"

    # Rejects insecure sslmode=disable
    with pytest.raises(ValueError, match="sslmode"):
        resolve_neon_dsn("postgresql://user:pass@ep-cool.neon.tech/lease_db?sslmode=disable")


def test_pbkdf2_password_hashing_roundtrip() -> None:
    hashed = hash_password("StrongPass!2026")
    assert hashed.startswith("pbkdf2_sha256$")
    assert verify_password("StrongPass!2026", hashed) is True
    assert verify_password("WrongPass!2026", hashed) is False
    assert verify_password("StrongPass!2026", "malformed") is False


def test_local_storage_adapter_and_signed_download_endpoint(tmp_path: Path) -> None:
    secret = "test-local-storage-secret-at-least-32-bytes!"
    adapter = LocalStorageAdapter(
        base_dir=tmp_path / ".local_storage",
        bucket="lease-private",
        signing_secret=secret,
    )

    key = adapter.upload_bytes(
        "contracts/test-1/sample.pdf",
        b"%PDF-1.4\nhello",
        content_type="application/pdf",
        upsert=True,
    )
    assert key == "contracts/test-1/sample.pdf"
    assert adapter.download_bytes(key) == b"%PDF-1.4\nhello"

    signed_url = adapter.create_signed_url(key, expires_in=600)
    assert signed_url.startswith("/api/v1/storage/local?token=")

    app = create_app()
    app.dependency_overrides[get_storage_adapter] = lambda: adapter
    client = TestClient(app)

    res = client.get(signed_url)
    assert res.status_code == 200
    assert res.content == b"%PDF-1.4\nhello"
    assert res.headers["content-type"].startswith("application/pdf")
    assert "no-store" in res.headers["cache-control"]
    assert "private" in res.headers["cache-control"]

    # Expired token must be rejected with 401
    expired_token = jwt.encode(
        {
            "token_type": "local_storage_signed_url",
            "bucket": "lease-private",
            "object_key": key,
            "exp": int((datetime.now(timezone.utc) - timedelta(seconds=10)).timestamp()),
        },
        secret,
        algorithm="HS256",
    )
    expired_res = client.get(f"/api/v1/storage/local?token={expired_token}")
    assert expired_res.status_code == 401
    assert expired_res.json()["error_code"] == "SIGNED_URL_EXPIRED"

    # Delete is idempotent
    adapter.delete_object(key)
    adapter.delete_object(key)
    assert client.get(signed_url).status_code == 404


def test_scoped_link_direct_esign_booking_to_lease_and_manual_pdpa_purge(integration_ctx) -> None:
    client: TestClient = integration_ctx["client"]
    storage = integration_ctx["storage"]

    # 1. Root endpoint responds cleanly and OTP/Cron endpoints are removed
    assert client.get("/").status_code == 200
    assert client.post("/api/v1/internal/cron/pdpa-purge").status_code == 404

    # 2. Register & login landlord
    reg_res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "Landlord.New@Example.com",
            "password": "MyPassword123!",
            "full_name": "นายทดสอบ ระบบเช่า",
            "full_name_en": "Mr. Test Landlord",
            "phone": "0812345678",
        },
    )
    assert reg_res.status_code == 201, reg_res.text
    assert reg_res.json()["user"]["email"] == "landlord.new@example.com"
    assert "no-store" in reg_res.headers.get("cache-control", "")

    # Duplicate email -> 409
    dup_res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "landlord.new@example.com",
            "password": "AnotherPassword123!",
            "full_name": "ซ้ำ",
        },
    )
    assert dup_res.status_code == 409

    # Wrong password -> 401
    assert client.post(
        "/api/v1/auth/login",
        json={"email": "landlord.new@example.com", "password": "WrongPassword!"},
    ).status_code == 401

    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "LANDLORD.NEW@example.com", "password": "MyPassword123!"},
    )
    assert login_res.status_code == 200, login_res.text
    landlord_headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}
    landlord_user_id = login_res.json()["user"]["id"]

    # 3. Create Property + BOOKING + Parties (Tenant order 1, Landlord order 2)
    prop_res = client.post(
        "/api/v1/properties",
        headers=landlord_headers,
        json={
            "property_type": "CONDO",
            "project_name": "เดอะ ไลน์ อโศก",
            "address_line": "123 ถนนอโศก-ดินแดง",
            "province": "กรุงเทพมหานคร",
            "property_specs": {
                "unit_number": "2201",
                "floor": 22,
                "area_sqm": 34.5,
                "project_name_en": "The Line Asoke",
                "address_en": "123 Asoke-Din Daeng Rd, Bangkok",
            },
        },
    )
    assert prop_res.status_code == 201, prop_res.text
    prop_id = prop_res.json()["id"]

    booking_res = client.post(
        "/api/v1/contracts",
        headers=landlord_headers,
        json={
            "property_id": prop_id,
            "document_type": "BOOKING",
            "language_mode": "TH_EN",
            "booking_amount": "5000.00",
            "monthly_rent": "15000.00",
            "security_deposit": "30000.00",
            "advance_rent": "15000.00",
            "is_business_operator": True,
        },
    )
    assert booking_res.status_code == 201, booking_res.text
    booking_id = booking_res.json()["id"]

    # Confirm removed OTP endpoint returns 404
    assert client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=landlord_headers,
    ).status_code == 404

    tenant_party_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=landlord_headers,
        json={
            "role": "TENANT",
            "signing_order": 1,
            "signer_name": "นางสาวลูกค้า ทดสอบ",
            "signer_name_en": "Ms. Guest Tenant",
            "signer_email": "guest.tenant@example.com",
        },
    )
    assert tenant_party_res.status_code == 201, tenant_party_res.text
    tenant_party_id = tenant_party_res.json()["id"]

    landlord_party_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=landlord_headers,
        json={
            "user_id": landlord_user_id,
            "role": "LANDLORD",
            "signing_order": 2,
            "signer_name": "นายทดสอบ ระบบเช่า",
            "signer_name_en": "Mr. Test Landlord",
            "signer_email": "landlord.new@example.com",
        },
    )
    assert landlord_party_res.status_code == 201, landlord_party_res.text

    # Create Booking Payment BEFORE submitting booking
    pay_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments",
        headers=landlord_headers,
        json={
            "purpose": "BOOKING_FEE",
            "amount": "5000.00",
            "promptpay_target": "0812345678",
        },
    )
    assert pay_res.status_code == 201, pay_res.text
    payment_id = pay_res.json()["id"]

    # Submit booking -> PENDING_SIGNATURE
    submit_res = client.post(f"/api/v1/contracts/{booking_id}/submit", headers=landlord_headers)
    assert submit_res.status_code == 200, submit_res.text
    assert submit_res.json()["status"] == "PENDING_SIGNATURE"

    # 4. Issue 7-day Scoped Signing Link (default 10080 mins, scope=SIGN_PARTY, role=TENANT)
    invite_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties/{tenant_party_id}/invite-link",
        headers=landlord_headers,
    )
    assert invite_res.status_code == 200, invite_res.text
    invite_data = invite_res.json()
    assert invite_data["expires_in_minutes"] == 10080
    assert invite_data["scope"] == "SIGN_PARTY"
    assert invite_data["role"] == "TENANT"
    assert invite_data["invite_url"].startswith("/?sign_token=")

    guest_headers = {"Authorization": f"Bearer {invite_data['token']}"}

    # Verify JWT claims & /auth/me
    me_res = client.get("/api/v1/auth/me", headers=guest_headers)
    assert me_res.status_code == 200
    assert me_res.json()["principal_type"] == "guest_signer"
    assert me_res.json()["role"] == "TENANT"
    assert me_res.json()["scope"] == "SIGN_PARTY"
    assert me_res.json()["scoped_contract_id"] == booking_id

    # 5. PromptPay QR + Guest Slip Upload + Verify Guard
    qr_res = client.get(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/qr",
        headers=guest_headers,
    )
    assert qr_res.status_code == 200, qr_res.text
    assert qr_res.json()["qr_image_base64"].startswith("data:image/png;base64,")
    assert "54075000.00" in qr_res.json()["payload"]

    # Guest uploads transfer slip
    slip_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        files={"file": ("slip.jpg", _make_jpeg_bytes(), "image/jpeg")},
        data={"transfer_ref_no": "REF-2026-0001"},
    )
    assert slip_res.status_code == 200, slip_res.text
    assert slip_res.json()["payment_status"] == "SLIP_UPLOADED"

    # Guest MUST NOT be allowed to verify payment slip
    guest_verify = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/verify",
        headers=guest_headers,
        json={"status": "VERIFIED"},
    )
    assert guest_verify.status_code == 403

    # 6. Direct Atomic E-Sign (NO OTP) via Scoped Link
    sig_b64 = _make_png_base64()

    # Must accept terms first
    bad_terms = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={"signature_image_base64": sig_b64, "accepted_terms": False},
    )
    assert bad_terms.status_code == 422

    # Guest cannot pass verify_payment_now=True
    guest_verify_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={
            "signature_image_base64": sig_b64,
            "accepted_terms": True,
            "verify_payment_now": True,
        },
    )
    assert guest_verify_sign.status_code == 403

    # Landlord cannot sign out of order (tenant is order 1)
    out_of_order = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=landlord_headers,
        json={"signature_image_base64": sig_b64, "accepted_terms": True},
    )
    assert out_of_order.status_code == 409

    # Tenant signs directly via Scoped Link -> SCOPED_LINK_ESIGN + contract auto-locked
    tenant_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={"signature_image_base64": sig_b64, "accepted_terms": True},
    )
    assert tenant_sign.status_code == 200, tenant_sign.text
    assert tenant_sign.json()["party"]["sign_status"] == "SIGNED"
    assert tenant_sign.json()["party"]["verification_method"] == "SCOPED_LINK_ESIGN"
    assert tenant_sign.json()["is_locked"] is True
    assert tenant_sign.json()["all_parties_signed"] is False

    # Scoped Link cannot be used to sign again after SIGNED
    resign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={"signature_image_base64": sig_b64, "accepted_terms": True},
    )
    assert resign.status_code == 409
    assert resign.json()["error_code"] == "ALREADY_SIGNED"

    # Landlord cannot sign booking while payment is still SLIP_UPLOADED without verify_payment_now
    landlord_no_verify = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=landlord_headers,
        json={"signature_image_base64": sig_b64, "accepted_terms": True},
    )
    assert landlord_no_verify.status_code == 409
    assert landlord_no_verify.json()["error_code"] == "BOOKING_PAYMENT_NOT_VERIFIED"

    # Landlord signs with verify_payment_now=True -> ACCOUNT_ESIGN + PDF generated
    landlord_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=landlord_headers,
        json={
            "signature_image_base64": sig_b64,
            "accepted_terms": True,
            "verify_payment_now": True,
        },
    )
    assert landlord_sign.status_code == 200, landlord_sign.text
    assert landlord_sign.json()["party"]["verification_method"] == "ACCOUNT_ESIGN"
    assert landlord_sign.json()["all_parties_signed"] is True

    # Background PDF task completed
    pdf_status = client.get(f"/api/v1/contracts/{booking_id}/pdf/status", headers=landlord_headers)
    assert pdf_status.status_code == 200
    assert pdf_status.json()["pdf_status"] == "COMPLETED"
    assert pdf_status.json()["final_pdf_sha256"]

    pdf_url_res = client.get(
        f"/api/v1/contracts/{booking_id}/pdf/signed-url",
        headers=landlord_headers,
    )
    assert pdf_url_res.status_code == 200
    assert "no-store" in pdf_url_res.headers.get("cache-control", "")

    # 7. Convert Booking -> Lease (atomic deduction + closes booking to ENDED)
    conv_res = client.post(
        f"/api/v1/contracts/{booking_id}/convert-to-lease",
        headers=landlord_headers,
        json={
            "start_date": "2027-01-01",
            "end_date": "2027-12-31",
        },
    )
    assert conv_res.status_code == 201, conv_res.text
    conv_data = conv_res.json()
    lease_id = conv_data["lease"]["id"]
    assert conv_data["source_booking_status"] == "ENDED"
    assert conv_data["verified_booking_amount"] == "5000.00"
    assert conv_data["net_movein_payable"] == "40000.00"

    # Guest token from booking MUST NOT access the new lease contract (IDOR guard)
    assert client.get(f"/api/v1/contracts/{lease_id}", headers=guest_headers).status_code == 403

    # 8. Manual PDPA Identity Purge on locked terminated lease
    consent_res = client.post(
        f"/api/v1/contracts/{lease_id}/consents",
        headers=landlord_headers,
        json={"purpose": "IDENTITY_DOCUMENT_PROCESSING", "consented": True},
    )
    assert consent_res.status_code == 201, consent_res.text

    att_res = client.post(
        f"/api/v1/contracts/{lease_id}/attachments",
        headers=landlord_headers,
        files={"file": ("id_card.jpg", _make_jpeg_bytes((120, 40, 40)), "image/jpeg")},
        data={"category": "IDENTITY_OWNERSHIP", "caption": "สำเนาบัตรประชาชน"},
    )
    assert att_res.status_code == 201, att_res.text
    att_id = att_res.json()["id"]

    # Submit & have landlord sign (party order 2 needs order 1 first, so sign tenant via new invite link)
    assert client.post(f"/api/v1/contracts/{lease_id}/submit", headers=landlord_headers).status_code == 200
    lease_detail = client.get(f"/api/v1/contracts/{lease_id}", headers=landlord_headers).json()
    lease_tenant_id = next(p["id"] for p in lease_detail["parties"] if p["role"] == "TENANT")
    lease_invite = client.post(
        f"/api/v1/contracts/{lease_id}/parties/{lease_tenant_id}/invite-link",
        headers=landlord_headers,
    ).json()
    lease_guest_headers = {"Authorization": f"Bearer {lease_invite['token']}"}

    # Tenant signs lease -> contract is now LOCKED
    assert client.post(
        f"/api/v1/contracts/{lease_id}/sign",
        headers=lease_guest_headers,
        json={"signature_image_base64": sig_b64, "accepted_terms": True},
    ).status_code == 200

    # Cannot purge while contract is still PENDING_SIGNATURE
    early_purge = client.post(
        f"/api/v1/contracts/{lease_id}/purge-identity",
        headers=landlord_headers,
    )
    assert early_purge.status_code == 409

    # Void the locked lease -> terminal status VOID
    void_res = client.post(
        f"/api/v1/contracts/{lease_id}/void",
        headers=landlord_headers,
        json={"reason": "ยกเลิกสัญญาเพื่อทดสอบ PDPA purge"},
    )
    assert void_res.status_code == 200, void_res.text

    # Guest token cannot purge identity documents
    assert client.post(
        f"/api/v1/contracts/{lease_id}/purge-identity",
        headers=lease_guest_headers,
    ).status_code == 403

    # Owner triggers Manual PDPA Identity Purge on LOCKED VOID contract -> succeeds!
    purge_res = client.post(
        f"/api/v1/contracts/{lease_id}/purge-identity",
        headers=landlord_headers,
    )
    assert purge_res.status_code == 200, purge_res.text
    purge_data = purge_res.json()
    assert purge_data["purged_count"] == 1
    assert purge_data["storage_objects_deleted"] == 1
    assert purge_data["purged_attachment_ids"] == [att_id]
    assert "no-store" in purge_res.headers.get("cache-control", "")

    # Signed URL batch must now return url: None & is_purged: True
    urls_res = client.post(
        f"/api/v1/contracts/{lease_id}/attachments/signed-urls",
        headers=landlord_headers,
        json={"attachment_ids": [att_id]},
    )
    assert urls_res.status_code == 200
    assert urls_res.json()["items"][0]["is_purged"] is True
    assert urls_res.json()["items"][0]["url"] is None

    # Audit log must contain PDPA_IDENTITY_PURGED
    logs_res = client.get(f"/api/v1/contracts/{lease_id}/audit-logs", headers=landlord_headers)
    assert logs_res.status_code == 200
    event_types = [item["event_type"] for item in logs_res.json()["items"]]
    assert "PDPA_IDENTITY_PURGED" in event_types
