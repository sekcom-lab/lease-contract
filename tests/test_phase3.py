"""Comprehensive Phase 3 verification test suite.

Covers:
1. app/mailer.py: Resend HTTP API via httpx, dev bypass (RESEND_API_KEY unset + DEBUG_EXPOSE_OTP=true),
   and fail-closed error when unconfigured without dev bypass.
2. app/pdf_builder.py:
   - CONDO + OCPB banner + 3 Annex A photos (= 2 pages) + 5 Annex B photos (= 2 pages,
     METER_WATER & METER_ELECTRIC forced first) + continuous page numbering + SHA-256.
   - HOUSE & TOWNHOME property-specific fields.
   - Adaptive Size Control (Pass 1 -> 1200 px / Q75, Pass 2 -> 1000 px / Q68 + Annex A 1350 px / Q80).
3. app/main.py Phase 3 E-Signature & Background PDF endpoints:
   - POST /sign/request-otp (PENDING_SIGNATURE check, signing_order enforcement, HMAC-SHA256 UPSERT,
     dev debug_otp exposure)
   - POST /sign (accepted_terms check, PNG magic bytes + <=2 MB check, signing_order check,
     wrong OTP attempts increment & 429 OTP_LOCKED at 5 failures, orphan signature cleanup on rollback,
     contract auto-lock after first party signs, OTP deletion, PARTY_SIGNED audit log,
     pdf_status='GENERATING' + BackgroundTask queued strictly AFTER conn.commit())
   - generate_contract_pdf_background (PDF_SEMAPHORE, pg_try_advisory_lock deduplication,
     full success path -> status='ACTIVE', pdf_status='COMPLETED', final_pdf_sha256, total_pdf_pages,
     identity_purge_after = end_date + 90 days, PDF_GENERATED audit log;
     and failure path -> orphan PDF deletion + pdf_status='FAILED' + pdf_error_message)
   - GET /pdf/status, GET /pdf/signed-url (Cache-Control: no-store, private + 409 before ready),
     and POST /pdf/retry (retries FAILED only, rejects COMPLETED write-once).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

from app.auth import create_guest_signer_token, create_user_access_token
from app.config import PROJECT_ROOT, get_settings, load_settings
from app.db import get_db_conn
from app.errors import MailerError, PdfBuildError
from app.mailer import send_contract_notification_email, send_document_link_email, send_signing_otp_email
from app.main import (
    PDF_SEMAPHORE,
    create_app,
    generate_contract_pdf_background,
)
from app.pdf_builder import (
    BILINGUAL_COL_W,
    BILINGUAL_GUTTER,
    BILINGUAL_LEFT_X,
    BILINGUAL_RIGHT_X,
    ContractPDF,
    _resolve_sarabun_fonts,
    build_contract_pdf,
)
from app.storage import PrivateStorageAdapter, get_storage_adapter, normalize_object_key, validate_signed_url_ttl


# ---------------------------------------------------------------------------
# Helpers & Phase 3 In-Memory Doubles
# ---------------------------------------------------------------------------


def make_png_bytes(size: tuple[int, int] = (300, 100), color: tuple[int, int, int, int] = (10, 40, 120, 255)) -> bytes:
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    try:
        for x in range(10, size[0] - 10):
            img.putpixel((x, size[1] // 2), color)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()


def make_jpeg_bytes(size: tuple[int, int] = (1400, 1000), noisy: bool = False) -> bytes:
    if noisy:
        raw = os.urandom(size[0] * size[1] * 3)
        img = Image.frombytes("RGB", size, raw)
    else:
        img = Image.new("RGB", size, (220, 230, 240))
    try:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92)
        return buf.getvalue()
    finally:
        img.close()


class InMemoryPrivateStorage(PrivateStorageAdapter):
    provider_name = "supabase"
    bucket = "lease-private"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted_keys: list[str] = []

    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        upsert: bool = False,
    ) -> str:
        key = normalize_object_key(object_key)
        if not upsert and key in self.objects:
            raise RuntimeError(f"Object already exists (write-once): {key}")
        self.objects[key] = data
        return key

    def download_bytes(self, object_key: str) -> bytes:
        key = normalize_object_key(object_key)
        return self.objects[key]

    def delete_object(self, object_key: str) -> None:
        key = normalize_object_key(object_key)
        self.deleted_keys.append(key)
        self.objects.pop(key, None)

    def create_signed_url(self, object_key: str, *, expires_in: int = 600) -> str:
        ttl = validate_signed_url_ttl(expires_in)
        key = normalize_object_key(object_key)
        return f"https://example.supabase.co/storage/v1/object/sign/lease-private/{key}?token=sig&exp={ttl}"


class FakeCursor:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class FakePhase3DB:
    """In-memory relational double supporting Phase 3 OTP signing, advisory locks & PDF updates."""

    def __init__(self) -> None:
        self.users: dict[UUID, dict[str, Any]] = {}
        self.properties: dict[UUID, dict[str, Any]] = {}
        self.contracts: dict[UUID, dict[str, Any]] = {}
        self.parties: dict[UUID, dict[str, Any]] = {}
        self.attachments: dict[UUID, dict[str, Any]] = {}
        self.signing_otps: dict[tuple[UUID, UUID], dict[str, Any]] = {}
        self.audit_logs: list[dict[str, Any]] = []
        self.advisory_locks: set[str] = set()

        self.commit_count = 0
        self.rollback_count = 0
        self.closed = False
        self.force_sign_update_error: Exception | None = None
        self.force_pdf_commit_error: Exception | None = None

    def seed_user(self, email: str, full_name: str) -> UUID:
        uid = uuid4()
        self.users[uid] = {
            "id": uid,
            "email": email,
            "full_name": full_name,
            "is_active": True,
        }
        return uid

    def seed_condo_contract(
        self,
        *,
        owner_id: UUID,
        landlord_email: str,
        tenant_email: str,
        status: str = "PENDING_SIGNATURE",
        is_business_operator: bool = True,
    ) -> tuple[UUID, UUID, UUID]:
        now = datetime.now(timezone.utc)
        prop_id = uuid4()
        self.properties[prop_id] = {
            "id": prop_id,
            "owner_id": owner_id,
            "property_type": "CONDO",
            "project_name": "เดอะ ไลน์ อโศก",
            "address_line": "99/12 ถนนอโศก-ดินแดง",
            "subdistrict": "มักกะสัน",
            "district": "ราชเทวี",
            "province": "กรุงเทพมหานคร",
            "postal_code": "10400",
            "property_specs": {
                "building": "B",
                "floor": 14,
                "unit_number": "1408",
                "area_sqm": 36.0,
                "parking_slot": "P3-12",
            },
            "created_at": now,
            "updated_at": now,
        }

        contract_id = uuid4()
        self.contracts[contract_id] = {
            "id": contract_id,
            "contract_no": "LC-20261211-P3TEST",
            "property_id": prop_id,
            "created_by": owner_id,
            "parent_contract_id": None,
            "status": status,
            "is_business_operator": is_business_operator,
            "start_date": date(2027, 1, 1),
            "end_date": date(2027, 12, 31),
            "monthly_rent": Decimal("15000.00"),
            "security_deposit": Decimal("30000.00"),
            "advance_rent": Decimal("15000.00"),
            "payment_due_day": 5,
            "utility_rates": {
                "water_rate": "18 บาท/หน่วย",
                "electric_rate": "ตามบิลการไฟฟ้า",
                "initial_water_meter": "100.5",
                "initial_electric_meter": "2500.0",
            },
            "terms_snapshot": {"notes": "ทดสอบระบบลงนามอัตโนมัติ"},
            "is_locked": False,
            "locked_at": None,
            "pdf_status": "NONE",
            "pdf_error_message": None,
            "final_pdf_storage_key": None,
            "final_pdf_sha256": None,
            "total_pdf_pages": None,
            "identity_purge_after": None,
            "created_at": now,
            "updated_at": now,
        }

        landlord_party_id = uuid4()
        self.parties[landlord_party_id] = {
            "id": landlord_party_id,
            "contract_id": contract_id,
            "user_id": owner_id,
            "role": "LANDLORD",
            "signing_order": 1,
            "signer_name": "นายสมชาย ผู้ให้เช่า",
            "signer_email": landlord_email,
            "signer_phone": "081-111-1111",
            "sign_status": "PENDING",
            "signature_storage_key": None,
            "signed_at": None,
            "signed_ip": None,
            "signed_user_agent": None,
            "verification_method": None,
            "created_at": now,
            "updated_at": now,
        }

        tenant_party_id = uuid4()
        self.parties[tenant_party_id] = {
            "id": tenant_party_id,
            "contract_id": contract_id,
            "user_id": None,
            "role": "TENANT",
            "signing_order": 2,
            "signer_name": "นางสาวสุดา ผู้เช่า",
            "signer_email": tenant_email,
            "signer_phone": "082-222-2222",
            "sign_status": "PENDING",
            "signature_storage_key": None,
            "signed_at": None,
            "signed_ip": None,
            "signed_user_agent": None,
            "verification_method": None,
            "created_at": now,
            "updated_at": now,
        }

        return contract_id, landlord_party_id, tenant_party_id

    def commit(self) -> None:
        self.commit_count += 1

    def rollback(self) -> None:
        self.rollback_count += 1

    def close(self) -> None:
        # Keep in-memory state inspectable in tests
        pass

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeCursor:
        norm = " ".join(sql.split())
        now = datetime.now(timezone.utc)

        if "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked" in norm:
            key = str(params[0])
            if key in self.advisory_locks:
                return FakeCursor([{"locked": False}])
            self.advisory_locks.add(key)
            return FakeCursor([{"locked": True}])

        if "SELECT pg_advisory_unlock(hashtext(%s))" in norm:
            self.advisory_locks.discard(str(params[0]))
            return FakeCursor([{"pg_advisory_unlock": True}])

        if "FROM users WHERE id = %s" in norm:
            u = self.users.get(params[0])
            return FakeCursor([u] if u else [])

        if "FROM properties WHERE id = %s" in norm:
            p = self.properties.get(params[0])
            return FakeCursor([p] if p else [])

        if norm.startswith("SELECT * FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            return FakeCursor([c] if c else [])

        if norm.startswith("SELECT status, is_locked, pdf_status FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            return FakeCursor(
                [{"status": c["status"], "is_locked": c["is_locked"], "pdf_status": c["pdf_status"]}]
                if c
                else []
            )

        if "FROM contract_payments" in norm:
            return FakeCursor([])

        if "FROM contract_parties WHERE id = %s AND contract_id = %s" in norm and "user_id = %s" not in norm:
            p = self.parties.get(params[0])
            if p and p["contract_id"] == params[1]:
                return FakeCursor([p])
            return FakeCursor([])

        if "SELECT id FROM contract_parties WHERE contract_id = %s AND" in norm:
            cid, uid, email, _ = params
            for p in self.parties.values():
                if p["contract_id"] == cid and (
                    p["user_id"] == uid
                    or (email is not None and p["signer_email"].lower() == email.lower())
                ):
                    return FakeCursor([{"id": p["id"]}])
            return FakeCursor([])

        if "FROM contract_parties WHERE id = %s AND contract_id = %s AND" in norm:
            pid, cid, uid, email, _ = params
            p = self.parties.get(pid)
            if p and p["contract_id"] == cid and (
                p["user_id"] == uid
                or (email is not None and p["signer_email"].lower() == email.lower())
            ):
                return FakeCursor([p])
            return FakeCursor([])

        if "FROM contract_parties WHERE contract_id = %s AND ( user_id = %s" in norm:
            cid, uid, email, _ = params
            matches = [
                p
                for p in self.parties.values()
                if p["contract_id"] == cid
                and (
                    p["user_id"] == uid
                    or (email is not None and p["signer_email"].lower() == email.lower())
                )
            ]
            matches.sort(key=lambda x: (0 if x["sign_status"] != "SIGNED" else 1, x["signing_order"]))
            return FakeCursor(matches)

        if "SELECT COUNT(*) AS pending_before FROM contract_parties" in norm:
            cid, order = params
            cnt = sum(
                1
                for p in self.parties.values()
                if p["contract_id"] == cid and p["signing_order"] < order and p["sign_status"] != "SIGNED"
            )
            return FakeCursor([{"pending_before": cnt}])

        if "SELECT COUNT(*) AS remaining FROM contract_parties" in norm:
            cid = params[0]
            cnt = sum(
                1
                for p in self.parties.values()
                if p["contract_id"] == cid and p["sign_status"] != "SIGNED"
            )
            return FakeCursor([{"remaining": cnt}])

        if "FROM contract_parties WHERE contract_id = %s ORDER BY" in norm:
            rows = [p for p in self.parties.values() if p["contract_id"] == params[0]]
            rows.sort(key=lambda x: (x["signing_order"], x["created_at"]))
            return FakeCursor(rows)

        if "FROM contract_attachments WHERE contract_id = %s AND is_purged = FALSE" in norm:
            rows = [
                a
                for a in self.attachments.values()
                if a["contract_id"] == params[0] and not a["is_purged"]
            ]
            rows.sort(key=lambda x: (x["category"], x["sort_order"], x["created_at"]))
            return FakeCursor(rows)

        if norm.startswith("INSERT INTO signing_otps"):
            cid, pid, otp_hash, ttl_seconds = params
            exp = now + timedelta(seconds=int(ttl_seconds))
            self.signing_otps[(cid, pid)] = {
                "id": uuid4(),
                "contract_id": cid,
                "party_id": pid,
                "otp_hash": otp_hash,
                "attempts": 0,
                "expires_at": exp,
                "created_at": now,
            }
            return FakeCursor([{"expires_at": exp}])

        if norm.startswith("SELECT ") and "FROM signing_otps WHERE contract_id = %s AND party_id = %s" in norm:
            row = self.signing_otps.get((params[0], params[1]))
            return FakeCursor([row] if row else [])

        if norm.startswith("UPDATE signing_otps SET attempts = attempts + 1"):
            cid, pid = params
            row = self.signing_otps[(cid, pid)]
            row["attempts"] += 1
            return FakeCursor([{"attempts": row["attempts"]}])

        if norm.startswith("DELETE FROM signing_otps WHERE contract_id = %s AND party_id = %s"):
            self.signing_otps.pop((params[0], params[1]), None)
            return FakeCursor([])

        if norm.startswith("UPDATE contract_parties SET sign_status = 'SIGNED'"):
            if self.force_sign_update_error is not None:
                err = self.force_sign_update_error
                self.force_sign_update_error = None
                raise err
            sig_key, signed_ip, ua, pid, cid = params
            p = self.parties[pid]
            assert p["contract_id"] == cid
            p["sign_status"] = "SIGNED"
            p["signature_storage_key"] = sig_key
            p["signed_at"] = now
            p["signed_ip"] = signed_ip
            p["signed_user_agent"] = ua
            p["verification_method"] = "OTP_EMAIL"
            p["updated_at"] = now
            # Mirror PostgreSQL trigger `trg_auto_lock_contract_on_sign`
            c = self.contracts[cid]
            if not c["is_locked"]:
                c["is_locked"] = True
                c["locked_at"] = now
            return FakeCursor([p])

        if norm.startswith("UPDATE contracts SET pdf_status = 'GENERATING'"):
            cid = params[0]
            c = self.contracts[cid]
            c["pdf_status"] = "GENERATING"
            c["pdf_error_message"] = None
            c["updated_at"] = now
            return FakeCursor([c])

        if norm.startswith("UPDATE contracts SET status = 'ACTIVE', pdf_status = 'COMPLETED'"):
            if self.force_pdf_commit_error is not None:
                err = self.force_pdf_commit_error
                self.force_pdf_commit_error = None
                raise err
            storage_key, sha256_val, total_pages, cid = params
            c = self.contracts[cid]
            c["status"] = "ACTIVE"
            c["pdf_status"] = "COMPLETED"
            c["pdf_error_message"] = None
            c["final_pdf_storage_key"] = storage_key
            c["final_pdf_sha256"] = sha256_val
            c["total_pdf_pages"] = total_pages
            end_dt = datetime.combine(c["end_date"], datetime.min.time(), tzinfo=timezone.utc)
            c["identity_purge_after"] = end_dt + timedelta(days=90)
            c["updated_at"] = now
            return FakeCursor([c])

        if norm.startswith("UPDATE contracts SET pdf_status = 'FAILED'"):
            err_msg, cid = params
            c = self.contracts[cid]
            if c["final_pdf_storage_key"] is None:
                c["pdf_status"] = "FAILED"
                c["pdf_error_message"] = err_msg
                c["updated_at"] = now
            return FakeCursor([c])

        if norm.startswith("INSERT INTO contract_audit_logs"):
            # Two shapes: standard 7 params or background 2 params
            if len(params) == 7:
                meta = params[6].obj if hasattr(params[6], "obj") else params[6]
                row = {
                    "id": len(self.audit_logs) + 1,
                    "contract_id": params[0],
                    "actor_user_id": params[1],
                    "actor_party_id": params[2],
                    "event_type": params[3],
                    "ip_address": params[4],
                    "user_agent": params[5],
                    "metadata": meta,
                    "created_at": now,
                }
            else:
                meta = params[1].obj if hasattr(params[1], "obj") else params[1]
                event_type = "PDF_GENERATED" if "'PDF_GENERATED'" in norm else "PDF_GENERATION_FAILED"
                row = {
                    "id": len(self.audit_logs) + 1,
                    "contract_id": params[0],
                    "actor_user_id": None,
                    "actor_party_id": None,
                    "event_type": event_type,
                    "ip_address": None,
                    "user_agent": "system/background-pdf",
                    "metadata": meta,
                    "created_at": now,
                }
            self.audit_logs.append(row)
            return FakeCursor([row])

        raise AssertionError(f"Unhandled FakePhase3DB SQL: {norm}")


# ---------------------------------------------------------------------------
# 1. Mailer Tests (Resend HTTP API + Dev Bypass)
# ---------------------------------------------------------------------------


def test_mailer_resend_http_api_success_and_dev_bypass(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert str(request.url) == "https://api.resend.com/emails"
        assert request.headers["authorization"] == "Bearer re_test_key_123"
        return httpx.Response(200, json={"id": "email_abc123"})

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key_123")
    monkeypatch.setenv("EMAIL_FROM", "contracts@lease.local")
    monkeypatch.setenv("DEBUG_EXPOSE_OTP", "false")
    cfg = load_settings()

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = send_signing_otp_email(
        to_email="tenant@example.com",
        signer_name="คุณสมหญิง",
        contract_code="LC-20261211-001",
        otp_code="123456",
        settings=cfg,
        client=client,
    )
    assert res.sent is True
    assert res.provider == "resend"
    assert res.message_id == "email_abc123"
    assert res.dev_skipped is False
    assert len(captured) == 1

    # Notification email also succeeds
    notif = send_contract_notification_email(
        to_email="landlord@example.com",
        recipient_name="คุณสมชาย",
        contract_code="LC-20261211-001",
        subject="สัญญาเสร็จสมบูรณ์",
        message="สร้างไฟล์ PDF เรียบร้อยแล้ว",
        settings=cfg,
        client=client,
    )
    assert notif.sent is True
    assert len(captured) == 2

    # Dev bypass: RESEND_API_KEY empty + DEBUG_EXPOSE_OTP=true -> skips external HTTP call
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("DEBUG_EXPOSE_OTP", "true")
    dev_cfg = load_settings()
    dev_res = send_signing_otp_email(
        to_email="tenant@example.com",
        signer_name="คุณสมหญิง",
        contract_code="LC-20261211-001",
        otp_code="654321",
        settings=dev_cfg,
    )
    assert dev_res.sent is True
    assert dev_res.dev_skipped is True
    assert dev_res.provider == "resend_dev_bypass"

    # Fail-closed: RESEND_API_KEY empty + DEBUG_EXPOSE_OTP=false -> raises 503 MAIL_SERVICE_NOT_CONFIGURED
    monkeypatch.setenv("DEBUG_EXPOSE_OTP", "false")
    strict_cfg = load_settings()
    with pytest.raises(MailerError) as exc_info:
        send_signing_otp_email(
            to_email="tenant@example.com",
            signer_name="คุณสมหญิง",
            contract_code="LC-20261211-001",
            otp_code="654321",
            settings=strict_cfg,
        )
    assert exc_info.value.status_code == 503
    assert exc_info.value.error_code == "MAIL_SERVICE_NOT_CONFIGURED"


# ---------------------------------------------------------------------------
# 2. Low-RAM PDF Builder & Adaptive Size Control Tests
# ---------------------------------------------------------------------------


def test_pdf_builder_house_and_adaptive_compression() -> None:
    font_dir = PROJECT_ROOT / "tmp" / "fonts"
    use_font_dir = font_dir if (font_dir / "Sarabun-Regular.ttf").is_file() else None

    with tempfile.TemporaryDirectory() as tmp_str:
        work_dir = Path(tmp_str)
        sig_path = work_dir / "sig.png"
        sig_path.write_bytes(make_png_bytes())

        # Create high-entropy noisy images so initial PDF exceeds a tight 250 KB threshold,
        # triggering Adaptive Compression Pass 1 / Pass 2
        att_a = work_dir / "id_1.jpg"
        att_b1 = work_dir / "meter_e.jpg"
        att_b2 = work_dir / "meter_w.jpg"
        att_a.write_bytes(make_jpeg_bytes(size=(1600, 1100), noisy=True))
        att_b1.write_bytes(make_jpeg_bytes(size=(1600, 1200), noisy=True))
        att_b2.write_bytes(make_jpeg_bytes(size=(1600, 1200), noisy=True))

        raw_sum = att_a.stat().st_size + att_b1.stat().st_size + att_b2.stat().st_size
        # Choose a threshold strictly smaller than raw uncompressed PDF, forcing adaptive compression
        tight_limit = int(raw_sum * 0.72)

        result = build_contract_pdf(
            work_dir=work_dir,
            contract={
                "id": uuid4(),
                "contract_no": "LC-20261211-HOUSE1",
                "is_business_operator": False,
                "start_date": date(2027, 2, 1),
                "end_date": date(2028, 1, 31),
                "monthly_rent": Decimal("25000.00"),
                "security_deposit": Decimal("50000.00"),
                "advance_rent": Decimal("25000.00"),
                "payment_due_day": 1,
                "utility_rates": {"initial_water_meter": "0120", "initial_electric_meter": "4580"},
                "terms_snapshot": {},
                "created_at": datetime.now(timezone.utc),
            },
            prop={
                "property_type": "HOUSE",
                "project_name": "หมู่บ้านพฤกษาวิลล์",
                "address_line": "88/12 ถนนราชพฤกษ์",
                "province": "นนทบุรี",
                "property_specs": {
                    "house_number": "88/12",
                    "title_deed_no": "998877",
                    "area_sqw": 62.5,
                },
            },
            parties=[
                {
                    "id": uuid4(),
                    "role": "LANDLORD",
                    "signer_name": "นายประสิทธิ์ เจ้าของบ้าน",
                    "signer_email": "owner@example.com",
                    "sign_status": "SIGNED",
                    "signed_at": datetime.now(timezone.utc),
                    "signed_ip": "1.2.3.4",
                    "verification_method": "OTP_EMAIL",
                    "local_signature_path": str(sig_path),
                }
            ],
            attachments=[
                {
                    "id": uuid4(),
                    "category": "IDENTITY_OWNERSHIP",
                    "room_tag": "TITLE_DEED",
                    "caption": "โฉนดที่ดินบ้านเดี่ยว",
                    "sort_order": 0,
                    "is_purged": False,
                    "local_path": str(att_a),
                },
                {
                    "id": uuid4(),
                    "category": "CHECKIN_CONDITION",
                    "room_tag": "METER_ELECTRIC",
                    "caption": "มิเตอร์ไฟฟ้าหน้าบ้าน",
                    "sort_order": 2,
                    "is_purged": False,
                    "local_path": str(att_b1),
                },
                {
                    "id": uuid4(),
                    "category": "CHECKIN_CONDITION",
                    "room_tag": "METER_WATER",
                    "caption": "มิเตอร์น้ำหน้าบ้าน",
                    "sort_order": 3,
                    "is_purged": False,
                    "local_path": str(att_b2),
                },
            ],
            max_pdf_bytes=tight_limit,
            font_dir=use_font_dir,
        )

        assert result.compression_pass >= 1, "Expected adaptive compression Pass 1 or Pass 2 to trigger"
        assert result.file_size_bytes <= tight_limit
        assert result.sha256 == hashlib.sha256(result.pdf_path.read_bytes()).hexdigest()
        assert result.annex_a_pages == 1
        assert result.annex_b_pages == 1

        doc = fitz.open(str(result.pdf_path))
        try:
            full_text = "\n".join(doc[i].get_text("text") for i in range(doc.page_count))
            assert "88/12" in full_text
            assert "998877" in full_text
            assert "62.5" in full_text
        finally:
            doc.close()


def test_pdf_builder_path_traversal_guard_and_deterministic_ordering() -> None:
    font_dir = PROJECT_ROOT / "tmp" / "fonts"
    use_font_dir = font_dir if (font_dir / "Sarabun-Regular.ttf").is_file() else None

    base_contract = {
        "id": uuid4(),
        "contract_no": "LC-20261211-GUARD",
        "is_business_operator": False,
        "start_date": date(2027, 1, 1),
        "end_date": date(2027, 12, 31),
        "monthly_rent": Decimal("15000.00"),
        "security_deposit": Decimal("30000.00"),
        "advance_rent": Decimal("15000.00"),
        "payment_due_day": 5,
        "utility_rates": {},
        "terms_snapshot": {},
        "created_at": datetime.now(timezone.utc),
    }
    base_prop = {
        "property_type": "CONDO",
        "project_name": "เดอะ การ์ด เรสซิเดนซ์",
        "address_line": "123 ถนนสุขุมวิท",
        "province": "กรุงเทพมหานคร",
        "property_specs": {"unit_number": "901", "area_sqm": 35},
    }

    with tempfile.TemporaryDirectory() as outer_str:
        outer_dir = Path(outer_str)
        work_dir = outer_dir / "contract_work"
        work_dir.mkdir(parents=True, exist_ok=True)

        outside_file = outer_dir / "secret.jpg"
        outside_file.write_bytes(make_jpeg_bytes((320, 240)))

        # 1. Attachment outside work_dir must be blocked
        with pytest.raises(PdfBuildError) as att_exc:
            build_contract_pdf(
                work_dir=work_dir,
                contract=base_contract,
                prop=base_prop,
                parties=[],
                attachments=[
                    {
                        "id": uuid4(),
                        "category": "IDENTITY_OWNERSHIP",
                        "room_tag": "ID_CARD",
                        "caption": "traversal attempt",
                        "sort_order": 0,
                        "is_purged": False,
                        "local_path": str(outside_file),
                    }
                ],
                font_dir=use_font_dir,
            )
        assert att_exc.value.error_code == "INVALID_MEDIA_PATH"

        # 2. Signature outside work_dir must be blocked
        outside_sig = outer_dir / "sig_outside.png"
        outside_sig.write_bytes(make_png_bytes())
        with pytest.raises(PdfBuildError) as sig_exc:
            build_contract_pdf(
                work_dir=work_dir,
                contract=base_contract,
                prop=base_prop,
                parties=[
                    {
                        "id": uuid4(),
                        "role": "LANDLORD",
                        "signing_order": 1,
                        "signer_name": "ผู้ให้เช่าทดสอบ",
                        "sign_status": "SIGNED",
                        "local_signature_path": str(outside_sig),
                    }
                ],
                attachments=[],
                font_dir=use_font_dir,
            )
        assert sig_exc.value.error_code == "INVALID_MEDIA_PATH"

        # 3. Missing attachment inside work_dir must fail clearly
        with pytest.raises(PdfBuildError) as missing_exc:
            build_contract_pdf(
                work_dir=work_dir,
                contract=base_contract,
                prop=base_prop,
                parties=[],
                attachments=[
                    {
                        "id": uuid4(),
                        "category": "IDENTITY_OWNERSHIP",
                        "room_tag": "ID_CARD",
                        "caption": "missing file",
                        "sort_order": 0,
                        "is_purged": False,
                        "local_path": str(work_dir / "does_not_exist.jpg"),
                    }
                ],
                font_dir=use_font_dir,
            )
        assert missing_exc.value.error_code == "MISSING_MEDIA_FILE"

        # 4. Deterministic sorting for Annex A (sort_order) and parties (signing_order)
        a_second = work_dir / "a2.jpg"
        a_first = work_dir / "a1.jpg"
        a_second.write_bytes(make_jpeg_bytes((400, 300)))
        a_first.write_bytes(make_jpeg_bytes((400, 300)))

        res = build_contract_pdf(
            work_dir=work_dir,
            contract=base_contract,
            prop=base_prop,
            parties=[
                {
                    "id": uuid4(),
                    "role": "TENANT",
                    "signing_order": 2,
                    "signer_name": "TENANT_ORDER_2",
                    "sign_status": "PENDING",
                },
                {
                    "id": uuid4(),
                    "role": "LANDLORD",
                    "signing_order": 1,
                    "signer_name": "LANDLORD_ORDER_1",
                    "sign_status": "PENDING",
                },
            ],
            attachments=[
                {
                    "id": uuid4(),
                    "category": "IDENTITY_OWNERSHIP",
                    "room_tag": "TITLE_DEED",
                    "caption": "ANNEX_A_DOC_2",
                    "sort_order": 2,
                    "is_purged": False,
                    "local_path": str(a_second),
                },
                {
                    "id": uuid4(),
                    "category": "IDENTITY_OWNERSHIP",
                    "room_tag": "ID_CARD",
                    "caption": "ANNEX_A_DOC_1",
                    "sort_order": 1,
                    "is_purged": False,
                    "local_path": str(a_first),
                },
            ],
            font_dir=use_font_dir,
        )
        doc = fitz.open(str(res.pdf_path))
        try:
            p1_text = doc[0].get_text("text")
            idx_landlord = p1_text.find("LANDLORD_ORDER_1")
            idx_tenant = p1_text.find("TENANT_ORDER_2")
            assert idx_landlord != -1 and idx_tenant != -1
            assert idx_landlord < idx_tenant

            annex_a_text = doc[-1].get_text("text")
            idx_doc1 = annex_a_text.find("ANNEX_A_DOC_1")
            idx_doc2 = annex_a_text.find("ANNEX_A_DOC_2")
            assert idx_doc1 != -1 and idx_doc2 != -1
            assert idx_doc1 < idx_doc2
        finally:
            doc.close()


# ---------------------------------------------------------------------------
# 3. Phase 3 Endpoints & Background PDF Task Tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def phase3_ctx(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://app.lease.local")
    monkeypatch.setenv("JWT_SECRET", "phase3-test-jwt-secret-key-at-least-32-chars!")
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("DEBUG_EXPOSE_OTP", "true")
    monkeypatch.setenv("OTP_TTL_SECONDS", "300")
    monkeypatch.setenv("OTP_MAX_ATTEMPTS", "5")
    get_settings.cache_clear()

    db = FakePhase3DB()
    storage = InMemoryPrivateStorage()
    test_app = create_app()

    def override_db():
        yield db

    test_app.dependency_overrides[get_db_conn] = override_db
    test_app.dependency_overrides[get_storage_adapter] = lambda: storage

    # Wire background task to the same in-memory DB & Storage
    monkeypatch.setattr("app.main.open_db_connection", lambda dsn=None: db)
    monkeypatch.setattr("app.main.get_storage_adapter", lambda: storage)

    client = TestClient(test_app, raise_server_exceptions=False)
    yield client, db, storage
    get_settings.cache_clear()


def test_atomic_otp_signing_order_lockout_rollback_and_background_pdf(phase3_ctx) -> None:
    client, db, storage = phase3_ctx
    assert isinstance(PDF_SEMAPHORE, asyncio.Semaphore)

    owner_id = db.seed_user("landlord@example.com", "นายสมชาย ผู้ให้เช่า")
    contract_id, landlord_pid, tenant_pid = db.seed_condo_contract(
        owner_id=owner_id,
        landlord_email="landlord@example.com",
        tenant_email="tenant@example.com",
    )

    # Seed one Annex A and one Annex B image in storage for background PDF generation
    a_key = f"contracts/{contract_id}/attachments/identity_ownership/a1.jpg"
    b_key = f"contracts/{contract_id}/attachments/checkin_condition/b1.jpg"
    storage.upload_bytes(a_key, make_jpeg_bytes((600, 400)), content_type="image/jpeg")
    storage.upload_bytes(b_key, make_jpeg_bytes((600, 400)), content_type="image/jpeg")
    now = datetime.now(timezone.utc)
    db.attachments[uuid4()] = {
        "id": uuid4(),
        "contract_id": contract_id,
        "category": "IDENTITY_OWNERSHIP",
        "room_tag": "ID_CARD",
        "caption": "บัตรประชาชน",
        "sort_order": 0,
        "processed_storage_key": a_key,
        "is_purged": False,
        "created_at": now,
    }
    db.attachments[uuid4()] = {
        "id": uuid4(),
        "contract_id": contract_id,
        "category": "CHECKIN_CONDITION",
        "room_tag": "METER_WATER",
        "caption": "มิเตอร์น้ำตั้งต้น",
        "sort_order": 0,
        "processed_storage_key": b_key,
        "is_purged": False,
        "created_at": now,
    }

    landlord_token = create_user_access_token(user_id=owner_id, email="landlord@example.com")
    tenant_guest_token = create_guest_signer_token(
        contract_id=contract_id,
        party_id=tenant_pid,
        signer_email="tenant@example.com",
    )
    landlord_headers = {"Authorization": f"Bearer {landlord_token}"}
    tenant_headers = {"Authorization": f"Bearer {tenant_guest_token}"}

    # 1. Tenant (order 2) CANNOT request OTP before Landlord (order 1) signs
    r_early = client.post(f"/api/v1/contracts/{contract_id}/sign/request-otp", headers=tenant_headers)
    assert r_early.status_code == 409
    assert r_early.json()["error_code"] == "SIGNING_ORDER_NOT_READY"

    # 2. Landlord requests OTP (Dev bypass + debug_otp returned)
    r_otp1 = client.post(f"/api/v1/contracts/{contract_id}/sign/request-otp", headers=landlord_headers)
    assert r_otp1.status_code == 200
    body_otp1 = r_otp1.json()
    assert body_otp1["sent"] is True
    assert body_otp1["dev_skipped"] is True
    assert len(body_otp1["debug_otp"]) == 6
    landlord_otp = body_otp1["debug_otp"]

    valid_sig_b64 = "data:image/png;base64," + base64.b64encode(make_png_bytes()).decode("ascii")

    # 3. Reject accepted_terms=False
    r_no_terms = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={"otp_code": landlord_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": False},
    )
    assert r_no_terms.status_code == 422
    assert r_no_terms.json()["error_code"] == "TERMS_NOT_ACCEPTED"

    # 4. Reject non-PNG magic bytes (JPEG spoofed as PNG)
    fake_jpg_b64 = base64.b64encode(make_jpeg_bytes((100, 100))).decode("ascii")
    r_bad_png = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={"otp_code": landlord_otp, "signature_png_base64": fake_jpg_b64, "accepted_terms": True},
    )
    assert r_bad_png.status_code == 422
    assert r_bad_png.json()["error_code"] == "INVALID_SIGNATURE_IMAGE"

    # 5. Wrong OTP 5 times -> 429 OTP_LOCKED on 5th wrong attempt
    wrong_otp = "000000" if landlord_otp != "000000" else "999999"
    for attempt_idx in range(1, 5):
        r_wrong = client.post(
            f"/api/v1/contracts/{contract_id}/sign",
            headers=landlord_headers,
            json={"otp_code": wrong_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
        )
        assert r_wrong.status_code == 422
        assert r_wrong.json()["error_code"] == "INVALID_OTP"
        assert r_wrong.json()["extra"]["attempts_remaining"] == 5 - attempt_idx

    r_locked = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={"otp_code": wrong_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_locked.status_code == 429
    assert r_locked.json()["error_code"] == "OTP_LOCKED"

    # 6. Request fresh OTP (UPSERT resets attempts = 0)
    r_otp1_new = client.post(f"/api/v1/contracts/{contract_id}/sign/request-otp", headers=landlord_headers)
    assert r_otp1_new.status_code == 200
    landlord_otp = r_otp1_new.json()["debug_otp"]

    # 7. Simulate DB failure during sign -> orphan signature PNG MUST be deleted from storage
    db.force_sign_update_error = RuntimeError("Simulated DB failure")
    r_err = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={"otp_code": landlord_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_err.status_code == 500
    assert any(f"contracts/{contract_id}/signatures/" in k for k in storage.deleted_keys)

    # 8. Landlord signs successfully -> locks contract, deletes OTP, pdf_status still NONE
    r_sign1 = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=landlord_headers,
        json={"otp_code": landlord_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_sign1.status_code == 200
    s1 = r_sign1.json()
    assert s1["is_locked"] is True
    assert s1["all_parties_signed"] is False
    assert s1["pdf_status"] == "NONE"
    assert (contract_id, landlord_pid) not in db.signing_otps

    # PDF signed-url before completion -> 409 PDF_NOT_READY
    r_pdf_early = client.get(f"/api/v1/contracts/{contract_id}/pdf/signed-url", headers=landlord_headers)
    assert r_pdf_early.status_code == 409
    assert r_pdf_early.json()["error_code"] == "PDF_NOT_READY"

    # 9. Tenant (order 2, guest signer) requests OTP & signs -> triggers Background PDF Task AFTER commit!
    r_otp2 = client.post(f"/api/v1/contracts/{contract_id}/sign/request-otp", headers=tenant_headers)
    assert r_otp2.status_code == 200
    tenant_otp = r_otp2.json()["debug_otp"]

    r_sign2 = client.post(
        f"/api/v1/contracts/{contract_id}/sign",
        headers=tenant_headers,
        json={"otp_code": tenant_otp, "signature_png_base64": valid_sig_b64, "accepted_terms": True},
    )
    assert r_sign2.status_code == 200
    s2 = r_sign2.json()
    assert s2["all_parties_signed"] is True
    assert s2["pdf_status"] == "GENERATING"

    # TestClient executes FastAPI BackgroundTasks before returning, so PDF should now be COMPLETED!
    r_status = client.get(f"/api/v1/contracts/{contract_id}/pdf/status", headers=landlord_headers)
    assert r_status.status_code == 200
    assert r_status.headers["cache-control"] == "no-store, private"
    st = r_status.json()
    assert st["contract_status"] == "ACTIVE"
    assert st["pdf_status"] == "COMPLETED"
    assert len(st["final_pdf_sha256"]) == 64
    assert st["total_pdf_pages"] >= 3

    # Verify identity_purge_after = end_date + 90 days & PDF_GENERATED audit log
    c_row = db.contracts[contract_id]
    assert c_row["identity_purge_after"].date() == c_row["end_date"] + timedelta(days=90)
    assert c_row["final_pdf_storage_key"] == f"contracts/{contract_id}/final/LC-20261211-P3TEST.pdf"
    assert c_row["final_pdf_storage_key"] in storage.objects
    event_types = [log["event_type"] for log in db.audit_logs if log["contract_id"] == contract_id]
    assert "PARTY_SIGNED" in event_types
    assert "PDF_GENERATED" in event_types

    # 10. Signed URL returns private signed URL with Cache-Control: no-store, private
    r_url = client.get(f"/api/v1/contracts/{contract_id}/pdf/signed-url", headers=tenant_headers)
    assert r_url.status_code == 200
    assert r_url.headers["cache-control"] == "no-store, private"
    url_body = r_url.json()
    assert "/object/public/" not in url_body["url"]
    assert url_body["expires_in"] == 600
    assert url_body["sha256"] == st["final_pdf_sha256"]
    assert url_body["filename"] == "LC-20261211-P3TEST.pdf"

    # 11. Retry on COMPLETED PDF is blocked (Write-Once)
    r_retry_done = client.post(f"/api/v1/contracts/{contract_id}/pdf/retry", headers=landlord_headers)
    assert r_retry_done.status_code == 409
    assert r_retry_done.json()["error_code"] == "PDF_ALREADY_COMPLETED"


def test_background_pdf_failure_cleanup_and_retry_endpoint(phase3_ctx) -> None:
    client, db, storage = phase3_ctx
    owner_id = db.seed_user("owner2@example.com", "ผู้ให้เช่า 2")
    contract_id, p1, p2 = db.seed_condo_contract(
        owner_id=owner_id,
        landlord_email="owner2@example.com",
        tenant_email="tenant2@example.com",
    )
    # Mark both parties already signed
    now = datetime.now(timezone.utc)
    for pid in (p1, p2):
        db.parties[pid]["sign_status"] = "SIGNED"
        db.parties[pid]["signed_at"] = now
    db.contracts[contract_id]["is_locked"] = True
    db.contracts[contract_id]["pdf_status"] = "GENERATING"

    # Force DB error right after PDF upload -> must delete orphan PDF and mark FAILED
    db.force_pdf_commit_error = RuntimeError("Simulated Neon commit timeout")
    asyncio.run(generate_contract_pdf_background(str(contract_id)))

    c_row = db.contracts[contract_id]
    assert c_row["pdf_status"] == "FAILED"
    assert "Simulated Neon commit timeout" in (c_row["pdf_error_message"] or "")
    expected_pdf_key = f"contracts/{contract_id}/final/LC-20261211-P3TEST.pdf"
    assert expected_pdf_key in storage.deleted_keys
    assert expected_pdf_key not in storage.objects
    assert str(contract_id) not in db.advisory_locks  # advisory lock released in finally

    # Retry endpoint re-queues generation and succeeds
    token = create_user_access_token(user_id=owner_id, email="owner2@example.com")
    r_retry = client.post(
        f"/api/v1/contracts/{contract_id}/pdf/retry",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_retry.status_code == 200
    assert r_retry.json()["pdf_status"] == "GENERATING"

    # After background task completes, status is COMPLETED & ACTIVE
    assert db.contracts[contract_id]["pdf_status"] == "COMPLETED"
    assert db.contracts[contract_id]["status"] == "ACTIVE"
    assert expected_pdf_key in storage.objects


def test_advisory_lock_prevents_duplicate_pdf_generation(phase3_ctx) -> None:
    _client, db, storage = phase3_ctx
    owner_id = db.seed_user("owner3@example.com", "ผู้ให้เช่า 3")
    contract_id, p1, p2 = db.seed_condo_contract(
        owner_id=owner_id,
        landlord_email="owner3@example.com",
        tenant_email="tenant3@example.com",
    )
    db.contracts[contract_id]["pdf_status"] = "GENERATING"

    # Pre-acquire advisory lock to simulate concurrent worker
    db.advisory_locks.add(str(contract_id))
    asyncio.run(generate_contract_pdf_background(str(contract_id)))

    # Should have exited early without building or uploading PDF
    assert db.contracts[contract_id]["pdf_status"] == "GENERATING"
    assert len(storage.objects) == 0


def test_bilingual_row_geometry_and_optional_clauses(tmp_path: Path) -> None:
    """Verify exact 85 + 4 + 85 mm bilingual_row geometry, equalized height, and TM.30/late-fee/short-term clauses."""
    assert BILINGUAL_COL_W == 85.0
    assert BILINGUAL_GUTTER == 4.0
    assert BILINGUAL_RIGHT_X == BILINGUAL_LEFT_X + 89.0

    font_dir = PROJECT_ROOT / "tmp" / "fonts"
    use_font_dir = font_dir if (font_dir / "Sarabun-Regular.ttf").is_file() else None
    reg_font, bold_font = _resolve_sarabun_fonts(font_dir=use_font_dir)

    pdf = ContractPDF(
        contract_code="RC-2026-BROW01",
        regular_font_path=reg_font,
        bold_font_path=bold_font,
        document_type="LEASE",
        language_mode="TH_EN",
    )
    pdf.add_page()
    y_before = pdf.get_y()
    h1 = pdf.bilingual_row(
        "หัวข้อทดสอบภาษาไทยแบบหนา",
        "Bold English Heading Test",
        is_bold=True,
    )
    y_after_1 = pdf.get_y()
    assert abs((y_after_1 - y_before) - h1) < 0.01

    # Asymmetric lengths: very long Thai text paired with short English text -> height must accommodate Thai
    h2 = pdf.bilingual_row(
        "ข้อความภาษาไทยขนาดยาวมากเพื่อทดสอบการคำนวณจำนวนบรรทัดด้วย dry_run=True "
        "ให้ฝั่งภาษาอังกฤษและฝั่งภาษาไทยมีความสูงเท่ากันพอดีไม่เหลื่อมบรรทัดหรือตัดหน้าแยกกัน",
        "Short English.",
        is_bold=False,
    )
    assert h2 > h1

    # Build a full TH_EN lease with TM.30, daily late fee, short-term sublease ban & booking deduction
    res = build_contract_pdf(
        work_dir=tmp_path,
        contract={
            "id": uuid4(),
            "contract_code": "RC-2026-OPT01",
            "document_type": "LEASE",
            "language_mode": "TH_EN",
            "source_booking_id": uuid4(),
            "is_business_operator": True,
            "start_date": date(2027, 1, 1),
            "end_date": date(2027, 12, 31),
            "monthly_rent": Decimal("20000.00"),
            "security_deposit": Decimal("40000.00"),
            "advance_rent": Decimal("20000.00"),
            "payment_due_day": 5,
            "utility_rates": {},
            "terms_snapshot": {
                "booking_deduction": {
                    "source_booking_code": "BK-2026-000777",
                    "booking_amount": "5000.00",
                    "net_movein_payable": "55000.00",
                },
                "tm30_required": True,
                "late_fee_per_day": 300,
                "no_short_term_sublease": True,
            },
            "created_at": datetime.now(timezone.utc),
        },
        prop={
            "property_type": "CONDO",
            "project_name": "โนเบิล รีมิกซ์",
            "address_line": "772 ถนนสุขุมวิท",
            "province": "กรุงเทพมหานคร",
            "property_specs": {
                "project_name_en": "Noble Remix",
                "address_en": "772 Sukhumvit Rd, Bangkok",
                "building": "A",
                "floor": 10,
                "unit_number": "1012",
                "area_sqm": 45.0,
            },
        },
        parties=[],
        attachments=[],
        font_dir=use_font_dir,
    )
    with fitz.open(str(res.pdf_path)) as doc:
        txt = " ".join("\n".join(p.get_text("text") for p in doc).split())
        compact_txt = "".join(txt.split())
    assert "Noble Remix" in txt
    assert "หักเงินจองที่" in compact_txt and "ตามใบจองเลขที่BK-2026-000777" in compact_txt
    assert "วันเข้าอยู่" in compact_txt
    assert "55,000.00" in compact_txt
    assert "ตม.30" in compact_txt and "TM.30" in txt
    assert "300.00" in compact_txt
    assert "Airbnb" in txt
    assert "ให้ถือเอาข้อความภาษาไทยเป็นหลัก" in compact_txt
    assert "Thai version shall prevail" in txt


def test_mailer_document_link_and_dev_bypass_even_with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """DEBUG_EXPOSE_OTP=true in non-production must skip external Resend HTTP calls."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("RESEND_API_KEY", "re_dummy_dev_key")
    monkeypatch.setenv("DEBUG_EXPOSE_OTP", "true")
    cfg = load_settings()

    res = send_document_link_email(
        to_email="guest@example.com",
        recipient_name="คุณลูกค้า",
        contract_code="BK-2026-000101",
        document_url="https://app.lease.local/contracts/123/payment?signer_token=abc",
        document_type="BOOKING",
        language_mode="TH_EN",
        settings=cfg,
    )
    assert res.sent is True
    assert res.dev_skipped is True
    assert res.provider == "resend_dev_bypass"


