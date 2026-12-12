"""Comprehensive Phase 4 End-to-End Integration Test Suite (All 6 Feature Groups).

Covers:
- Safety Guard for destructive TRUNCATE (test DB keyword / Neon Test Branch + ALLOW_TEST_DB_TRUNCATE=true)
- Group 1: PromptPay EMVCo & Double-Booking (CRC16 locked amount + 409 PROPERTY_ALREADY_BOOKED)
- Group 2: Booking Payment Slip & Verify (422 INVALID_FILE_SIGNATURE on fake slip, watermarked
           SLIP_UPLOADED on real slip, VERIFIED allowed on locked booking while Trigger
           trg_guard_locked_contract_payments blocks editing amount [P0001] & VERIFIED immutability [P0004])
- Group 3: Convert Booking to Lease & OCPB (ACTIVE booking -> TH_EN LEASE with booking deduction
           in terms_snapshot, source booking -> ENDED, OCPB 3x rule at API 422 & DB chk_ocpb_deposit_limit)
- Group 4: Attachments & 50-Photo Quota (spoofed magic bytes 422, mandatory PDPA consent before
           IDENTITY_OWNERSHIP, 51st photo hits Trigger P0002 & API 422 ATTACHMENT_LIMIT_REACHED)
- Group 5: Atomic Signing, Auto-Lock & Bilingual PDF (signing_order 409, OTP 5x lockout 429 OTP_LOCKED,
           first signature auto-locks via P0001/403, full completion builds Bilingual TH_EN PDF for
           BOTH BOOKING and LEASE with pdf_status=COMPLETED & verified final_pdf_sha256)
- Group 6: PDPA Purge (401 on wrong X-Cron-Secret, --dry-run / dry_run=true non-destructive,
           Advisory Lock deduplication, real purge removes ONLY IDENTITY_OWNERSHIP through locked trigger
           with 404/NoSuchKey idempotency, PII-free PDPA_IDENTITY_PURGED audit log, and Batch Signed URLs
           returning is_purged=true, url=null)
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from PIL import Image
from psycopg.types.json import Jsonb

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

from app import pdpa_purge_job
from app.auth import create_guest_signer_token, create_user_access_token
from app.promptpay import crc16_ccitt_false
from tests.conftest import (
    TEST_CRON_SECRET,
    assert_safe_test_database_url,
    make_jpeg_bytes,
    make_png_bytes,
    truncate_all_tables,
)


# ---------------------------------------------------------------------------
# Shared Helpers (compatible with both real Neon PostgreSQL & InMemoryPostgresDB)
# ---------------------------------------------------------------------------


def _seed_user(db: Any, *, email: str, full_name: str) -> UUID:
    row = db.execute(
        """
        INSERT INTO users (email, full_name)
        VALUES (%s, %s)
        RETURNING id
        """,
        (email, full_name),
    ).fetchone()
    db.commit()
    return row["id"]


def _auth_headers_for_user(user_id: UUID, email: str) -> dict[str, str]:
    token = create_user_access_token(user_id=user_id, email=email)
    return {"Authorization": f"Bearer {token}"}


def _create_condo_property(client: Any, headers: dict[str, str], *, unit_number: str = "1809") -> UUID:
    res = client.post(
        "/api/v1/properties",
        headers=headers,
        json={
            "property_type": "CONDO",
            "project_name": "เดอะ ไลน์ อโศก-รัชดา",
            "address_line": "123/45 ถนนอโศก-ดินแดง",
            "subdistrict": "ดินแดง",
            "district": "ดินแดง",
            "province": "กรุงเทพมหานคร",
            "postal_code": "10400",
            "property_specs": {
                "project_name_en": "The Line Asoke-Ratchada",
                "address_en": "123/45 Asoke-Dindaeng Rd, Din Daeng, Bangkok 10400",
                "building": "อาคาร A",
                "building_en": "Tower A",
                "floor": 18,
                "unit_number": unit_number,
                "area_sqm": 35.5,
                "parking_slot": "B2-18",
            },
        },
    )
    assert res.status_code == 201, res.text
    return UUID(res.json()["id"])


def _create_draft_lease(
    client: Any,
    headers: dict[str, str],
    property_id: UUID,
    *,
    language_mode: str = "TH_EN",
    is_business_operator: bool = True,
    monthly_rent: str = "15000.00",
    security_deposit: str = "30000.00",
    advance_rent: str = "15000.00",
    start_date: str = "2027-01-01",
    end_date: str = "2027-12-31",
    terms_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    res = client.post(
        "/api/v1/contracts",
        headers=headers,
        json={
            "property_id": str(property_id),
            "document_type": "LEASE",
            "language_mode": language_mode,
            "is_business_operator": is_business_operator,
            "start_date": start_date,
            "end_date": end_date,
            "monthly_rent": monthly_rent,
            "security_deposit": security_deposit,
            "advance_rent": advance_rent,
            "payment_due_day": 5,
            "utility_rates": {
                "water_rate": "18 บาท/หน่วย",
                "electric_rate": "ตามบิลการไฟฟ้า",
                "initial_water_meter": "102.5",
                "initial_electric_meter": "3400.0",
            },
            "terms_snapshot": terms_snapshot
            if terms_snapshot is not None
            else {"notes": "สัญญาเช่าคอนโดมิเนียมทดสอบครบวงจร"},
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _create_draft_booking(
    client: Any,
    headers: dict[str, str],
    property_id: UUID,
    *,
    language_mode: str = "TH_EN",
    booking_amount: str = "5000.00",
    monthly_rent: str = "15000.00",
    security_deposit: str = "30000.00",
    advance_rent: str = "15000.00",
    is_business_operator: bool = True,
) -> dict[str, Any]:
    expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    res = client.post(
        "/api/v1/contracts",
        headers=headers,
        json={
            "property_id": str(property_id),
            "document_type": "BOOKING",
            "language_mode": language_mode,
            "booking_amount": booking_amount,
            "booking_expires_at": expires_at,
            "booking_terms": {
                "expected_lease_sign_date": "2027-01-15",
                "refund_policy": "คืนเงินจองเต็มจำนวนหากห้องไม่พร้อมส่งมอบ",
                "refund_policy_en": "Full refund if unit is not ready for handover.",
            },
            "is_business_operator": is_business_operator,
            "start_date": "2027-02-01",
            "end_date": None,
            "monthly_rent": monthly_rent,
            "security_deposit": security_deposit,
            "advance_rent": advance_rent,
            "payment_due_day": 5,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _setup_booking_parties_and_payment(
    client: Any,
    owner_headers: dict[str, str],
    *,
    booking_id: UUID,
    owner_id: UUID,
    owner_email: str,
    tenant_email: str = "tenant_booking@example.com",
    amount: str = "5000.00",
    promptpay_target: str = "081-234-5678",
) -> tuple[UUID, UUID, UUID]:
    t_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=owner_headers,
        json={
            "role": "TENANT",
            "signing_order": 1,
            "signer_name": "นางสาวพิมพ์ใจ ผู้จอง",
            "signer_name_en": "Ms. Pimjai Booker",
            "signer_email": tenant_email,
            "signer_phone": "089-123-4567",
        },
    )
    assert t_res.status_code == 201, t_res.text

    l_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=owner_headers,
        json={
            "user_id": str(owner_id),
            "role": "LANDLORD",
            "signing_order": 2,
            "signer_name": "นายสมชาย เจ้าของห้อง",
            "signer_name_en": "Mr. Somchai Landlord",
            "signer_email": owner_email,
            "signer_phone": "081-234-5678",
        },
    )
    assert l_res.status_code == 201, l_res.text

    pay_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments",
        headers=owner_headers,
        json={
            "purpose": "BOOKING_FEE",
            "amount": amount,
            "promptpay_target": promptpay_target,
            "bank_account_info": {"bank_name": "KBANK", "account_name": "Somchai"},
        },
    )
    assert pay_res.status_code == 201, pay_res.text

    return UUID(t_res.json()["id"]), UUID(l_res.json()["id"]), UUID(pay_res.json()["id"])


# ---------------------------------------------------------------------------
# Safety Guard Verification
# ---------------------------------------------------------------------------


def test_safety_guard_blocks_non_test_db_and_missing_env_flag(integration_ctx) -> None:
    prod_url = "postgresql://u:p@ep-cool-prod-12345.ap-southeast-1.aws.neon.tech/neondb?sslmode=require"
    test_url = "postgresql://u:p@ep-test-branch-123.ap-southeast-1.aws.neon.tech/neondb_test?sslmode=require"
    neon_branch_url = "postgresql://u:p@ep-wild-forest-999.ap-southeast-1.aws.neon.tech/neondb?sslmode=require"

    # 1. Missing ALLOW_TEST_DB_TRUNCATE=true must ALWAYS fail
    with pytest.raises(RuntimeError, match="ALLOW_TEST_DB_TRUNCATE=true"):
        assert_safe_test_database_url(test_url, allow_truncate_env="false")

    with pytest.raises(RuntimeError, match="ALLOW_TEST_DB_TRUNCATE=true"):
        assert_safe_test_database_url(test_url, allow_truncate_env="")

    # 2. Non-test DATABASE_URL must fail even when ALLOW_TEST_DB_TRUNCATE=true
    with pytest.raises(RuntimeError, match="must contain 'test'"):
        assert_safe_test_database_url(prod_url, allow_truncate_env="true", neon_test_branch_env="")

    # 3. Insecure sslmode=disable must fail
    with pytest.raises(ValueError, match="sslmode"):
        assert_safe_test_database_url(
            "postgresql://u:p@localhost/lease_test?sslmode=disable",
            allow_truncate_env="true",
        )

    # 4. Valid test URL + ALLOW_TEST_DB_TRUNCATE=true passes
    assert_safe_test_database_url(test_url, allow_truncate_env="true")

    # 5. Valid Neon Test Branch + NEON_TEST_BRANCH + ALLOW_TEST_DB_TRUNCATE=true passes
    assert_safe_test_database_url(
        neon_branch_url,
        allow_truncate_env="true",
        neon_test_branch_env="br-test-ci-01",
    )

    # 6. Verify truncate_all_tables executes cleanly when Safety Guard passes
    db = integration_ctx["db"]
    _seed_user(db, email="truncate_check@example.com", full_name="Truncate User")
    truncate_all_tables(
        db,
        database_url=integration_ctx["database_url"] or test_url,
        allow_truncate_env="true",
    )


# ---------------------------------------------------------------------------
# Group 1: PromptPay EMVCo QR (Server-Locked Amount + CRC16) & Double-Booking Guard
# ---------------------------------------------------------------------------


def test_group1_promptpay_emvco_and_double_booking(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]

    owner_id = _seed_user(db, email="g1_owner@example.com", full_name="นายผู้ให้เช่า กลุ่ม 1")
    owner_headers = _auth_headers_for_user(owner_id, "g1_owner@example.com")
    property_id = _create_condo_property(client, owner_headers, unit_number="1001")

    # Create Booking #1 with 5,000.00 THB booking fee
    booking1 = _create_draft_booking(client, owner_headers, property_id, booking_amount="5000.00")
    booking1_id = UUID(booking1["id"])
    assert booking1["contract_code"].startswith("BK-")
    assert booking1["document_type"] == "BOOKING"
    assert booking1["language_mode"] == "TH_EN"

    tenant_pid, _landlord_pid, payment_id = _setup_booking_parties_and_payment(
        client,
        owner_headers,
        booking_id=booking1_id,
        owner_id=owner_id,
        owner_email="g1_owner@example.com",
        amount="5000.00",
        promptpay_target="081-234-5678",
    )

    # Verify PromptPay EMVCo QR locks amount = 5000.00 & valid CRC16-CCITT
    qr_res = client.get(
        f"/api/v1/contracts/{booking1_id}/payments/{payment_id}/qr",
        headers=owner_headers,
    )
    assert qr_res.status_code == 200, qr_res.text
    assert qr_res.headers["cache-control"] == "no-store, private"
    qr_body = qr_res.json()
    payload = qr_body["payload"]
    assert payload == qr_body["emvco_payload"]
    assert payload.startswith("000201010212")  # Dynamic / server-locked amount (Tag 01 = 12)
    assert "A00000067701011101130066812345678" in payload
    assert "5303764" in payload  # THB
    assert "54075000.00" in payload  # Locked 5000.00 THB
    assert "5802TH" in payload
    assert payload[-4:] == crc16_ccitt_false(payload[:-4])

    raw_qr_png = base64.b64decode(qr_body["qr_image_base64"].split(",", 1)[1])
    assert raw_qr_png.startswith(b"\x89PNG\r\n\x1a\n")

    # Submit Booking #1 -> PENDING_SIGNATURE (locks room from double booking)
    sub1 = client.post(f"/api/v1/contracts/{booking1_id}/submit", headers=owner_headers)
    assert sub1.status_code == 200, sub1.text
    assert sub1.json()["status"] == "PENDING_SIGNATURE"

    # Create Booking #2 on the SAME property & attempt to submit -> MUST return 409 PROPERTY_ALREADY_BOOKED
    booking2 = _create_draft_booking(client, owner_headers, property_id, booking_amount="5000.00")
    booking2_id = UUID(booking2["id"])
    _setup_booking_parties_and_payment(
        client,
        owner_headers,
        booking_id=booking2_id,
        owner_id=owner_id,
        owner_email="g1_owner@example.com",
        tenant_email="second_customer@example.com",
    )
    sub2 = client.post(f"/api/v1/contracts/{booking2_id}/submit", headers=owner_headers)
    assert sub2.status_code == 409
    assert sub2.json()["error_code"] == "PROPERTY_ALREADY_BOOKED"

    # Also verify guest link works for tenant_pid
    guest_link = client.post(
        f"/api/v1/contracts/{booking1_id}/parties/{tenant_pid}/guest-link",
        headers=owner_headers,
        json={"expires_minutes": 60},
    )
    assert guest_link.status_code == 200
    assert "signer_token=" in guest_link.json()["guest_url"]


# ---------------------------------------------------------------------------
# Group 2: Booking Payment Slip & Verify (Fake Slip 422, Watermark, Locked Trigger)
# ---------------------------------------------------------------------------


def test_group2_booking_payment_slip_verify_and_locked_payment_trigger(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]
    storage = integration_ctx["storage"]

    owner_id = _seed_user(db, email="g2_owner@example.com", full_name="นายผู้ให้เช่า กลุ่ม 2")
    owner_headers = _auth_headers_for_user(owner_id, "g2_owner@example.com")
    property_id = _create_condo_property(client, owner_headers, unit_number="1002")

    booking = _create_draft_booking(client, owner_headers, property_id, booking_amount="5000.00")
    booking_id = UUID(booking["id"])
    tenant_pid, _landlord_pid, payment_id = _setup_booking_parties_and_payment(
        client,
        owner_headers,
        booking_id=booking_id,
        owner_id=owner_id,
        owner_email="g2_owner@example.com",
        tenant_email="g2_tenant@example.com",
    )
    assert client.post(f"/api/v1/contracts/{booking_id}/submit", headers=owner_headers).status_code == 200

    guest_token = create_guest_signer_token(
        contract_id=booking_id,
        party_id=tenant_pid,
        signer_email="g2_tenant@example.com",
    )
    guest_headers = {"Authorization": f"Bearer {guest_token}"}

    # 2a. Spoofed fake slip (HTML payload disguised as .jpg) -> 422 INVALID_FILE_SIGNATURE & no storage object
    fake_slip = b"<html><body><script>alert('fake-slip')</script></body></html>"
    r_fake = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        data={"transfer_ref_no": "FAKE-001"},
        files={"file": ("slip.jpg", fake_slip, "image/jpeg")},
    )
    assert r_fake.status_code == 422
    assert r_fake.json()["error_code"] == "INVALID_FILE_SIGNATURE"
    assert len(storage.objects) == 0

    # 2b. Real JPEG slip -> watermarked, EXIF stripped, stored in Private Storage, status = SLIP_UPLOADED
    plain_slip = make_jpeg_bytes((720, 960), color=(245, 245, 245))
    r_slip = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        data={"transfer_ref_no": "KBNK-REAL-001"},
        files={"file": ("real_slip.jpg", plain_slip, "image/jpeg")},
    )
    assert r_slip.status_code == 200, r_slip.text
    slip_body = r_slip.json()
    assert slip_body["payment_status"] == "SLIP_UPLOADED"
    assert slip_body["has_slip"] is True
    assert slip_body["transfer_ref_no"] == "KBNK-REAL-001"

    pay_row = db.execute(
        "SELECT * FROM contract_payments WHERE id = %s AND contract_id = %s",
        (payment_id, booking_id),
    ).fetchone()
    slip_key = pay_row["slip_storage_key"]
    assert slip_key in storage.objects
    stored_slip_bytes = storage.download_bytes(slip_key)
    with Image.open(io.BytesIO(stored_slip_bytes)) as img:
        assert img.format == "JPEG"
        # EXIF stripped & dark blue watermark bar applied along bottom-right
        assert len(img.getexif()) == 0
        bottom_right_pixel = img.getpixel((img.width - 25, img.height - 15))
        assert bottom_right_pixel != (245, 245, 245), "Expected PAYMENT_SLIP watermark bar on bottom-right"

    # Slip signed URL must be private & no-store
    r_slip_url = client.get(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip/signed-url",
        headers=owner_headers,
    )
    assert r_slip_url.status_code == 200
    assert r_slip_url.headers["cache-control"] == "no-store, private"
    assert "/object/public/" not in r_slip_url.json()["url"]

    # 2c. Tenant signs booking -> auto-locks booking (is_locked = TRUE)
    sig_b64 = base64.b64encode(make_png_bytes()).decode("ascii")
    t_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=guest_headers,
        json={},
    ).json()["debug_otp"]
    r_tsign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={"otp_code": t_otp, "signature_png_base64": sig_b64, "accepted_terms": True},
    )
    assert r_tsign.status_code == 200, r_tsign.text
    assert r_tsign.json()["is_locked"] is True

    # 2d. Trigger trg_guard_locked_contract_payments MUST block altering payment `amount` after lock (P0001)
    with pytest.raises(psycopg.errors.RaiseException) as exc_amt:
        db.execute(
            "UPDATE contract_payments SET amount = %s WHERE id = %s",
            (Decimal("9999.00"), payment_id),
        )
    assert exc_amt.value.sqlstate == "P0001"
    db.rollback()

    # 2e. Landlord STILL CAN mark slip VERIFIED even after booking is locked!
    r_verify = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/verify",
        headers=owner_headers,
        json={"status": "VERIFIED"},
    )
    assert r_verify.status_code == 200, r_verify.text
    assert r_verify.json()["payment_status"] == "VERIFIED"
    assert r_verify.json()["verified_by"] == str(owner_id)

    # 2f. Once VERIFIED, payment is strictly immutable (API 409 + DB Trigger P0004)
    r_tamper = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        files={"file": ("tamper.jpg", plain_slip, "image/jpeg")},
    )
    assert r_tamper.status_code == 409
    assert r_tamper.json()["error_code"] == "PAYMENT_VERIFIED_IMMUTABLE"

    with pytest.raises(psycopg.errors.RaiseException) as exc_del_verified:
        db.execute("DELETE FROM contract_payments WHERE id = %s", (payment_id,))
    assert exc_del_verified.value.sqlstate == "P0004"
    db.rollback()


# ---------------------------------------------------------------------------
# Group 3: Convert Booking to Lease & OCPB 3x Limit (API 422 & DB Check Constraints)
# ---------------------------------------------------------------------------


def test_group3_convert_booking_to_lease_and_ocpb(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]

    owner_id = _seed_user(db, email="g3_owner@example.com", full_name="นายผู้ให้เช่า สคบ.")
    owner_headers = _auth_headers_for_user(owner_id, "g3_owner@example.com")
    property_id = _create_condo_property(client, owner_headers, unit_number="1003")

    # Complete a BOOKING (TH_EN, 5,000 THB) so it reaches ACTIVE
    booking = _create_draft_booking(client, owner_headers, property_id, booking_amount="5000.00")
    booking_id = UUID(booking["id"])
    t_pid, l_pid, pay_id = _setup_booking_parties_and_payment(
        client,
        owner_headers,
        booking_id=booking_id,
        owner_id=owner_id,
        owner_email="g3_owner@example.com",
        tenant_email="g3_tenant@example.com",
    )
    assert client.post(f"/api/v1/contracts/{booking_id}/submit", headers=owner_headers).status_code == 200

    guest_token = create_guest_signer_token(
        contract_id=booking_id, party_id=t_pid, signer_email="g3_tenant@example.com"
    )
    guest_headers = {"Authorization": f"Bearer {guest_token}"}
    sig_b64 = base64.b64encode(make_png_bytes()).decode("ascii")

    assert (
        client.post(
            f"/api/v1/contracts/{booking_id}/payments/{pay_id}/slip",
            headers=guest_headers,
            data={"transfer_ref_no": "CONV-SLIP-01"},
            files={"file": ("slip.jpg", make_jpeg_bytes((600, 800)), "image/jpeg")},
        ).status_code
        == 200
    )
    t_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp", headers=guest_headers, json={}
    ).json()["debug_otp"]
    assert (
        client.post(
            f"/api/v1/contracts/{booking_id}/sign",
            headers=guest_headers,
            json={"otp_code": t_otp, "signature_png_base64": sig_b64, "accepted_terms": True},
        ).status_code
        == 200
    )
    l_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=owner_headers,
        json={"party_id": str(l_pid)},
    ).json()["debug_otp"]
    assert (
        client.post(
            f"/api/v1/contracts/{booking_id}/sign",
            headers=owner_headers,
            json={
                "otp_code": l_otp,
                "signature_png_base64": sig_b64,
                "accepted_terms": True,
                "party_id": str(l_pid),
                "verify_payment_now": True,
            },
        ).status_code
        == 200
    )

    # Confirm Booking is now ACTIVE
    b_status = client.get(f"/api/v1/contracts/{booking_id}", headers=owner_headers).json()
    assert b_status["status"] == "ACTIVE"

    # 3a. Convert-to-lease exceeding OCPB 3x limit -> 422 OCPB_DEPOSIT_EXCEEDED
    bad_conv = client.post(
        f"/api/v1/contracts/{booking_id}/convert-to-lease",
        headers=owner_headers,
        json={
            "start_date": "2027-02-01",
            "end_date": "2028-01-31",
            "is_business_operator": True,
            "monthly_rent": "15000.00",
            "security_deposit": "40000.00",
            "advance_rent": "15000.00",  # 55,000 > 45,000 (3x)
        },
    )
    assert bad_conv.status_code == 422
    assert bad_conv.json()["error_code"] == "OCPB_DEPOSIT_EXCEEDED"

    # 3b. Valid convert-to-lease -> creates TH_EN LEASE with booking deduction & marks booking ENDED
    ok_conv = client.post(
        f"/api/v1/contracts/{booking_id}/convert-to-lease",
        headers=owner_headers,
        json={
            "start_date": "2027-02-01",
            "end_date": "2028-01-31",
            "is_business_operator": True,
            "monthly_rent": "15000.00",
            "security_deposit": "30000.00",
            "advance_rent": "15000.00",
        },
    )
    assert ok_conv.status_code == 201, ok_conv.text
    conv_body = ok_conv.json()
    assert conv_body["source_booking_id"] == str(booking_id)
    assert conv_body["source_booking_status"] == "ENDED"
    assert Decimal(str(conv_body["verified_booking_amount"])) == Decimal("5000.00")
    assert Decimal(str(conv_body["gross_movein_amount"])) == Decimal("45000.00")
    assert Decimal(str(conv_body["net_movein_payable"])) == Decimal("40000.00")

    lease = conv_body["lease"]
    assert lease["document_type"] == "LEASE"
    assert lease["language_mode"] == "TH_EN"
    assert lease["contract_code"].startswith("RC-")
    assert lease["source_booking_id"] == str(booking_id)
    assert lease["terms_snapshot"]["booking_deduction"]["verified_booking_amount"] == "5000.00"
    assert lease["terms_snapshot"]["booking_deduction"]["net_movein_payable"] == "40000.00"
    assert lease["terms_snapshot"]["booking_deduction"]["source_booking_code"] == booking["contract_code"]
    assert len(lease["parties"]) == 2
    assert all(p["sign_status"] == "PENDING" for p in lease["parties"])

    # Source booking is now ENDED
    b_after = client.get(f"/api/v1/contracts/{booking_id}", headers=owner_headers).json()
    assert b_after["status"] == "ENDED"

    # 3c. API PATCH exceeding OCPB 3x on the converted lease -> 422 OCPB_DEPOSIT_EXCEEDED
    patch_bad = client.patch(
        f"/api/v1/contracts/{lease['id']}",
        headers=owner_headers,
        json={"security_deposit": "35000.00"},  # 35k + 15k = 50k > 45k
    )
    assert patch_bad.status_code == 422
    assert patch_bad.json()["error_code"] == "OCPB_DEPOSIT_EXCEEDED"

    # 3d. API rejects invalid lease dates (end_date <= start_date)
    for bad_start, bad_end in [("2027-06-01", "2027-06-01"), ("2027-12-31", "2027-01-01")]:
        r_date = client.post(
            "/api/v1/contracts",
            headers=owner_headers,
            json={
                "property_id": str(property_id),
                "document_type": "LEASE",
                "is_business_operator": False,
                "start_date": bad_start,
                "end_date": bad_end,
                "monthly_rent": "10000.00",
            },
        )
        assert r_date.status_code == 422
        assert r_date.json()["error_code"] == "INVALID_LEASE_DATES"

    # 3e. Direct DB CheckViolation `chk_ocpb_deposit_limit` blocks bypassing API
    with pytest.raises(psycopg.errors.CheckViolation) as exc_ocpb:
        db.execute(
            """
            INSERT INTO contracts (
                contract_code, property_id, created_by, parent_contract_id,
                is_business_operator, start_date, end_date,
                monthly_rent, security_deposit, advance_rent, payment_due_day,
                utility_rates, terms_snapshot
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                "RC-2027-OCPB01",
                property_id,
                owner_id,
                None,
                True,
                date(2027, 1, 1),
                date(2027, 12, 31),
                Decimal("10000.00"),
                Decimal("25000.00"),
                Decimal("10000.00"),
                5,
                Jsonb({}),
                Jsonb({}),
            ),
        )
    assert exc_ocpb.value.diag.constraint_name == "chk_ocpb_deposit_limit"
    db.rollback()

    # 3f. Direct DB CheckViolation `chk_valid_lease_dates` blocks inverted dates
    with pytest.raises(psycopg.errors.CheckViolation) as exc_dates:
        db.execute(
            """
            INSERT INTO contracts (
                contract_code, property_id, created_by, parent_contract_id,
                is_business_operator, start_date, end_date,
                monthly_rent, security_deposit, advance_rent, payment_due_day,
                utility_rates, terms_snapshot
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                "RC-2027-DATE01",
                property_id,
                owner_id,
                None,
                False,
                date(2027, 12, 31),
                date(2027, 1, 1),
                Decimal("10000.00"),
                Decimal("10000.00"),
                Decimal("0.00"),
                5,
                Jsonb({}),
                Jsonb({}),
            ),
        )
    assert exc_dates.value.diag.constraint_name == "chk_valid_lease_dates"
    db.rollback()


# ---------------------------------------------------------------------------
# Group 4: Attachments, Spoofed Magic Bytes, PDPA Consent & 50-Photo Quota
# ---------------------------------------------------------------------------


def test_group4_attachments_pdpa_consent_and_50_photo_quota(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]
    storage = integration_ctx["storage"]

    owner_id = _seed_user(db, email="g4_owner@example.com", full_name="ผู้ให้เช่าทดสอบรูป")
    headers = _auth_headers_for_user(owner_id, "g4_owner@example.com")
    property_id = _create_condo_property(client, headers, unit_number="1004")
    contract = _create_draft_lease(client, headers, property_id)
    contract_id = UUID(contract["id"])

    sample_jpg = make_jpeg_bytes((480, 360))

    # 4a. Spoofed Magic Bytes (.jpg extension & image/jpeg Content-Type, but HTML/script payload)
    spoofed_bytes = b"<html><script>alert('xss')</script></html>"
    res_spoof = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=headers,
        data={"category": "CHECKIN_CONDITION", "caption": "Fake JPG"},
        files={"file": ("fake_meter.jpg", spoofed_bytes, "image/jpeg")},
    )
    assert res_spoof.status_code == 422
    assert res_spoof.json()["error_code"] == "INVALID_FILE_SIGNATURE"
    assert len(storage.objects) == 0

    # 4b. Mandatory PDPA Consent before uploading IDENTITY_OWNERSHIP
    res_no_pdpa = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=headers,
        data={"category": "IDENTITY_OWNERSHIP", "caption": "บัตรประชาชนผู้ให้เช่า"},
        files={"file": ("id_card.jpg", sample_jpg, "image/jpeg")},
    )
    assert res_no_pdpa.status_code == 422
    assert res_no_pdpa.json()["error_code"] == "PDPA_CONSENT_REQUIRED"
    assert len(storage.objects) == 0

    # Record PDPA consent -> upload succeeds with watermark
    res_consent = client.post(
        f"/api/v1/contracts/{contract_id}/consents",
        headers=headers,
        json={
            "purpose": "IDENTITY_DOCUMENT_PROCESSING",
            "consent_version": "v1.0",
            "consented": True,
        },
    )
    assert res_consent.status_code == 201

    res_id_ok = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=headers,
        data={"category": "IDENTITY_OWNERSHIP", "room_tag": "ID_CARD", "caption": "บัตรประชาชน"},
        files={"file": ("id_card.jpg", sample_jpg, "image/jpeg")},
    )
    assert res_id_ok.status_code == 201
    assert res_id_ok.json()["has_watermark"] is True
    assert res_id_ok.json()["mime_type"] == "image/jpeg"
    storage_count_before_fill = len(storage.objects)

    # 4c. Fill up to 50 attachments total (1 via API + 49 directly in DB)
    for idx in range(2, 51):
        att_id = uuid4()
        db.execute(
            """
            INSERT INTO contract_attachments (
                id, contract_id, uploaded_by, category, room_tag, caption,
                sort_order, processed_storage_key, mime_type, file_size_bytes,
                has_watermark, captured_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                att_id,
                contract_id,
                owner_id,
                "INVENTORY",
                "LIVING_ROOM",
                f"Photo #{idx}",
                idx,
                f"contracts/{contract_id}/attachments/inventory/{att_id}.jpg",
                "image/jpeg",
                12345,
                True,
                datetime.now(timezone.utc),
            ),
        )
    db.commit()

    # 51st attachment via direct DB INSERT -> MUST trigger P0002 (ATTACHMENT_LIMIT_REACHED)
    with pytest.raises(psycopg.errors.RaiseException) as exc_p0002:
        att_51 = uuid4()
        db.execute(
            """
            INSERT INTO contract_attachments (
                id, contract_id, uploaded_by, category, room_tag, caption,
                sort_order, processed_storage_key, mime_type, file_size_bytes,
                has_watermark, captured_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                att_51,
                contract_id,
                owner_id,
                "INVENTORY",
                "LIVING_ROOM",
                "Photo #51",
                51,
                f"contracts/{contract_id}/attachments/inventory/{att_51}.jpg",
                "image/jpeg",
                12345,
                True,
                datetime.now(timezone.utc),
            ),
        )
    assert exc_p0002.value.sqlstate == "P0002"
    db.rollback()

    # 51st attachment via API -> MUST return HTTP 422 ATTACHMENT_LIMIT_REACHED & leave no orphan object
    res_51 = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=headers,
        data={"category": "INVENTORY", "caption": "Photo #51 via API"},
        files={"file": ("photo51.jpg", sample_jpg, "image/jpeg")},
    )
    assert res_51.status_code == 422
    assert res_51.json()["error_code"] == "ATTACHMENT_LIMIT_REACHED"
    assert len(storage.objects) == storage_count_before_fill


# ---------------------------------------------------------------------------
# Group 5: Atomic Signing, Auto-Lock (P0001/403) & Bilingual PDF (BOOKING + LEASE)
# ---------------------------------------------------------------------------


def test_group5_atomic_signing_autolock_and_bilingual_pdfs(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]
    storage = integration_ctx["storage"]

    owner_id = _seed_user(db, email="g5_landlord@example.com", full_name="นายสมชาย เจ้าของห้อง")
    landlord_headers = _auth_headers_for_user(owner_id, "g5_landlord@example.com")
    property_id = _create_condo_property(client, landlord_headers, unit_number="1005")
    valid_sig_b64 = "data:image/png;base64," + base64.b64encode(make_png_bytes()).decode("ascii")

    # ---- Part A: BOOKING (TH_EN) Signing & Compact 1-2 Page Bilingual PDF ----
    booking = _create_draft_booking(client, landlord_headers, property_id, booking_amount="5000.00")
    booking_id = UUID(booking["id"])
    bt_pid, bl_pid, b_pay_id = _setup_booking_parties_and_payment(
        client,
        landlord_headers,
        booking_id=booking_id,
        owner_id=owner_id,
        owner_email="g5_landlord@example.com",
        tenant_email="g5_tenant@example.com",
    )
    assert client.post(f"/api/v1/contracts/{booking_id}/submit", headers=landlord_headers).status_code == 200

    b_tenant_headers = {
        "Authorization": f"Bearer {create_guest_signer_token(contract_id=booking_id, party_id=bt_pid, signer_email='g5_tenant@example.com')}"
    }
    assert (
        client.post(
            f"/api/v1/contracts/{booking_id}/payments/{b_pay_id}/slip",
            headers=b_tenant_headers,
            data={"transfer_ref_no": "G5-BOOK-REF-001"},
            files={"file": ("slip.jpg", make_jpeg_bytes((650, 900)), "image/jpeg")},
        ).status_code
        == 200
    )

    # Tenant (order 1) signs booking
    bt_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp", headers=b_tenant_headers, json={}
    ).json()["debug_otp"]
    assert (
        client.post(
            f"/api/v1/contracts/{booking_id}/sign",
            headers=b_tenant_headers,
            json={"otp_code": bt_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
        ).status_code
        == 200
    )

    # Landlord (order 2) signs booking with verify_payment_now=True -> generates TH_EN BOOKING PDF
    bl_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=landlord_headers,
        json={"party_id": str(bl_pid)},
    ).json()["debug_otp"]
    r_bsign2 = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=landlord_headers,
        json={
            "otp_code": bl_otp,
            "signature_png_base64": valid_sig_b64,
            "accepted_terms": True,
            "party_id": str(bl_pid),
            "verify_payment_now": True,
        },
    )
    assert r_bsign2.status_code == 200, r_bsign2.text
    assert r_bsign2.json()["all_parties_signed"] is True

    r_bpdf = client.get(f"/api/v1/contracts/{booking_id}/pdf/status", headers=landlord_headers)
    assert r_bpdf.status_code == 200
    bpdf_st = r_bpdf.json()
    assert bpdf_st["contract_status"] == "ACTIVE"
    assert bpdf_st["pdf_status"] == "COMPLETED"
    assert len(bpdf_st["final_pdf_sha256"]) == 64
    assert 1 <= bpdf_st["total_pdf_pages"] <= 2

    b_row = db.execute("SELECT * FROM contracts WHERE id = %s", (booking_id,)).fetchone()
    b_pdf_bytes = storage.download_bytes(b_row["final_pdf_storage_key"])
    assert hashlib.sha256(b_pdf_bytes).hexdigest() == bpdf_st["final_pdf_sha256"]
    with fitz.open(stream=b_pdf_bytes, filetype="pdf") as bdoc:
        assert bdoc.page_count == bpdf_st["total_pdf_pages"]
        b_text = " ".join("\n".join(p.get_text("text") for p in bdoc).split())
        assert "G5-BOOK-REF-001" in b_text
        assert "Thai version shall prevail" in b_text

    # ---- Part B: LEASE (TH_EN, converted from Booking) Signing Order, OTP 5x Lockout, Auto-Lock & PDF ----
    conv = client.post(
        f"/api/v1/contracts/{booking_id}/convert-to-lease",
        headers=landlord_headers,
        json={
            "start_date": "2027-02-01",
            "end_date": "2028-01-31",
            "language_mode": "TH_EN",
            "terms_snapshot": {
                "tm30_required": True,
                "late_fee_per_day": 500,
                "no_short_term_sublease": True,
            },
        },
    )
    assert conv.status_code == 201, conv.text
    lease_data = conv.json()["lease"]
    contract_id = UUID(lease_data["id"])
    # Copied parties from booking: Tenant (order 1), Landlord (order 2)
    lease_parties = {p["role"]: UUID(p["id"]) for p in lease_data["parties"]}
    tenant_party_id = lease_parties["TENANT"]
    landlord_party_id = lease_parties["LANDLORD"]

    # Record PDPA consent & upload Annex A (ID_CARD) + Annex B (METER_WATER + INVENTORY)
    assert (
        client.post(
            f"/api/v1/contracts/{contract_id}/consents",
            headers=landlord_headers,
            json={"purpose": "IDENTITY_DOCUMENT_PROCESSING", "consent_version": "v1.0", "consented": True},
        ).status_code
        == 201
    )
    sample_jpg = make_jpeg_bytes((600, 420))
    assert (
        client.post(
            f"/api/v1/contracts/{contract_id}/attachments",
            headers=landlord_headers,
            data={"category": "IDENTITY_OWNERSHIP", "room_tag": "ID_CARD", "caption": "บัตรประชาชน"},
            files={"file": ("id.jpg", sample_jpg, "image/jpeg")},
        ).status_code
        == 201
    )
    att_water = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=landlord_headers,
        data={"category": "CHECKIN_CONDITION", "room_tag": "METER_WATER", "caption": "มิเตอร์น้ำ"},
        files={"file": ("water.jpg", sample_jpg, "image/jpeg")},
    )
    assert att_water.status_code == 201
    water_att_id = UUID(att_water.json()["id"])
    assert (
        client.post(
            f"/api/v1/contracts/{contract_id}/attachments",
            headers=landlord_headers,
            data={"category": "INVENTORY", "room_tag": "LIVING_ROOM", "caption": "โซฟาและทีวี"},
            files={"file": ("sofa.jpg", sample_jpg, "image/jpeg")},
        ).status_code
        == 201
    )

    tenant_headers = {
        "Authorization": f"Bearer {create_guest_signer_token(contract_id=contract_id, party_id=tenant_party_id, signer_email='g5_tenant@example.com')}"
    }

    # Submit Lease -> PENDING_SIGNATURE
    res_submit = client.post(f"/api/v1/contracts/{contract_id}/submit", headers=landlord_headers)
    assert res_submit.status_code == 200
    assert res_submit.json()["status"] == "PENDING_SIGNATURE"

    # 5a. Out-of-order signing: Landlord (order 2) before Tenant (order 1) -> 409 SIGNING_ORDER_NOT_READY
    r_early_otp = client.post(
        f"/api/v1/contracts/{contract_id}/sign/request-otp",
        headers=landlord_headers,
        json={"party_id": str(landlord_party_id)},
    )
    assert r_early_otp.status_code == 409
    assert r_early_otp.json()["error_code"] == "SIGNING_ORDER_NOT_READY"

    r_early_sign = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={
            "otp_code": "123456",
            "signature_png_base64": valid_sig_b64,
            "accepted_terms": True,
            "party_id": str(landlord_party_id),
        },
    )
    assert r_early_sign.status_code == 409
    assert r_early_sign.json()["error_code"] == "SIGNING_ORDER_NOT_READY"

    # 5b. Tenant (order 1) requests OTP and fails 5 times -> 429 OTP_LOCKED
    r_otp1 = client.post(f"/api/v1/contracts/{contract_id}/sign/request-otp", headers=tenant_headers)
    assert r_otp1.status_code == 200
    otp1 = r_otp1.json()["debug_otp"]
    wrong_otp = "000000" if otp1 != "000000" else "999999"

    for i in range(1, 5):
        r_bad = client.post(
            f"/api/v1/contracts/{contract_id}/sign",
            headers=tenant_headers,
            json={"otp_code": wrong_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
        )
        assert r_bad.status_code == 422
        assert r_bad.json()["error_code"] == "INVALID_OTP"
        assert r_bad.json()["extra"]["attempts_remaining"] == 5 - i

    r_lockout = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=tenant_headers,
        json={"otp_code": wrong_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_lockout.status_code == 429
    assert r_lockout.json()["error_code"] == "OTP_LOCKED"

    # Original valid OTP remains locked (429) until fresh OTP requested
    r_still_locked = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=tenant_headers,
        json={"otp_code": otp1, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_still_locked.status_code == 429
    assert r_still_locked.json()["error_code"] == "OTP_LOCKED"

    # 5c. Tenant requests fresh OTP & signs -> Auto-Lock triggered!
    otp1_fresh = client.post(
        f"/api/v1/contracts/{contract_id}/sign/request-otp", headers=tenant_headers
    ).json()["debug_otp"]
    r_sign1 = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=tenant_headers,
        json={"otp_code": otp1_fresh, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_sign1.status_code == 200
    assert r_sign1.json()["is_locked"] is True
    assert r_sign1.json()["all_parties_signed"] is False

    # 5d. Auto-Lock blocks rent edit, photo delete & upload via BOTH API (403) & DB Trigger (P0001)
    assert (
        client.patch(
            f"/api/v1/contracts/{contract_id}",
            headers=landlord_headers,
            json={"monthly_rent": "99999.00"},
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/v1/contracts/{contract_id}/attachments/{water_att_id}",
            headers=landlord_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/contracts/{contract_id}/attachments",
            headers=landlord_headers,
            data={"category": "INVENTORY", "caption": "Should fail"},
            files={"file": ("blocked.jpg", sample_jpg, "image/jpeg")},
        ).status_code
        == 403
    )

    with pytest.raises(psycopg.errors.RaiseException) as exc_rent:
        db.execute(
            "UPDATE contracts SET monthly_rent = %s WHERE id = %s",
            (Decimal("88888.00"), contract_id),
        )
    assert exc_rent.value.sqlstate == "P0001"
    db.rollback()

    with pytest.raises(psycopg.errors.RaiseException) as exc_del:
        db.execute("DELETE FROM contract_attachments WHERE id = %s", (water_att_id,))
    assert exc_del.value.sqlstate == "P0001"
    db.rollback()

    # 5e. Landlord (order 2) signs -> triggers Background Bilingual LEASE PDF!
    otp2 = client.post(
        f"/api/v1/contracts/{contract_id}/sign/request-otp",
        headers=landlord_headers,
        json={"party_id": str(landlord_party_id)},
    ).json()["debug_otp"]
    r_sign2 = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={
            "otp_code": otp2,
            "signature_png_base64": valid_sig_b64,
            "accepted_terms": True,
            "party_id": str(landlord_party_id),
        },
    )
    assert r_sign2.status_code == 200
    assert r_sign2.json()["all_parties_signed"] is True
    assert r_sign2.json()["pdf_status"] == "GENERATING"

    # TestClient completes BackgroundTasks -> Bilingual LEASE PDF is COMPLETED
    r_pdf_status = client.get(f"/api/v1/contracts/{contract_id}/pdf/status", headers=landlord_headers)
    assert r_pdf_status.status_code == 200
    pdf_st = r_pdf_status.json()
    assert pdf_st["contract_status"] == "ACTIVE"
    assert pdf_st["pdf_status"] == "COMPLETED"
    assert pdf_st["final_pdf_sha256"] and len(pdf_st["final_pdf_sha256"]) == 64
    assert pdf_st["total_pdf_pages"] and pdf_st["total_pdf_pages"] >= 4

    contract_row = db.execute("SELECT * FROM contracts WHERE id = %s", (contract_id,)).fetchone()
    pdf_bytes = storage.download_bytes(contract_row["final_pdf_storage_key"])
    assert hashlib.sha256(pdf_bytes).hexdigest() == pdf_st["final_pdf_sha256"]

    with fitz.open(stream=pdf_bytes, filetype="pdf") as ldoc:
        assert ldoc.page_count == pdf_st["total_pdf_pages"]
        l_text = " ".join("\n".join(p.get_text("text") for p in ldoc).split())
        assert booking["contract_code"] in l_text
        assert "40,000.00" in l_text
        assert "TM.30" in l_text
        assert "500.00" in l_text
        assert "Airbnb" in l_text
        assert "Thai version shall prevail" in l_text

    # Private Signed URL for final PDF
    r_pdf_url = client.get(f"/api/v1/contracts/{contract_id}/pdf/signed-url", headers=tenant_headers)
    assert r_pdf_url.status_code == 200
    assert r_pdf_url.headers["cache-control"] == "no-store, private"
    assert "/object/public/" not in r_pdf_url.json()["url"]


# ---------------------------------------------------------------------------
# Group 6: PDPA Purge Cron, --dry-run, Trigger Exception, Audit & Signed URLs
# ---------------------------------------------------------------------------


def test_group6_pdpa_purge_cron_dry_run_trigger_exception_and_signed_urls(
    integration_ctx,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]
    storage = integration_ctx["storage"]

    # 6a. Reject missing or wrong X-Cron-Secret with 401
    r_no_secret = client.post("/api/v1/internal/cron/pdpa-purge")
    assert r_no_secret.status_code == 401
    assert r_no_secret.json()["error_code"] == "INVALID_CRON_SECRET"

    r_bad_secret = client.post(
        "/api/v1/internal/cron/pdpa-purge",
        headers={"X-Cron-Secret": "wrong-secret-value"},
    )
    assert r_bad_secret.status_code == 401
    assert r_bad_secret.json()["error_code"] == "INVALID_CRON_SECRET"

    # Seed two locked contracts:
    # - Contract A (due): identity_purge_after <= NOW(), has 2 IDENTITY_OWNERSHIP + 1 CHECKIN + 1 INVENTORY
    # - Contract B (not due): identity_purge_after = NOW() + 30 days, has 1 IDENTITY_OWNERSHIP
    owner_id = _seed_user(db, email="pdpa_owner@example.com", full_name="ผู้ให้เช่า PDPA")
    headers = _auth_headers_for_user(owner_id, "pdpa_owner@example.com")
    property_id = _create_condo_property(client, headers, unit_number="1006")

    contract_due = _create_draft_lease(client, headers, property_id)
    due_id = UUID(contract_due["id"])
    contract_future = _create_draft_lease(client, headers, property_id)
    future_id = UUID(contract_future["id"])

    sample_jpg = make_jpeg_bytes((400, 300))

    for cid in (due_id, future_id):
        assert (
            client.post(
                f"/api/v1/contracts/{cid}/consents",
                headers=headers,
                json={"purpose": "IDENTITY_DOCUMENT_PROCESSING", "consent_version": "v1.0", "consented": True},
            ).status_code
            == 201
        )

    id1 = UUID(
        client.post(
            f"/api/v1/contracts/{due_id}/attachments",
            headers=headers,
            data={"category": "IDENTITY_OWNERSHIP", "room_tag": "ID_CARD", "caption": "บัตร ปชช. 1"},
            files={"file": ("id1.jpg", sample_jpg, "image/jpeg")},
        ).json()["id"]
    )
    id2 = UUID(
        client.post(
            f"/api/v1/contracts/{due_id}/attachments",
            headers=headers,
            data={"category": "IDENTITY_OWNERSHIP", "room_tag": "TITLE_DEED", "caption": "โฉนด 2"},
            files={"file": ("id2.jpg", sample_jpg, "image/jpeg")},
        ).json()["id"]
    )
    checkin_id = UUID(
        client.post(
            f"/api/v1/contracts/{due_id}/attachments",
            headers=headers,
            data={"category": "CHECKIN_CONDITION", "room_tag": "METER_WATER", "caption": "มิเตอร์น้ำ"},
            files={"file": ("water.jpg", sample_jpg, "image/jpeg")},
        ).json()["id"]
    )
    inv_id = UUID(
        client.post(
            f"/api/v1/contracts/{due_id}/attachments",
            headers=headers,
            data={"category": "INVENTORY", "room_tag": "LIVING_ROOM", "caption": "แอร์"},
            files={"file": ("ac.jpg", sample_jpg, "image/jpeg")},
        ).json()["id"]
    )
    future_id_att = UUID(
        client.post(
            f"/api/v1/contracts/{future_id}/attachments",
            headers=headers,
            data={"category": "IDENTITY_OWNERSHIP", "caption": "บัตร ปชช. สัญญาในอนาคต"},
            files={"file": ("future_id.jpg", sample_jpg, "image/jpeg")},
        ).json()["id"]
    )

    # Lock both contracts via signing & set identity_purge_after
    for cid, purge_dt in [
        (due_id, datetime.now(timezone.utc) - timedelta(days=1)),
        (future_id, datetime.now(timezone.utc) + timedelta(days=30)),
    ]:
        p_res = client.post(
            f"/api/v1/contracts/{cid}/parties",
            headers=headers,
            json={
                "user_id": str(owner_id),
                "role": "LANDLORD",
                "signing_order": 1,
                "signer_name": "ผู้ให้เช่า PDPA",
                "signer_email": "pdpa_owner@example.com",
            },
        )
        assert p_res.status_code == 201
        party_id = UUID(p_res.json()["id"])

        db.execute(
            """
            UPDATE contract_parties
            SET sign_status = 'SIGNED', signature_storage_key = %s, signed_at = NOW(),
                signed_ip = %s, signed_user_agent = %s, verification_method = 'OTP_EMAIL', updated_at = NOW()
            WHERE id = %s AND contract_id = %s
            """,
            (f"contracts/{cid}/signatures/{party_id}.png", "127.0.0.1", "pytest", party_id, cid),
        )
        db.execute(
            "UPDATE contracts SET identity_purge_after = %s, updated_at = NOW() WHERE id = %s",
            (purge_dt, cid),
        )
    db.commit()

    assert db.execute("SELECT is_locked FROM contracts WHERE id = %s", (due_id,)).fetchone()["is_locked"] is True

    id1_key = db.execute("SELECT processed_storage_key FROM contract_attachments WHERE id = %s", (id1,)).fetchone()["processed_storage_key"]
    id2_key = db.execute("SELECT processed_storage_key FROM contract_attachments WHERE id = %s", (id2,)).fetchone()["processed_storage_key"]
    checkin_key = db.execute("SELECT processed_storage_key FROM contract_attachments WHERE id = %s", (checkin_id,)).fetchone()["processed_storage_key"]
    inv_key = db.execute("SELECT processed_storage_key FROM contract_attachments WHERE id = %s", (inv_id,)).fetchone()["processed_storage_key"]
    future_key = db.execute("SELECT processed_storage_key FROM contract_attachments WHERE id = %s", (future_id_att,)).fetchone()["processed_storage_key"]

    cron_headers = {"X-Cron-Secret": TEST_CRON_SECRET}

    # 6b. Endpoint dry_run=true -> scans eligible contract without deleting or mutating DB
    r_dry = client.post("/api/v1/internal/cron/pdpa-purge?dry_run=true", headers=cron_headers)
    assert r_dry.status_code == 200
    assert r_dry.headers["cache-control"] == "no-store, private"
    dry_body = r_dry.json()
    assert dry_body["dry_run"] is True
    assert dry_body["lock_acquired"] is True
    assert dry_body["contracts_scanned"] == 1
    assert dry_body["attachments_scanned"] == 2
    assert dry_body["contracts_purged"] == 0
    assert dry_body["attachments_purged"] == 0
    assert dry_body["storage_objects_deleted"] == 0
    assert dry_body["purged_contract_ids"] == [str(due_id)]
    assert id1_key in storage.objects and id2_key in storage.objects

    # 6c. CLI `--dry-run` works cleanly and outputs PII-free JSON summary
    exit_code = pdpa_purge_job.main(["--dry-run"])
    assert exit_code == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["dry_run"] is True
    assert cli_out["contracts_scanned"] == 1
    assert cli_out["attachments_scanned"] == 2
    assert cli_out["storage_objects_deleted"] == 0

    # 6d. Advisory Lock deduplication
    assert (
        db.execute("SELECT pg_try_advisory_lock(hashtext('pdpa_identity_purge_job')) AS locked").fetchone()["locked"]
        is True
    )
    try:
        r_locked_job = client.post("/api/v1/internal/cron/pdpa-purge?dry_run=true", headers=cron_headers)
        assert r_locked_job.status_code == 200
        assert r_locked_job.json()["lock_acquired"] is False
        assert r_locked_job.json()["skipped_due_to_lock"] is True
    finally:
        db.execute("SELECT pg_advisory_unlock(hashtext('pdpa_identity_purge_job'))")
        db.commit()

    # 6e. Real Purge (`dry_run=false`) with idempotent 404/NoSuchKey simulation on id2_key
    if hasattr(storage, "simulate_not_found_keys"):
        storage.simulate_not_found_keys.add(id2_key)

    r_real = client.post("/api/v1/internal/cron/pdpa-purge?dry_run=false", headers=cron_headers)
    assert r_real.status_code == 200
    real_body = r_real.json()
    assert real_body["dry_run"] is False
    assert real_body["lock_acquired"] is True
    assert real_body["contracts_scanned"] == 1
    assert real_body["contracts_purged"] == 1
    assert real_body["attachments_scanned"] == 2
    assert real_body["attachments_purged"] == 2
    assert real_body["storage_objects_deleted"] == 2
    assert real_body["errors"] == []
    assert real_body["purged_contract_ids"] == [str(due_id)]

    # Verify Private Storage: ONLY due contract's IDENTITY_OWNERSHIP objects were deleted
    assert id1_key not in storage.objects
    assert id2_key not in storage.objects
    assert checkin_key in storage.objects
    assert inv_key in storage.objects
    assert future_key in storage.objects

    # Verify DB state: IDENTITY_OWNERSHIP marked is_purged=TRUE with purged_at, others untouched
    row_id1 = db.execute("SELECT * FROM contract_attachments WHERE id = %s", (id1,)).fetchone()
    row_id2 = db.execute("SELECT * FROM contract_attachments WHERE id = %s", (id2,)).fetchone()
    row_chk = db.execute("SELECT * FROM contract_attachments WHERE id = %s", (checkin_id,)).fetchone()
    row_inv = db.execute("SELECT * FROM contract_attachments WHERE id = %s", (inv_id,)).fetchone()
    row_fut = db.execute("SELECT * FROM contract_attachments WHERE id = %s", (future_id_att,)).fetchone()

    assert row_id1["is_purged"] is True and row_id1["purged_at"] is not None
    assert row_id2["is_purged"] is True and row_id2["purged_at"] is not None
    assert row_chk["is_purged"] is False and row_chk["purged_at"] is None
    assert row_inv["is_purged"] is False and row_inv["purged_at"] is None
    assert row_fut["is_purged"] is False and row_fut["purged_at"] is None

    # Verify Trigger still blocks purging non-IDENTITY_OWNERSHIP on a locked contract (P0001)
    with pytest.raises(psycopg.errors.RaiseException) as exc_non_id:
        db.execute(
            "UPDATE contract_attachments SET is_purged = TRUE, purged_at = NOW() WHERE id = %s",
            (checkin_id,),
        )
    assert exc_non_id.value.sqlstate == "P0001"
    db.rollback()

    # Verify PDPA_IDENTITY_PURGED Audit Log exists and contains ONLY UUIDs and count (no PII)
    audit_rows = db.execute(
        """
        SELECT event_type, metadata
        FROM contract_audit_logs
        WHERE contract_id = %s AND event_type = %s
        """,
        (due_id, "PDPA_IDENTITY_PURGED"),
    ).fetchall()
    assert len(audit_rows) == 1
    meta = audit_rows[0]["metadata"]
    assert set(meta.keys()) == {"contract_id", "purged_count", "purged_attachment_ids"}
    assert meta["contract_id"] == str(due_id)
    assert meta["purged_count"] == 2
    assert set(meta["purged_attachment_ids"]) == {str(id1), str(id2)}

    # 6f. Batch Signed URLs returns is_purged=True, url=None for purged identity photos,
    #     and active signed URLs for CHECKIN_CONDITION & INVENTORY photos
    r_signed = client.post(
        f"/api/v1/contracts/{due_id}/attachments/signed-urls",
        headers=headers,
        json={},
    )
    assert r_signed.status_code == 200
    assert r_signed.headers["cache-control"] == "no-store, private"
    by_id = {item["attachment_id"]: item for item in r_signed.json()["items"]}

    for purged_att_id in (str(id1), str(id2)):
        assert by_id[purged_att_id]["is_purged"] is True
        assert by_id[purged_att_id]["url"] is None
        assert by_id[purged_att_id]["expires_in"] == 0

    for kept_att_id in (str(checkin_id), str(inv_id)):
        assert by_id[kept_att_id]["is_purged"] is False
        assert by_id[kept_att_id]["url"].startswith("https://")
        assert "/object/public/" not in by_id[kept_att_id]["url"]
        assert by_id[kept_att_id]["expires_in"] == 600
