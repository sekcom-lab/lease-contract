"""Phase 6 tests: PromptPay EMVCo QR, Bilingual (TH/EN/TH_EN) & Booking PDF, and Full Booking-to-Lease API Flow."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

from app.auth import create_user_access_token
from app.errors import AppError
from app.pdf_builder import build_contract_pdf
from app.promptpay import (
    build_promptpay_emvco_payload,
    crc16_ccitt_false,
    generate_promptpay_qr_data_url,
    mask_promptpay_target,
)
from tests.conftest import make_jpeg_bytes, make_png_bytes


# ---------------------------------------------------------------------------
# 1. Server-Side PromptPay EMVCo QR Unit Tests
# ---------------------------------------------------------------------------


def test_promptpay_emvco_payload_mobile_national_id_ewallet_and_crc() -> None:
    # Mobile 10-digit with locked amount 5,000.00 THB
    mobile_payload = build_promptpay_emvco_payload("081-234-5678", amount=Decimal("5000"))
    assert mobile_payload.startswith("000201010212")  # Dynamic / locked amount (12)
    assert "A00000067701011101130066812345678" in mobile_payload
    assert "5303764" in mobile_payload  # THB
    assert "54075000.00" in mobile_payload  # Server-locked amount
    assert "5802TH" in mobile_payload
    assert mobile_payload[-4:] == crc16_ccitt_false(mobile_payload[:-4])
    assert mask_promptpay_target("0812345678") == "081-XXX-5678"

    # 13-digit National / Tax ID
    nid_payload = build_promptpay_emvco_payload("1-1014-00123-45-6", amount=Decimal("12500.50"))
    assert "A00000067701011102131101400123456" in nid_payload
    assert "540812500.50" in nid_payload
    assert nid_payload[-4:] == crc16_ccitt_false(nid_payload[:-4])

    # 15-digit e-Wallet ID
    wallet_payload = build_promptpay_emvco_payload("123456789012345", amount=Decimal("3000"))
    assert "A0000006770101110315123456789012345" in wallet_payload
    assert wallet_payload[-4:] == crc16_ccitt_false(wallet_payload[:-4])

    # PNG Data URL generation
    payload, data_url = generate_promptpay_qr_data_url("0812345678", amount=Decimal("5000"))
    assert payload == mobile_payload
    assert data_url.startswith("data:image/png;base64,")
    png_raw = base64.b64decode(data_url.split(",", 1)[1])
    assert png_raw.startswith(b"\x89PNG\r\n\x1a\n")

    # Invalid targets rejected
    with pytest.raises(AppError) as exc_info:
        build_promptpay_emvco_payload("12345", amount=Decimal("5000"))
    assert exc_info.value.error_code == "INVALID_PROMPTPAY_TARGET"


# ---------------------------------------------------------------------------
# 2. Bilingual (TH / EN / TH_EN) Lease & Compact Booking PDF Engine Tests
# ---------------------------------------------------------------------------


def test_bilingual_lease_pdf_modes_and_thai_prevailing_clause(tmp_path: Path) -> None:
    sig_path = tmp_path / "sig_landlord.png"
    sig_path.write_bytes(make_png_bytes())

    prop = {
        "property_type": "CONDO",
        "project_name": "The Line Asoke-Ratchada",
        "address_line": "99/128 Rama 9 Rd",
        "subdistrict": "Din Daeng",
        "district": "Din Daeng",
        "province": "Bangkok",
        "postal_code": "10400",
        "property_specs": {
            "building": "Tower A",
            "floor": "18",
            "unit_number": "1805",
            "area_sqm": 34.5,
            "parking_slot": "1 slot (B2-14)",
        },
    }
    parties = [
        {
            "role": "LANDLORD",
            "signing_order": 1,
            "signer_name": "Somchai Jaidee",
            "signer_email": "landlord@example.com",
            "signer_phone": "081-111-1111",
            "sign_status": "SIGNED",
            "signed_at": datetime.now(timezone.utc),
            "signed_ip": "127.0.0.1",
            "verification_method": "OTP_EMAIL",
            "local_signature_path": str(sig_path),
        },
        {
            "role": "TENANT",
            "signing_order": 2,
            "signer_name": "John Expat",
            "signer_email": "tenant@example.com",
            "signer_phone": "089-999-9999",
            "sign_status": "SIGNED",
            "signed_at": datetime.now(timezone.utc),
            "signed_ip": "127.0.0.1",
            "verification_method": "OTP_EMAIL",
            "local_signature_path": str(sig_path),
        },
    ]

    base_contract = {
        "contract_no": "LC-20261211-BI001",
        "document_type": "LEASE",
        "is_business_operator": True,
        "start_date": "2027-01-01",
        "end_date": "2027-12-31",
        "monthly_rent": Decimal("18000.00"),
        "security_deposit": Decimal("36000.00"),
        "advance_rent": Decimal("18000.00"),
        "payment_due_day": 5,
        "utility_rates": {
            "water_rate": "18 THB/unit",
            "electric_rate": "MEA official rate",
            "initial_water_meter": "00120",
            "initial_electric_meter": "04560",
        },
        "terms_snapshot": {
            "special_terms": "No pets and no smoking inside the unit.",
            "booking_credit": {
                "source_booking_no": "BK-20261211-AA001",
                "verified_booking_amount": "5000.00",
                "gross_movein_amount": "54000.00",
                "net_movein_payable": "49000.00",
            },
        },
    }

    # Test EN mode
    en_res = build_contract_pdf(
        work_dir=tmp_path,
        contract={**base_contract, "contract_no": "LC-EN-001", "language_mode": "EN"},
        prop=prop,
        parties=parties,
        attachments=[],
    )
    assert en_res.pdf_path.is_file()
    assert en_res.total_pages >= 1
    with fitz.open(str(en_res.pdf_path)) as doc:
        en_text = "\n".join(page.get_text("text") for page in doc)
    assert "RESIDENTIAL LEASE AGREEMENT" in en_text
    assert "Net Move-In Payable" in en_text
    assert "49,000.00 THB" in en_text

    # Test TH_EN parallel 2-column mode
    bi_res = build_contract_pdf(
        work_dir=tmp_path,
        contract={**base_contract, "contract_no": "LC-THEN-001", "language_mode": "TH_EN"},
        prop=prop,
        parties=parties,
        attachments=[],
    )
    assert bi_res.pdf_path.is_file()
    assert bi_res.total_pages >= 1
    with fitz.open(str(bi_res.pdf_path)) as doc:
        bi_text = "\n".join(page.get_text("text") for page in doc)
    # Contains both Thai & English sections, booking deduction, and mandatory Thai-prevailing clause
    assert "RESIDENTIAL LEASE AGREEMENT" in bi_text
    assert "Thai version shall prevail" in bi_text
    assert "49,000.00" in bi_text
    assert "BK-20261211-AA001" in bi_text


def test_booking_pdf_compact_1_to_2_pages_with_embedded_slip(tmp_path: Path) -> None:
    sig_path = tmp_path / "sig.png"
    sig_path.write_bytes(make_png_bytes())
    slip_path = tmp_path / "slip.jpg"
    slip_path.write_bytes(make_jpeg_bytes(size=(700, 950), color=(240, 248, 255)))

    prop = {
        "property_type": "CONDO",
        "project_name": "Ideo Q Siam",
        "address_line": "88 Phetchaburi Rd",
        "district": "Ratchathewi",
        "province": "Bangkok",
        "property_specs": {"building": "A", "floor": "12", "unit_number": "1208", "area_sqm": 32},
    }
    parties = [
        {
            "role": "TENANT",
            "signing_order": 1,
            "signer_name": "น.ส.พิมพ์ใจ ผู้จอง",
            "signer_email": "guest@example.com",
            "signer_phone": "089-123-4567",
            "sign_status": "SIGNED",
            "signed_at": datetime.now(timezone.utc),
            "signed_ip": "127.0.0.1",
            "verification_method": "OTP_EMAIL",
            "local_signature_path": str(sig_path),
        },
        {
            "role": "LANDLORD",
            "signing_order": 2,
            "signer_name": "นายสมชาย เจ้าของห้อง",
            "signer_email": "owner@example.com",
            "signer_phone": "081-234-5678",
            "sign_status": "SIGNED",
            "signed_at": datetime.now(timezone.utc),
            "signed_ip": "127.0.0.1",
            "verification_method": "OTP_EMAIL",
            "local_signature_path": str(sig_path),
        },
    ]
    payments = [
        {
            "purpose": "BOOKING_FEE",
            "amount": Decimal("5000.00"),
            "promptpay_target": "0812345678",
            "bank_account_info": {"bank_name": "KBANK", "account_name": "Somchai"},
            "transfer_ref_no": "KBNK202612110001",
            "payment_status": "VERIFIED",
            "slip_uploaded_at": datetime.now(timezone.utc),
            "verified_at": datetime.now(timezone.utc),
            "local_slip_path": str(slip_path),
        }
    ]
    booking = {
        "contract_no": "BK-20261211-9901",
        "document_type": "BOOKING",
        "language_mode": "TH_EN",
        "booking_amount": Decimal("5000.00"),
        "booking_expires_at": datetime.now(timezone.utc) + timedelta(days=7),
        "booking_terms": {"special_conditions": "Execute full lease within 7 days."},
        "start_date": "2027-01-01",
        "end_date": None,
        "monthly_rent": Decimal("15000.00"),
        "security_deposit": Decimal("30000.00"),
        "advance_rent": Decimal("15000.00"),
        "payment_due_day": 5,
    }

    res = build_contract_pdf(
        work_dir=tmp_path,
        contract=booking,
        prop=prop,
        parties=parties,
        attachments=[],
        payments=payments,
    )
    assert res.pdf_path.is_file()
    assert 1 <= res.total_pages <= 2, f"Expected Booking PDF to be 1-2 pages, got {res.total_pages}"

    with fitz.open(str(res.pdf_path)) as doc:
        full_text = " ".join("\n".join(p.get_text("text") for p in doc).split())
        total_images = sum(len(p.get_images()) for p in doc)
    assert "BK-20261211-9901" in full_text
    assert "KBNK202612110001" in full_text
    assert "Thai version shall prevail" in full_text
    assert total_images >= 2  # Embedded slip image + signature PNGs


# ---------------------------------------------------------------------------
# 3. Full End-to-End API Integration: Booking -> Double Booking Guard ->
#    Guest PromptPay QR & Slip -> Sign -> Verify -> PDF -> Convert-to-Lease
# ---------------------------------------------------------------------------


def test_full_booking_flow_double_booking_guard_and_convert_to_lease(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]

    owner = db.execute(
        "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
        ("owner-booking@example.com", "นายสมชาย เจ้าของคอนโด"),
    ).fetchone()
    db.commit()
    owner_token = create_user_access_token(user_id=owner["id"], email=owner["email"])
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # 1. Create Property
    prop_res = client.post(
        "/api/v1/properties",
        headers=owner_headers,
        json={
            "property_type": "CONDO",
            "project_name": "Life Asoke",
            "address_line": "100 Asoke-Dindaeng Rd",
            "province": "Bangkok",
            "property_specs": {"building": "S", "floor": "21", "unit_number": "2109", "area_sqm": 35},
        },
    )
    assert prop_res.status_code == 201, prop_res.text
    prop_id = prop_res.json()["id"]

    # 2. Create BOOKING contract (TH_EN, nullable end_date, booking_amount=5000)
    booking_res = client.post(
        "/api/v1/contracts",
        headers=owner_headers,
        json={
            "property_id": prop_id,
            "document_type": "BOOKING",
            "language_mode": "TH_EN",
            "booking_amount": 5000,
            "booking_expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
            "booking_terms": {"special_conditions": "Sign full lease within 7 days"},
            "is_business_operator": True,
            "start_date": "2027-02-01",
            "end_date": None,
            "monthly_rent": 15000,
            "security_deposit": 30000,
            "advance_rent": 15000,
            "payment_due_day": 5,
        },
    )
    assert booking_res.status_code == 201, booking_res.text
    booking_data = booking_res.json()
    booking_id = booking_data["id"]
    assert booking_data["document_type"] == "BOOKING"
    assert booking_data["language_mode"] == "TH_EN"
    assert booking_data["contract_no"].startswith("BK-")
    assert booking_data["end_date"] is None

    # 3. Add Parties: Tenant (order 1) & Landlord (order 2)
    tenant_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=owner_headers,
        json={
            "role": "TENANT",
            "signing_order": 1,
            "signer_name": "Ms. Jane Customer",
            "signer_email": "jane@example.com",
            "signer_phone": "0891112222",
        },
    )
    assert tenant_res.status_code == 201, tenant_res.text
    tenant_party_id = tenant_res.json()["id"]

    landlord_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=owner_headers,
        json={
            "user_id": str(owner["id"]),
            "role": "LANDLORD",
            "signing_order": 2,
            "signer_name": "นายสมชาย เจ้าของคอนโด",
            "signer_email": owner["email"],
        },
    )
    assert landlord_res.status_code == 201, landlord_res.text
    landlord_party_id = landlord_res.json()["id"]

    # 4. Create Booking Payment with PromptPay Target
    pay_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments",
        headers=owner_headers,
        json={
            "purpose": "BOOKING_FEE",
            "amount": 5000,
            "promptpay_target": "081-234-5678",
            "bank_account_info": {"bank_name": "KBANK", "account_name": "Somchai"},
        },
    )
    assert pay_res.status_code == 201, pay_res.text
    payment_id = pay_res.json()["id"]
    assert pay_res.json()["payment_status"] == "PENDING"

    # 5. Submit Booking -> PENDING_SIGNATURE
    sub_res = client.post(f"/api/v1/contracts/{booking_id}/submit", headers=owner_headers)
    assert sub_res.status_code == 200, sub_res.text
    assert sub_res.json()["status"] == "PENDING_SIGNATURE"

    # 6. Partial Unique Index Double-Booking Guard: second booking for same room MUST fail 409
    dup_booking = client.post(
        "/api/v1/contracts",
        headers=owner_headers,
        json={
            "property_id": prop_id,
            "document_type": "BOOKING",
            "booking_amount": 5000,
            "monthly_rent": 15000,
            "security_deposit": 30000,
            "advance_rent": 15000,
        },
    ).json()
    dup_id = dup_booking["id"]
    client.post(
        f"/api/v1/contracts/{dup_id}/parties",
        headers=owner_headers,
        json={"role": "TENANT", "signing_order": 1, "signer_name": "Other", "signer_email": "o@example.com"},
    )
    client.post(
        f"/api/v1/contracts/{dup_id}/parties",
        headers=owner_headers,
        json={"user_id": str(owner["id"]), "role": "LANDLORD", "signing_order": 2, "signer_name": "Owner", "signer_email": owner["email"]},
    )
    dup_sub = client.post(f"/api/v1/contracts/{dup_id}/submit", headers=owner_headers)
    assert dup_sub.status_code == 409
    assert dup_sub.json()["error_code"] == "PROPERTY_ALREADY_BOOKED"

    # 7. Owner issues Guest Link -> Guest fetches Server-Locked PromptPay QR & uploads slip
    link_res = client.post(
        f"/api/v1/contracts/{booking_id}/parties/{tenant_party_id}/guest-link",
        headers=owner_headers,
        json={"expires_minutes": 1440},
    )
    assert link_res.status_code == 200, link_res.text
    guest_token = link_res.json()["token"]
    assert "/payment?signer_token=" in link_res.json()["guest_url"]
    guest_headers = {"Authorization": f"Bearer {guest_token}"}

    qr_res = client.get(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/promptpay-qr",
        headers=guest_headers,
    )
    assert qr_res.status_code == 200, qr_res.text
    assert qr_res.headers.get("cache-control") == "no-store, private"
    qr_body = qr_res.json()
    assert Decimal(str(qr_body["amount"])) == Decimal("5000")
    assert "54075000.00" in qr_body["emvco_payload"]
    assert qr_body["qr_png_base64"].startswith("data:image/png;base64,")

    slip_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        data={"transfer_ref_no": "REF-FIRST-001"},
        files={"file": ("slip1.jpg", make_jpeg_bytes(size=(600, 800)), "image/jpeg")},
    )
    assert slip_res.status_code == 200, slip_res.text
    assert slip_res.json()["payment_status"] == "SLIP_UPLOADED"
    assert slip_res.json()["has_slip"] is True

    # Guest views slip via Private Signed URL
    slip_url_res = client.get(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip-signed-url",
        headers=guest_headers,
    )
    assert slip_url_res.status_code == 200
    assert slip_url_res.headers.get("cache-control") == "no-store, private"
    assert slip_url_res.json()["url"].startswith("https://")

    # 8. Guest requests OTP & signs booking acknowledgment (Auto-Locks contract!)
    sig_b64 = base64.b64encode(make_png_bytes()).decode("ascii")
    guest_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=guest_headers,
        json={},
    ).json()["debug_otp"]
    guest_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={"otp_code": guest_otp, "signature_png_base64": sig_b64, "accepted_terms": True},
    )
    assert guest_sign.status_code == 200, guest_sign.text
    assert guest_sign.json()["is_locked"] is True
    assert guest_sign.json()["all_parties_signed"] is False

    # 9. Landlord tries to sign BEFORE verifying slip -> blocked 409 BOOKING_PAYMENT_NOT_VERIFIED
    owner_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=owner_headers,
        json={"party_id": landlord_party_id},
    ).json()["debug_otp"]
    premature_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=owner_headers,
        json={
            "otp_code": owner_otp,
            "signature_png_base64": sig_b64,
            "accepted_terms": True,
            "party_id": landlord_party_id,
        },
    )
    assert premature_sign.status_code == 409
    assert premature_sign.json()["error_code"] == "BOOKING_PAYMENT_NOT_VERIFIED"

    # 10. Landlord rejects blurry slip -> Guest re-uploads slip (works even though is_locked=True!) -> Landlord VERIFIES
    rej_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/verify",
        headers=owner_headers,
        json={"action": "REJECT", "rejection_reason": "ภาพสลิปไม่ชัด กรุณาแนบใหม่"},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["payment_status"] == "REJECTED"

    reupload_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        data={"transfer_ref_no": "REF-CLEAR-002"},
        files={"file": ("slip2.jpg", make_jpeg_bytes(size=(650, 850)), "image/jpeg")},
    )
    assert reupload_res.status_code == 200, reupload_res.text
    assert reupload_res.json()["payment_status"] == "SLIP_UPLOADED"

    verify_res = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/verify",
        headers=owner_headers,
        json={"action": "VERIFY"},
    )
    assert verify_res.status_code == 200, verify_res.text
    assert verify_res.json()["payment_status"] == "VERIFIED"
    assert verify_res.json()["verified_by"] == str(owner["id"])

    # Verified payment is strictly immutable (P0004)
    tamper_slip = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{payment_id}/slip",
        headers=guest_headers,
        files={"file": ("slip3.jpg", make_jpeg_bytes(), "image/jpeg")},
    )
    assert tamper_slip.status_code == 409
    assert tamper_slip.json()["error_code"] == "PAYMENT_VERIFIED_IMMUTABLE"

    # 11. Landlord signs booking receipt -> Background PDF builds 1-2 page PDF with embedded slip
    final_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=owner_headers,
        json={
            "otp_code": owner_otp,
            "signature_png_base64": sig_b64,
            "accepted_terms": True,
            "party_id": landlord_party_id,
        },
    )
    assert final_sign.status_code == 200, final_sign.text
    assert final_sign.json()["all_parties_signed"] is True

    pdf_status = client.get(f"/api/v1/contracts/{booking_id}/pdf/status", headers=owner_headers)
    assert pdf_status.status_code == 200
    assert pdf_status.json()["contract_status"] == "ACTIVE"
    assert pdf_status.json()["pdf_status"] == "COMPLETED"
    assert 1 <= pdf_status.json()["total_pdf_pages"] <= 2
    assert len(pdf_status.json()["final_pdf_sha256"]) == 64

    # 12. Convert ACTIVE Booking to Full Lease with automatic booking-fee deduction!
    conv_res = client.post(
        f"/api/v1/contracts/{booking_id}/convert-to-lease",
        headers=owner_headers,
        json={
            "start_date": "2027-02-01",
            "end_date": "2028-01-31",
        },
    )
    assert conv_res.status_code == 201, conv_res.text
    conv_body = conv_res.json()
    assert conv_body["source_booking_id"] == booking_id
    assert conv_body["source_booking_status"] == "ENDED"
    assert Decimal(str(conv_body["verified_booking_amount"])) == Decimal("5000.00")
    assert Decimal(str(conv_body["gross_movein_amount"])) == Decimal("45000.00")
    assert Decimal(str(conv_body["net_movein_payable"])) == Decimal("40000.00")

    lease = conv_body["lease"]
    assert lease["document_type"] == "LEASE"
    assert lease["language_mode"] == "TH_EN"
    assert lease["source_booking_id"] == booking_id
    assert lease["status"] == "DRAFT"
    assert lease["contract_code"].startswith("RC-")
    assert lease["contract_no"].startswith("RC-")
    assert len(lease["parties"]) == 2
    assert all(p["sign_status"] == "PENDING" for p in lease["parties"])
    assert lease["terms_snapshot"]["booking_credit"]["net_movein_payable"] == "40000.00"

    # Duplicate conversion must be rejected
    dup_conv = client.post(
        f"/api/v1/contracts/{booking_id}/convert-to-lease",
        headers=owner_headers,
        json={"start_date": "2027-02-01", "end_date": "2028-01-31"},
    )
    assert dup_conv.status_code == 409
    assert dup_conv.json()["error_code"] == "BOOKING_NOT_ACTIVE"