def test_booking_landlord_sign_with_verify_payment_now_atomic(integration_ctx) -> None:
    """Landlord signing a BOOKING with verify_payment_now=True atomically verifies an uploaded slip ONLY after OTP succeeds."""
    client = integration_ctx["client"]
    db = integration_ctx["db"]

    owner = db.execute(
        "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
        ("owner-vnow@example.com", "นายสมชาย รับจอง"),
    ).fetchone()
    db.commit()
    owner_token = create_user_access_token(user_id=owner["id"], email=owner["email"])
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    prop_id = client.post(
        "/api/v1/properties",
        headers=owner_headers,
        json={
            "property_type": "CONDO",
            "project_name": "Ashton Asoke",
            "address_line": "21 Asoke Montri Rd",
            "province": "Bangkok",
            "property_specs": {"unit_number": "3201", "area_sqm": 34},
        },
    ).json()["id"]

    expires_at = datetime.now(timezone.utc) + timedelta(days=5)
    booking_id = client.post(
        "/api/v1/contracts",
        headers=owner_headers,
        json={
            "property_id": prop_id,
            "document_type": "BOOKING",
            "language_mode": "TH_EN",
            "booking_amount": 5000,
            "booking_expires_at": expires_at.isoformat(),
            "monthly_rent": 18000,
            "security_deposit": 36000,
            "advance_rent": 18000,
        },
    ).json()["id"]

    t_pid = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=owner_headers,
        json={"role": "TENANT", "signing_order": 1, "signer_name": "ผู้จอง", "signer_email": "buyer@example.com"},
    ).json()["id"]
    l_pid = client.post(
        f"/api/v1/contracts/{booking_id}/parties",
        headers=owner_headers,
        json={"user_id": str(owner["id"]), "role": "LANDLORD", "signing_order": 2, "signer_name": "เจ้าของ", "signer_email": owner["email"]},
    ).json()["id"]

    pay_id = client.post(
        f"/api/v1/contracts/{booking_id}/payments",
        headers=owner_headers,
        json={"purpose": "BOOKING_FEE", "amount": 5000, "promptpay_target": "0812345678"},
    ).json()["id"]

    assert client.post(f"/api/v1/contracts/{booking_id}/submit", headers=owner_headers).status_code == 200

    guest_token = client.post(
        f"/api/v1/contracts/{booking_id}/parties/{t_pid}/guest-link",
        headers=owner_headers,
        json={},
    ).json()["token"]
    guest_headers = {"Authorization": f"Bearer {guest_token}"}

    sig_b64 = base64.b64encode(make_png_bytes()).decode("ascii")
    # Tenant signs first (before slip uploaded)
    t_otp = client.post(f"/api/v1/contracts/{booking_id}/sign/request-otp", headers=guest_headers, json={}).json()["debug_otp"]
    assert client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=guest_headers,
        json={"otp_code": t_otp, "signature_png_base64": sig_b64, "accepted_terms": True},
    ).status_code == 200

    # Landlord tries verify_payment_now=True BEFORE any slip is uploaded -> 409
    l_otp = client.post(
        f"/api/v1/contracts/{booking_id}/sign/request-otp",
        headers=owner_headers,
        json={"party_id": l_pid},
    ).json()["debug_otp"]
    no_slip_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=owner_headers,
        json={
            "otp_code": l_otp,
            "signature_png_base64": sig_b64,
            "accepted_terms": True,
            "party_id": l_pid,
            "verify_payment_now": True,
        },
    )
    assert no_slip_sign.status_code == 409
    assert no_slip_sign.json()["error_code"] == "BOOKING_PAYMENT_NOT_VERIFIED"

    # Tenant uploads transfer slip -> status becomes SLIP_UPLOADED
    slip_up = client.post(
        f"/api/v1/contracts/{booking_id}/payments/{pay_id}/slip",
        headers=guest_headers,
        data={"transfer_ref_no": "VNOW-REF-001"},
        files={"file": ("slip.jpg", make_jpeg_bytes((600, 800)), "image/jpeg")},
    )
    assert slip_up.status_code == 200
    assert slip_up.json()["payment_status"] == "SLIP_UPLOADED"

    # Landlord sends WRONG OTP with verify_payment_now=True -> payment MUST NOT become VERIFIED!
    wrong_otp = "000000" if l_otp != "000000" else "999999"
    bad_otp_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=owner_headers,
        json={
            "otp_code": wrong_otp,
            "signature_png_base64": sig_b64,
            "accepted_terms": True,
            "party_id": l_pid,
            "verify_payment_now": True,
        },
    )
    assert bad_otp_sign.status_code == 422
    pays_after_bad = client.get(f"/api/v1/contracts/{booking_id}/payments", headers=owner_headers).json()["items"]
    assert pays_after_bad[0]["payment_status"] == "SLIP_UPLOADED"

    # Landlord signs with VALID OTP + verify_payment_now=True -> atomically VERIFIES payment & builds BOOKING PDF!
    ok_sign = client.post(
        f"/api/v1/contracts/{booking_id}/sign",
        headers=owner_headers,
        json={
            "otp_code": l_otp,
            "signature_png_base64": sig_b64,
            "accepted_terms": True,
            "party_id": l_pid,
            "verify_payment_now": True,
        },
    )
    assert ok_sign.status_code == 200, ok_sign.text
    assert ok_sign.json()["all_parties_signed"] is True

    pays_after_ok = client.get(f"/api/v1/contracts/{booking_id}/payments", headers=owner_headers).json()["items"]
    assert pays_after_ok[0]["payment_status"] == "VERIFIED"

    pdf_st = client.get(f"/api/v1/contracts/{booking_id}/pdf/status", headers=owner_headers).json()
    assert pdf_st["contract_status"] == "ACTIVE"
    assert pdf_st["pdf_status"] == "COMPLETED"
    assert 1 <= pdf_st["total_pdf_pages"] <= 2

    # Verify BOOKING identity_purge_after = booking_expires_at + 90 days
    c_detail = client.get(f"/api/v1/contracts/{booking_id}", headers=owner_headers).json()
    purge_dt = datetime.fromisoformat(c_detail["identity_purge_after"].replace("Z", "+00:00"))
    expected_purge = expires_at + timedelta(days=90)
    assert abs((purge_dt - expected_purge).total_seconds()) < 5.0
