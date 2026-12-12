"""Comprehensive Phase 2 verification test suite.

Covers:
1. Security & runtime fail-fast config guards (MASTER_RULES.md)
2. Private Storage Adapter (Supabase via httpx + Cloudflare R2 via boto3)
3. Synchronous in-memory image processing & Thai watermarking (both categories)
4. FastAPI CORS, Global PostgreSQL Exception Handlers, Auth/IDOR, and all Phase 2 endpoints
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageOps

from app.auth import create_guest_signer_token, create_user_access_token
from app.config import get_settings, load_settings
from app.db import get_db_conn, resolve_neon_dsn
from app.errors import ImageValidationError
from app.image_processor import (
    MAX_LONG_EDGE_PX,
    MAX_UPLOAD_BYTES,
    ProcessedImageResult,
    process_image,
    validate_magic_bytes,
)
from app.main import create_app
from app.promptpay import (
    crc16_ccitt_false,
    generate_promptpay_payload,
    generate_promptpay_qr_png,
)
from app.storage import (
    PrivateStorageAdapter,
    R2StorageAdapter,
    SupabaseStorageAdapter,
    normalize_object_key,
    validate_signed_url_ttl,
)


# ---------------------------------------------------------------------------
# Helpers & In-Memory Fakes
# ---------------------------------------------------------------------------


def make_test_image_bytes(
    *,
    fmt: str = "PNG",
    size: tuple[int, int] = (800, 600),
    mode: str = "RGB",
    color: Any = (240, 240, 240),
    exif_orientation: int | None = None,
    include_gps_exif: bool = False,
) -> bytes:
    img = Image.new(mode, size, color)
    try:
        buf = io.BytesIO()
        save_kwargs: dict[str, Any] = {"format": fmt}
        if fmt == "JPEG" and (exif_orientation or include_gps_exif):
            exif = img.getexif()
            if exif_orientation:
                exif[274] = exif_orientation  # Orientation tag
            if include_gps_exif:
                exif[34853] = {1: "N", 3: "E"}  # GPSInfo tag
                exif[271] = "TestCameraMake"
                exif[306] = "2026:12:11 10:30:00"
            save_kwargs["exif"] = exif.tobytes()
        img.save(buf, **save_kwargs)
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


class FakeNeonDB:
    """In-memory relational double mirroring sql/01_schema.sql & triggers for endpoint tests."""

    def __init__(self) -> None:
        self.users: dict[UUID, dict[str, Any]] = {}
        self.properties: dict[UUID, dict[str, Any]] = {}
        self.contracts: dict[UUID, dict[str, Any]] = {}
        self.parties: dict[UUID, dict[str, Any]] = {}
        self.attachments: dict[UUID, dict[str, Any]] = {}
        self.consents: list[dict[str, Any]] = []
        self.audit_logs: list[dict[str, Any]] = []
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.force_attachment_insert_error: Exception | None = None

    def seed_user(self, email: str, full_name: str = "Test User") -> UUID:
        uid = uuid4()
        self.users[uid] = {
            "id": uid,
            "email": email,
            "full_name": full_name,
            "is_active": True,
        }
        return uid

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeCursor:
        norm = " ".join(sql.split())
        now = datetime.now(timezone.utc)

        if norm.startswith("SELECT 1"):
            return FakeCursor([{"ok": 1}])

        if "FROM users WHERE id = %s" in norm:
            user = self.users.get(params[0])
            return FakeCursor([user] if user else [])

        if "FROM contract_parties WHERE id = %s AND contract_id = %s" in norm:
            party = self.parties.get(params[0])
            if party and party["contract_id"] == params[1]:
                return FakeCursor([party])
            return FakeCursor([])

        if norm.startswith("INSERT INTO properties"):
            pid = uuid4()
            specs = params[8].obj if hasattr(params[8], "obj") else params[8]
            row = {
                "id": pid,
                "owner_id": params[0],
                "property_type": params[1],
                "project_name": params[2],
                "address_line": params[3],
                "subdistrict": params[4],
                "district": params[5],
                "province": params[6],
                "postal_code": params[7],
                "property_specs": specs,
                "created_at": now,
                "updated_at": now,
            }
            self.properties[pid] = row
            return FakeCursor([row])

        if "FROM properties WHERE owner_id = %s AND property_type = %s" in norm:
            rows = [
                p
                for p in self.properties.values()
                if p["owner_id"] == params[0] and p["property_type"] == params[1]
            ]
            return FakeCursor(rows)

        if "FROM properties WHERE owner_id = %s" in norm:
            rows = [p for p in self.properties.values() if p["owner_id"] == params[0]]
            return FakeCursor(rows)

        if "FROM properties WHERE id = %s" in norm:
            prop = self.properties.get(params[0])
            return FakeCursor([prop] if prop else [])

        if norm.startswith("INSERT INTO contracts"):
            cid = uuid4()
            if "document_type" in norm:
                b_terms = params[9].obj if hasattr(params[9], "obj") else params[9]
                util = params[17].obj if hasattr(params[17], "obj") else params[17]
                terms = params[18].obj if hasattr(params[18], "obj") else params[18]
                row = {
                    "id": cid,
                    "contract_code": params[0],
                    "contract_no": params[0],
                    "property_id": params[1],
                    "created_by": params[2],
                    "parent_contract_id": params[3],
                    "document_type": params[4],
                    "language_mode": params[5],
                    "source_booking_id": params[6],
                    "booking_amount": params[7],
                    "booking_expires_at": params[8],
                    "booking_terms": b_terms,
                    "status": "DRAFT",
                    "is_business_operator": params[10],
                    "start_date": params[11],
                    "end_date": params[12],
                    "monthly_rent": params[13],
                    "security_deposit": params[14],
                    "advance_rent": params[15],
                    "payment_due_day": params[16],
                    "utility_rates": util,
                    "terms_snapshot": terms,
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
            else:
                util = params[11].obj if hasattr(params[11], "obj") else params[11]
                terms = params[12].obj if hasattr(params[12], "obj") else params[12]
                row = {
                    "id": cid,
                    "contract_code": params[0],
                    "contract_no": params[0],
                    "property_id": params[1],
                    "created_by": params[2],
                    "parent_contract_id": params[3],
                    "document_type": "LEASE",
                    "language_mode": "TH",
                    "source_booking_id": None,
                    "booking_amount": None,
                    "booking_expires_at": None,
                    "booking_terms": {},
                    "status": "DRAFT",
                    "is_business_operator": params[4],
                    "start_date": params[5],
                    "end_date": params[6],
                    "monthly_rent": params[7],
                    "security_deposit": params[8],
                    "advance_rent": params[9],
                    "payment_due_day": params[10],
                    "utility_rates": util,
                    "terms_snapshot": terms,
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
            self.contracts[cid] = row
            return FakeCursor([row])

        if "FROM contract_payments" in norm:
            return FakeCursor([])

        if "SELECT DISTINCT c.* FROM contracts c" in norm:
            uid = params[0]
            email = (params[2] or "").lower()
            status_filter = params[4] if len(params) > 4 else None
            rows = []
            for c in self.contracts.values():
                has_party = any(
                    p["contract_id"] == c["id"]
                    and (p["user_id"] == uid or p["signer_email"].lower() == email)
                    for p in self.parties.values()
                )
                if c["created_by"] == uid or has_party:
                    if status_filter is None or c["status"] == status_filter:
                        rows.append(c)
            return FakeCursor(rows)

        if norm.startswith("SELECT * FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            if c and len(params) > 1 and c["status"] != params[1]:
                return FakeCursor([])
            return FakeCursor([c] if c else [])

        if norm.startswith("SELECT is_locked FROM contracts WHERE id = %s FOR UPDATE"):
            c = self.contracts.get(params[0])
            return FakeCursor([{"is_locked": c["is_locked"]}] if c else [])

        if norm.startswith("UPDATE contracts SET status = 'PENDING_SIGNATURE'"):
            c = self.contracts[params[0]]
            c["status"] = "PENDING_SIGNATURE"
            c["updated_at"] = now
            return FakeCursor([c])

        if norm.startswith("UPDATE contracts SET status = 'VOID'"):
            c = self.contracts[params[0]]
            c["status"] = "VOID"
            c["identity_purge_after"] = now + timedelta(days=7)
            c["updated_at"] = now
            return FakeCursor([c])

        if norm.startswith("UPDATE contracts SET"):
            cid = params[-1]
            c = self.contracts[cid]
            # Parse SET col = %s clauses
            set_segment = norm.split("SET ", 1)[1].split(" WHERE ", 1)[0]
            parts = [p.strip() for p in set_segment.split(",")]
            val_idx = 0
            for part in parts:
                col = part.split("=")[0].strip()
                if col == "updated_at":
                    c["updated_at"] = now
                else:
                    val = params[val_idx]
                    c[col] = val.obj if hasattr(val, "obj") else val
                    val_idx += 1
            return FakeCursor([c])

        if norm.startswith("INSERT INTO contract_parties"):
            pid = uuid4()
            if "signer_name_en" in norm:
                row = {
                    "id": pid,
                    "contract_id": params[0],
                    "user_id": params[1],
                    "role": params[2],
                    "signing_order": params[3],
                    "signer_name": params[4],
                    "signer_name_en": params[5],
                    "signer_email": params[6],
                    "signer_phone": params[7],
                    "sign_status": "PENDING",
                    "signed_at": None,
                    "verification_method": None,
                    "created_at": now,
                    "updated_at": now,
                }
            else:
                row = {
                    "id": pid,
                    "contract_id": params[0],
                    "user_id": params[1],
                    "role": params[2],
                    "signing_order": params[3],
                    "signer_name": params[4],
                    "signer_name_en": None,
                    "signer_email": params[5],
                    "signer_phone": params[6],
                    "sign_status": "PENDING",
                    "signed_at": None,
                    "verification_method": None,
                    "created_at": now,
                    "updated_at": now,
                }
            self.parties[pid] = row
            return FakeCursor([row])

        if "SELECT DISTINCT role FROM contract_parties WHERE contract_id = %s" in norm:
            roles = {p["role"] for p in self.parties.values() if p["contract_id"] == params[0]}
            return FakeCursor([{"role": r} for r in roles])

        if "SELECT role FROM contract_parties WHERE contract_id = %s" in norm:
            return FakeCursor(
                [{"role": p["role"]} for p in self.parties.values() if p["contract_id"] == params[0]]
            )

        if "SELECT id FROM contract_parties WHERE contract_id = %s AND" in norm:
            cid, uid, email, _ = params
            for p in self.parties.values():
                if p["contract_id"] == cid and (
                    p["user_id"] == uid
                    or (email is not None and p["signer_email"].lower() == email.lower())
                ):
                    return FakeCursor([{"id": p["id"]}])
            return FakeCursor([])

        if "FROM contract_parties WHERE contract_id = %s ORDER BY" in norm:
            rows = [p for p in self.parties.values() if p["contract_id"] == params[0]]
            return FakeCursor(rows)

        if norm.startswith("INSERT INTO pdpa_consents"):
            row = {
                "id": uuid4(),
                "user_id": params[0],
                "contract_id": params[1],
                "purpose": params[2],
                "consent_version": params[3],
                "consented": params[4],
                "consented_at": now,
                "ip_address": params[5],
                "user_agent": params[6],
                "revoked_at": None,
                "created_at": now,
            }
            self.consents.append(row)
            return FakeCursor([row])

        if "FROM pdpa_consents WHERE user_id = %s AND contract_id = %s" in norm:
            matches = [
                c
                for c in self.consents
                if c["user_id"] == params[0]
                and c["contract_id"] == params[1]
                and c["consented"] is True
                and c["revoked_at"] is None
            ]
            return FakeCursor([{"id": matches[0]["id"]}] if matches else [])

        if "SELECT COUNT(*) AS cnt FROM contract_attachments WHERE contract_id = %s" in norm:
            cnt = sum(1 for a in self.attachments.values() if a["contract_id"] == params[0])
            return FakeCursor([{"cnt": cnt}])

        if "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order" in norm:
            orders = [
                a["sort_order"]
                for a in self.attachments.values()
                if a["contract_id"] == params[0] and a["category"] == params[1]
            ]
            return FakeCursor([{"next_order": (max(orders) + 1) if orders else 0}])

        if norm.startswith("INSERT INTO contract_attachments"):
            if self.force_attachment_insert_error is not None:
                err = self.force_attachment_insert_error
                self.force_attachment_insert_error = None
                raise err
            aid = params[0]
            row = {
                "id": aid,
                "contract_id": params[1],
                "uploaded_by": params[2],
                "category": params[3],
                "room_tag": params[4],
                "caption": params[5],
                "sort_order": params[6],
                "processed_storage_key": params[7],
                "mime_type": params[8],
                "file_size_bytes": params[9],
                "has_watermark": params[10],
                "captured_at": params[11],
                "is_purged": False,
                "purged_at": None,
                "created_at": now,
                "updated_at": now,
            }
            self.attachments[aid] = row
            return FakeCursor([row])

        if "SELECT id FROM contract_attachments WHERE contract_id = %s AND id = ANY(%s)" in norm:
            cid, ids = params
            rows = [
                {"id": a["id"]}
                for a in self.attachments.values()
                if a["contract_id"] == cid and a["id"] in ids
            ]
            return FakeCursor(rows)

        if norm.startswith("UPDATE contract_attachments SET sort_order = %s"):
            order, aid, cid = params
            a = self.attachments[aid]
            assert a["contract_id"] == cid
            a["sort_order"] = order
            a["updated_at"] = now
            return FakeCursor([])

        if norm.startswith("DELETE FROM contract_attachments WHERE id = %s AND contract_id = %s"):
            aid, cid = params
            a = self.attachments.get(aid)
            if not a or a["contract_id"] != cid:
                return FakeCursor([])
            del self.attachments[aid]
            return FakeCursor([a])

        if "FROM contract_attachments WHERE contract_id = %s AND id = ANY(%s)" in norm:
            cid, ids = params
            rows = [
                a
                for a in self.attachments.values()
                if a["contract_id"] == cid and a["id"] in ids
            ]
            rows.sort(key=lambda x: (x["category"], x["sort_order"], x["created_at"]))
            return FakeCursor(rows)

        if "FROM contract_attachments WHERE contract_id = %s ORDER BY" in norm:
            rows = [a for a in self.attachments.values() if a["contract_id"] == params[0]]
            rows.sort(key=lambda x: (x["category"], x["sort_order"], x["created_at"]))
            return FakeCursor(rows)

        if norm.startswith("INSERT INTO contract_audit_logs"):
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
            self.audit_logs.append(row)
            return FakeCursor([row])

        if "SELECT COUNT(*) AS cnt FROM contract_audit_logs WHERE contract_id = %s" in norm:
            cnt = sum(1 for log in self.audit_logs if log["contract_id"] == params[0])
            return FakeCursor([{"cnt": cnt}])

        if "FROM contract_audit_logs WHERE contract_id = %s ORDER BY" in norm:
            cid, limit, offset = params
            rows = [log for log in self.audit_logs if log["contract_id"] == cid]
            rows.sort(key=lambda x: (x["created_at"], x["id"]), reverse=True)
            return FakeCursor(rows[offset : offset + limit])

        raise AssertionError(f"Unhandled fake SQL query: {norm}")


# ---------------------------------------------------------------------------
# 1. Config & DB SSL Guardrail Tests
# ---------------------------------------------------------------------------


def test_config_rejects_debug_otp_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEBUG_EXPOSE_OTP", "true")
    monkeypatch.setenv("JWT_SECRET", "a" * 40)
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://lease.example.com")
    with pytest.raises(RuntimeError, match="DEBUG_EXPOSE_OTP"):
        load_settings()


def test_config_rejects_wildcard_cors_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("FRONTEND_ORIGIN", "*")
    with pytest.raises(RuntimeError, match="Wildcard"):
        load_settings()


def test_neon_dsn_enforces_sslmode_require() -> None:
    dsn, kwargs = resolve_neon_dsn("postgresql://u:p@ep-test.neon.tech/neondb")
    assert dsn.startswith("postgresql://")
    assert kwargs["sslmode"] == "require"

    with pytest.raises(ValueError, match="sslmode"):
        resolve_neon_dsn("postgresql://u:p@ep-test.neon.tech/neondb?sslmode=disable")


# ---------------------------------------------------------------------------
# 2. Private Storage Adapter Tests (Supabase & R2)
# ---------------------------------------------------------------------------


def test_supabase_storage_adapter_private_operations() -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        assert "/object/public/" not in str(request.url)
        assert request.headers["authorization"] == "Bearer svc-key-123"
        assert request.headers["apikey"] == "svc-key-123"

        if request.method == "POST" and "/object/sign/" in request.url.path:
            return httpx.Response(
                200,
                json={"signedURL": "/object/sign/lease-private/contracts/c1/a.jpg?token=abc"},
            )
        if request.method == "POST" and "/object/" in request.url.path:
            return httpx.Response(200, json={"Key": "lease-private/contracts/c1/a.jpg"})
        if request.method == "GET" and "/object/authenticated/" in request.url.path:
            return httpx.Response(200, content=b"private-bytes")
        if request.method == "DELETE" and request.url.path.endswith("/object/lease-private"):
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = SupabaseStorageAdapter(
        supabase_url="https://proj.supabase.co",
        service_role_key="svc-key-123",
        bucket="lease-private",
        client=client,
    )

    key = adapter.upload_bytes("contracts/c1/a.jpg", b"private-bytes", content_type="image/jpeg")
    assert key == "contracts/c1/a.jpg"
    assert adapter.download_bytes(key) == b"private-bytes"
    signed = adapter.create_signed_url(key, expires_in=600)
    assert signed == "https://proj.supabase.co/storage/v1/object/sign/lease-private/contracts/c1/a.jpg?token=abc"
    assert "/object/public/" not in signed
    adapter.delete_object(key)

    with pytest.raises(ValueError):
        adapter.create_signed_url(key, expires_in=601)
    with pytest.raises(ValueError):
        normalize_object_key("../escape.jpg")


def test_r2_storage_adapter_private_operations() -> None:
    class FakeBody:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self.closed = False

        def read(self) -> bytes:
            return self._data

        def close(self) -> None:
            self.closed = True

    class FakeS3:
        def __init__(self) -> None:
            self.store: dict[str, bytes] = {}
            self.last_put_kwargs: dict[str, Any] = {}

        def put_object(self, **kwargs: Any) -> dict[str, Any]:
            assert "ACL" not in kwargs
            self.last_put_kwargs = kwargs
            self.store[kwargs["Key"]] = kwargs["Body"]
            return {}

        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {"Body": FakeBody(self.store[kwargs["Key"]])}

        def delete_object(self, **kwargs: Any) -> dict[str, Any]:
            self.store.pop(kwargs["Key"], None)
            return {}

        def generate_presigned_url(self, ClientMethod: str, Params: dict[str, Any], ExpiresIn: int) -> str:
            assert ClientMethod == "get_object"
            assert ExpiresIn == 600
            assert Params["ResponseCacheControl"] == "no-store, private"
            return f"https://acct.r2.cloudflarestorage.com/{Params['Bucket']}/{Params['Key']}?X-Amz-Signature=deadbeef"

    fake_s3 = FakeS3()
    adapter = R2StorageAdapter(
        endpoint_url="https://acct.r2.cloudflarestorage.com",
        access_key_id="ak",
        secret_access_key="sk",
        bucket="lease-private",
        s3_client=fake_s3,
    )

    key = adapter.upload_bytes("contracts/c2/doc.jpg", b"r2-data", content_type="image/jpeg")
    assert fake_s3.last_put_kwargs["CacheControl"] == "no-store, private"
    assert adapter.download_bytes(key) == b"r2-data"
    signed = adapter.create_signed_url(key, expires_in=600)
    assert "X-Amz-Signature=" in signed
    adapter.delete_object(key)
    assert key not in fake_s3.store


# ---------------------------------------------------------------------------
# 3. Synchronous Image Processor & Watermark Tests
# ---------------------------------------------------------------------------


def test_validate_magic_bytes_accepts_valid_and_heif_ftyp_and_rejects_bad() -> None:
    png_bytes = make_test_image_bytes(fmt="PNG", size=(100, 100))
    jpg_bytes = make_test_image_bytes(fmt="JPEG", size=(100, 100))
    webp_bytes = make_test_image_bytes(fmt="WEBP", size=(100, 100))

    assert validate_magic_bytes(png_bytes) == "image/png"
    assert validate_magic_bytes(jpg_bytes) == "image/jpeg"
    assert validate_magic_bytes(webp_bytes) == "image/webp"

    # Synthetic ISO BMFF ftyp HEIC header fallback
    heic_header = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heicmif1" + b"\x00" * 64
    assert validate_magic_bytes(heic_header) == "image/heic"

    # Spoofed text file pretending to be image
    with pytest.raises(ImageValidationError) as exc_info:
        validate_magic_bytes(b"<html><script>alert(1)</script></html>")
    assert exc_info.value.error_code == "UNSUPPORTED_IMAGE_TYPE"

    # Exceeds 10 MB
    with pytest.raises(ImageValidationError) as exc_size:
        validate_magic_bytes(b"x" * (MAX_UPLOAD_BYTES + 1))
    assert exc_size.value.status_code == 413
    assert exc_size.value.error_code == "FILE_TOO_LARGE"


def test_process_image_identity_watermark_exif_strip_alpha_flatten_and_resize() -> None:
    assert Image.MAX_IMAGE_PIXELS == 45_000_000

    # Transparent oversized PNG (2400x1200) -> should flatten alpha onto white & resize to 1600x800
    raw_png = make_test_image_bytes(
        fmt="PNG",
        size=(2400, 1200),
        mode="RGBA",
        color=(0, 0, 0, 0),  # fully transparent
    )
    result = process_image(
        raw_png,
        category="IDENTITY_OWNERSHIP",
        contract_code="LC-20261211-TEST01",
    )
    assert isinstance(result, ProcessedImageResult)
    assert result.mime_type == "image/jpeg"
    assert result.has_watermark is True
    assert result.width == MAX_LONG_EDGE_PX
    assert result.height == 800
    assert result.file_size_bytes == len(result.data)

    # Verify decoded output has white background + diagonal red-tinted watermark pixels & no EXIF
    with Image.open(io.BytesIO(result.data)) as out:
        assert out.format == "JPEG"
        assert out.mode == "RGB"
        assert len(out.getexif()) == 0
        assert "exif" not in out.info
        # Watermark must visibly alter pixels compared to pure white canvas
        extrema = out.getextrema()
        assert any(lo < 220 for (lo, _hi) in extrema), "Expected visible 35° diagonal watermark pixels"


def test_process_image_checkin_timestamp_bar_and_exif_orientation_and_gps_strip() -> None:
    # JPEG with EXIF Orientation=6 (rotate 90° CW: 600x400 -> 400x600) + GPS metadata
    raw_jpg = make_test_image_bytes(
        fmt="JPEG",
        size=(600, 400),
        mode="RGB",
        color=(250, 250, 250),
        exif_orientation=6,
        include_gps_exif=True,
    )
    result = process_image(
        raw_jpg,
        category="CHECKIN_CONDITION",
        contract_code="LC-20261211-COND02",
        now=datetime(2026, 12, 11, 8, 30, tzinfo=timezone.utc),
    )
    assert result.mime_type == "image/jpeg"
    assert result.has_watermark is True
    # Transposed dimensions
    assert (result.width, result.height) == (400, 600)
    assert result.captured_at is not None

    with Image.open(io.BytesIO(result.data)) as out:
        assert len(out.getexif()) == 0
        assert "exif" not in out.info
        # Bottom-right corner should contain dark translucent timestamp bar
        crop = out.crop((out.width - 120, out.height - 40, out.width - 15, out.height - 12))
        gray = ImageOps.grayscale(crop)
        pixels = list(gray.tobytes())
        avg_luma = sum(pixels) / len(pixels)
        assert avg_luma < 180, f"Expected dark bottom-right timestamp bar, got avg_luma={avg_luma}"

    # Verify INVENTORY category also produces timestamp watermark
    inv_result = process_image(
        raw_jpg,
        category="INVENTORY",
        contract_code="LC-20261211-INV03",
        now=datetime(2026, 12, 11, 8, 30, tzinfo=timezone.utc),
    )
    assert inv_result.mime_type == "image/jpeg"
    assert inv_result.has_watermark is True


# ---------------------------------------------------------------------------
# 4. FastAPI Endpoints, CORS, Exception Handlers & IDOR Tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_context(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://app.lease.local")
    monkeypatch.setenv("JWT_SECRET", "test-jwt-secret-key-at-least-32-chars-long")
    get_settings.cache_clear()

    db = FakeNeonDB()
    storage = InMemoryPrivateStorage()
    test_app = create_app()

    def override_db():
        yield db

    test_app.dependency_overrides[get_db_conn] = override_db
    from app.storage import get_storage_adapter

    test_app.dependency_overrides[get_storage_adapter] = lambda: storage

    client = TestClient(test_app, raise_server_exceptions=False)
    yield client, db, storage, test_app
    get_settings.cache_clear()


def test_health_docs_and_cors(api_context, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _db, _storage, _app = api_context

    monkeypatch.setattr("app.main.check_db_health", lambda: True)
    r = client.get("/health", headers={"Origin": "https://app.lease.local"})
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["database"] == "connected"
    assert r.headers.get("access-control-allow-origin") == "https://app.lease.local"
    assert r.headers.get("access-control-allow-credentials") == "true"

    docs = client.get("/docs")
    assert docs.status_code == 200

    monkeypatch.setattr("app.main.check_db_health", lambda: False)
    r_down = client.get("/health")
    assert r_down.status_code == 503


def test_global_postgres_exception_handlers(api_context) -> None:
    client, _db, _storage, test_app = api_context

    class DummyDiag:
        def __init__(self, *, message_hint: str | None = None, constraint_name: str | None = None) -> None:
            self.message_hint = message_hint
            self.constraint_name = constraint_name

    class FakeCheckViolation(psycopg.errors.CheckViolation):
        def __init__(self, msg: str, constraint_name: str) -> None:
            super().__init__(msg)
            self._fake_diag = DummyDiag(constraint_name=constraint_name)

        @property
        def diag(self):  # type: ignore[override]
            return self._fake_diag

    @test_app.get("/_test/p0001")
    def _raise_p0001():
        err = psycopg.errors.RaiseException("locked")
        err.sqlstate = "P0001"
        raise err

    @test_app.get("/_test/p0002")
    def _raise_p0002():
        err = psycopg.errors.RaiseException("limit reached")
        err.sqlstate = "P0002"
        raise err

    @test_app.get("/_test/ocpb")
    def _raise_ocpb():
        raise FakeCheckViolation("ocpb", "chk_ocpb_deposit_limit")

    @test_app.get("/_test/dates")
    def _raise_dates():
        raise FakeCheckViolation("dates", "chk_valid_lease_dates")

    r1 = client.get("/_test/p0001")
    assert r1.status_code == 403
    assert r1.json()["error_code"] == "CONTRACT_LOCKED"

    r2 = client.get("/_test/p0002")
    assert r2.status_code == 422
    assert r2.json()["error_code"] == "ATTACHMENT_LIMIT_REACHED"

    r3 = client.get("/_test/ocpb")
    assert r3.status_code == 422
    assert r3.json()["error_code"] == "OCPB_DEPOSIT_EXCEEDED"

    r4 = client.get("/_test/dates")
    assert r4.status_code == 422
    assert r4.json()["error_code"] == "INVALID_LEASE_DATES"


def test_full_phase2_contract_lifecycle_attachments_orphan_cleanup_and_idor(api_context) -> None:
    client, db, storage, _app = api_context

    landlord_id = db.seed_user("landlord@example.com", "Somchai Landlord")
    stranger_id = db.seed_user("stranger@example.com", "Random Outsider")

    landlord_headers = {
        "Authorization": f"Bearer {create_user_access_token(user_id=landlord_id, email='landlord@example.com')}"
    }
    stranger_headers = {
        "Authorization": f"Bearer {create_user_access_token(user_id=stranger_id, email='stranger@example.com')}"
    }

    # 1. Create & list property
    prop_res = client.post(
        "/api/v1/properties",
        headers=landlord_headers,
        json={
            "property_type": "CONDO",
            "project_name": "Rhythm Asoke",
            "address_line": "123 Asoke Rd",
            "province": "Bangkok",
            "property_specs": {"building": "A", "floor": 12, "unit_number": "1205", "area_sqm": 35.5},
        },
    )
    assert prop_res.status_code == 201
    property_id = prop_res.json()["id"]

    list_props = client.get("/api/v1/properties", headers=landlord_headers)
    assert list_props.status_code == 200
    assert list_props.json()["total"] == 1
    assert client.get("/api/v1/properties", headers=stranger_headers).json()["total"] == 0

    # 2. Create contract — test OCPB 3x & date validations first
    bad_ocpb = client.post(
        "/api/v1/contracts",
        headers=landlord_headers,
        json={
            "property_id": property_id,
            "is_business_operator": True,
            "start_date": "2026-12-15",
            "end_date": "2027-12-15",
            "monthly_rent": "10000.00",
            "security_deposit": "25000.00",
            "advance_rent": "10000.00",
        },
    )
    assert bad_ocpb.status_code == 422
    assert bad_ocpb.json()["error_code"] == "OCPB_DEPOSIT_EXCEEDED"

    bad_dates = client.post(
        "/api/v1/contracts",
        headers=landlord_headers,
        json={
            "property_id": property_id,
            "start_date": "2027-12-15",
            "end_date": "2026-12-15",
            "monthly_rent": "10000.00",
        },
    )
    assert bad_dates.status_code == 422
    assert bad_dates.json()["error_code"] == "INVALID_LEASE_DATES"

    # Valid contract creation
    c_res = client.post(
        "/api/v1/contracts",
        headers=landlord_headers,
        json={
            "property_id": property_id,
            "is_business_operator": True,
            "start_date": "2026-12-15",
            "end_date": "2027-12-15",
            "monthly_rent": "15000.00",
            "security_deposit": "30000.00",
            "advance_rent": "15000.00",
        },
    )
    assert c_res.status_code == 201
    contract_id = c_res.json()["id"]

    # IDOR check: stranger cannot view or edit landlord's contract
    assert client.get(f"/api/v1/contracts/{contract_id}", headers=stranger_headers).status_code == 403
    assert client.patch(
        f"/api/v1/contracts/{contract_id}",
        headers=stranger_headers,
        json={"payment_due_day": 10},
    ).status_code == 403

    # Update contract
    patch_res = client.patch(
        f"/api/v1/contracts/{contract_id}",
        headers=landlord_headers,
        json={"payment_due_day": 1},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["payment_due_day"] == 1

    # Add parties (LANDLORD + TENANT)
    p1 = client.post(
        f"/api/v1/contracts/{contract_id}/parties",
        headers=landlord_headers,
        json={
            "role": "LANDLORD",
            "signing_order": 1,
            "signer_name": "Somchai Landlord",
            "signer_email": "landlord@example.com",
        },
    )
    assert p1.status_code == 201
    p2 = client.post(
        f"/api/v1/contracts/{contract_id}/parties",
        headers=landlord_headers,
        json={
            "role": "TENANT",
            "signing_order": 2,
            "signer_name": "Suda Tenant",
            "signer_email": "tenant@example.com",
        },
    )
    assert p2.status_code == 201
    tenant_party_id = UUID(p2.json()["id"])

    # Guest signer token can read scoped contract, cannot edit or access other endpoints
    guest_token = create_guest_signer_token(
        contract_id=UUID(contract_id),
        party_id=tenant_party_id,
        signer_email="tenant@example.com",
    )
    guest_headers = {"Authorization": f"Bearer {guest_token}"}
    assert client.get(f"/api/v1/contracts/{contract_id}", headers=guest_headers).status_code == 200
    assert client.get("/api/v1/properties", headers=guest_headers).status_code == 403
    assert client.patch(
        f"/api/v1/contracts/{contract_id}",
        headers=guest_headers,
        json={"payment_due_day": 2},
    ).status_code == 403

    # 3. Attachments: IDENTITY_OWNERSHIP requires PDPA consent first
    sample_png = make_test_image_bytes(fmt="PNG", size=(500, 350))
    no_consent_res = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=landlord_headers,
        data={"category": "IDENTITY_OWNERSHIP", "caption": "ID Card"},
        files={"file": ("id.png", sample_png, "image/png")},
    )
    assert no_consent_res.status_code == 422
    assert no_consent_res.json()["error_code"] == "PDPA_CONSENT_REQUIRED"

    # Record PDPA consent
    consent_res = client.post(
        f"/api/v1/contracts/{contract_id}/consents",
        headers=landlord_headers,
        json={"purpose": "IDENTITY_DOCUMENT_PROCESSING", "consent_version": "v1.0", "consented": True},
    )
    assert consent_res.status_code == 201

    # Upload IDENTITY_OWNERSHIP & CHECKIN_CONDITION
    att1_res = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=landlord_headers,
        data={"category": "IDENTITY_OWNERSHIP", "caption": "ID Card"},
        files={"file": ("id.png", sample_png, "image/png")},
    )
    assert att1_res.status_code == 201
    att1_id = att1_res.json()["id"]
    assert att1_res.json()["has_watermark"] is True
    assert att1_res.json()["mime_type"] == "image/jpeg"

    att2_res = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=landlord_headers,
        data={"category": "CHECKIN_CONDITION", "room_tag": "ELECTRIC_METER", "caption": "Electric Meter"},
        files={"file": ("meter.png", sample_png, "image/png")},
    )
    assert att2_res.status_code == 201
    att2_id = att2_res.json()["id"]
    assert len(storage.objects) == 2

    # Simulate DB Trigger P0002 during INSERT -> verify orphan file is immediately deleted from Private Storage!
    trigger_err = psycopg.errors.RaiseException("max 50 reached")
    trigger_err.sqlstate = "P0002"
    db.force_attachment_insert_error = trigger_err
    fail_upload = client.post(
        f"/api/v1/contracts/{contract_id}/attachments",
        headers=landlord_headers,
        data={"category": "INVENTORY", "caption": "Sofa"},
        files={"file": ("sofa.png", sample_png, "image/png")},
    )
    assert fail_upload.status_code == 422
    assert fail_upload.json()["error_code"] == "ATTACHMENT_LIMIT_REACHED"
    assert len(storage.objects) == 2, "Orphan storage object must be deleted immediately on DB error"
    assert len(storage.deleted_keys) == 1

    # Reorder attachments
    reorder_res = client.patch(
        f"/api/v1/contracts/{contract_id}/attachments/reorder",
        headers=landlord_headers,
        json={
            "items": [
                {"attachment_id": att2_id, "sort_order": 0},
                {"attachment_id": att1_id, "sort_order": 1},
            ]
        },
    )
    assert reorder_res.status_code == 200

    # Batch Signed URLs (including one purged attachment -> url: null, and Cache-Control: no-store, private)
    db.attachments[UUID(att1_id)]["is_purged"] = True
    signed_res = client.post(
        f"/api/v1/contracts/{contract_id}/attachments/signed-urls",
        headers=guest_headers,
        json={},
    )
    assert signed_res.status_code == 200
    assert signed_res.headers["cache-control"] == "no-store, private"
    signed_map = {item["attachment_id"]: item for item in signed_res.json()["items"]}
    assert signed_map[att1_id]["is_purged"] is True
    assert signed_map[att1_id]["url"] is None
    assert signed_map[att2_id]["is_purged"] is False
    assert signed_map[att2_id]["url"].startswith("https://")
    assert signed_map[att2_id]["expires_in"] == 600

    # Delete attachment
    del_res = client.delete(
        f"/api/v1/contracts/{contract_id}/attachments/{att2_id}",
        headers=landlord_headers,
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True

    # Submit contract
    submit_res = client.post(
        f"/api/v1/contracts/{contract_id}/submit",
        headers=landlord_headers,
    )
    assert submit_res.status_code == 200
    assert submit_res.json()["status"] == "PENDING_SIGNATURE"

    # Void contract -> sets identity_purge_after = NOW() + 7 days
    void_res = client.post(
        f"/api/v1/contracts/{contract_id}/void",
        headers=landlord_headers,
        json={"reason": "Tenant cancelled before move-in"},
    )
    assert void_res.status_code == 200
    assert void_res.json()["status"] == "VOID"
    assert void_res.json()["identity_purge_after"] is not None

    # Audit logs
    audit_res = client.get(
        f"/api/v1/contracts/{contract_id}/audit-logs",
        headers=landlord_headers,
    )
    assert audit_res.status_code == 200
    events = {item["event_type"] for item in audit_res.json()["items"]}
    assert {
        "CONTRACT_CREATED",
        "CONTRACT_UPDATED",
        "PARTY_ADDED",
        "PDPA_CONSENT_RECORDED",
        "ATTACHMENT_UPLOADED",
        "ATTACHMENTS_REORDERED",
        "ATTACHMENT_DELETED",
        "CONTRACT_SUBMITTED",
        "CONTRACT_VOIDED",
    }.issubset(events)


# ---------------------------------------------------------------------------
# 5. Phase 2 Unified Tests: PromptPay EMVCo, PAYMENT_SLIP Watermark,
#    Booking Payments, Expire Unlock & Convert-to-Lease
# ---------------------------------------------------------------------------


def test_promptpay_emvco_payload_and_qr_png() -> None:
    # Exact verification case from Phase 2 gate: mobile 0812345678 + 5,000.00 THB
    payload = generate_promptpay_payload("0812345678", Decimal("5000.00"))
    assert len(payload) == 85
    assert payload.startswith("00020101021229370016A00000067701011101130066812345678530376454075000.005802TH6304")
    assert payload[-4:] == crc16_ccitt_false(payload[:-4])

    # Static QR (no amount -> Tag 01 = '11' and no Tag 54)
    static_payload = generate_promptpay_payload("081-234-5678", None)
    assert static_payload.startswith("000201010211")
    assert "540" not in static_payload
    assert static_payload[-4:] == crc16_ccitt_false(static_payload[:-4])

    # 13-digit National ID / Juristic Tax ID (subtag '02')
    tax_payload = generate_promptpay_payload("0-1055-60012-34-5", Decimal("12000.50"))
    assert "29370016A00000067701011102130105560012345" in tax_payload
    assert "540812000.50" in tax_payload
    assert tax_payload[-4:] == crc16_ccitt_false(tax_payload[:-4])

    # PNG bytes generated via qrcode purely in RAM
    png_bytes = generate_promptpay_qr_png("0812345678", Decimal("5000.00"))
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png_bytes)) as qr_img:
        assert qr_img.format == "PNG"
        assert qr_img.width > 100 and qr_img.height > 100


def test_process_image_payment_slip_dark_blue_watermark() -> None:
    raw_slip = make_test_image_bytes(
        fmt="JPEG",
        size=(2000, 1000),
        mode="RGB",
        color=(248, 248, 248),
        include_gps_exif=True,
    )
    res = process_image(
        raw_slip,
        category="PAYMENT_SLIP",
        contract_code="BK-2026-A1B2C3",
        now=datetime(2026, 12, 11, 11, 30, tzinfo=timezone.utc),
    )
    assert res.mime_type == "image/jpeg"
    assert res.has_watermark is True
    assert res.width == MAX_LONG_EDGE_PX
    assert res.height == 800

    with Image.open(io.BytesIO(res.data)) as out:
        assert len(out.getexif()) == 0
        assert "exif" not in out.info
        # Bottom-right corner should contain translucent dark-blue bar (blue channel > red & green)
        crop = out.crop((out.width - 260, out.height - 55, out.width - 25, out.height - 20))
        raw = crop.tobytes()
        n_px = len(raw) // 3
        avg_r = sum(raw[0::3]) / n_px
        avg_g = sum(raw[1::3]) / n_px
        avg_b = sum(raw[2::3]) / n_px
        assert avg_b > avg_r + 15, f"Expected dark-blue slip bar (B > R), got RGB=({avg_r:.1f}, {avg_g:.1f}, {avg_b:.1f})"
        assert avg_b > avg_g + 10, f"Expected dark-blue slip bar (B > G), got RGB=({avg_r:.1f}, {avg_g:.1f}, {avg_b:.1f})"


def test_global_unique_violation_property_already_booked(api_context) -> None:
    client, _db, _storage, test_app = api_context

    class DummyDiag:
        constraint_name = "idx_unique_active_booking_per_property"

    class FakeUniqueViolation(psycopg.errors.UniqueViolation):
        @property
        def diag(self):  # type: ignore[override]
            return DummyDiag()

    @test_app.get("/_test/double-book")
    def _raise_double_book():
        raise FakeUniqueViolation("duplicate active booking")

    res = client.get("/_test/double-book")
    assert res.status_code == 409
    assert res.json()["error_code"] == "PROPERTY_ALREADY_BOOKED"


def test_phase2_booking_payments_expire_unlock_and_convert_to_lease(integration_ctx) -> None:
    client = integration_ctx["client"]
    db = integration_ctx["db"]

    owner = db.execute(
        "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
        ("owner-p2@example.com", "นายสมชาย ผู้ให้เช่า"),
    ).fetchone()
    agent = db.execute(
        "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
        ("agent-p2@example.com", "นางสาวเอเจนต์ นายหน้า"),
    ).fetchone()
    tenant = db.execute(
        "INSERT INTO users (email, full_name) VALUES (%s, %s) RETURNING *",
        ("tenant-p2@example.com", "นายผู้เช่า จองห้อง"),
    ).fetchone()
    db.commit()

    owner_headers = {"Authorization": f"Bearer {create_user_access_token(user_id=owner['id'], email=owner['email'])}"}
    agent_headers = {"Authorization": f"Bearer {create_user_access_token(user_id=agent['id'], email=agent['email'])}"}
    tenant_headers = {"Authorization": f"Bearer {create_user_access_token(user_id=tenant['id'], email=tenant['email'])}"}

    # 1. Create Condo property
    prop_id = client.post(
        "/api/v1/properties",
        headers=owner_headers,
        json={
            "property_type": "CONDO",
            "project_name": "Ideo Q Sukhumvit",
            "address_line": "88 Sukhumvit Rd",
            "province": "Bangkok",
            "property_specs": {"building": "A", "floor": 10, "unit_number": "1001", "area_sqm": 34.0},
        },
    ).json()["id"]

    # 2. Create BOOKING #1 (BK-YYYY-XXXXXX, TH_EN)
    b1_res = client.post(
        "/api/v1/contracts",
        headers=owner_headers,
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
    assert b1_res.status_code == 201, b1_res.text
    b1 = b1_res.json()
    assert b1["contract_code"].startswith("BK-")
    assert len(b1["contract_code"].split("-")[1]) == 4
    b1_id = b1["id"]

    # Filter contracts by document_type & status
    filtered = client.get("/api/v1/contracts?document_type=BOOKING&status=DRAFT", headers=owner_headers)
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1

    # 3. Add parties including signer_name_en + AGENT
    p_landlord = client.post(
        f"/api/v1/contracts/{b1_id}/parties",
        headers=owner_headers,
        json={
            "user_id": str(owner["id"]),
            "role": "LANDLORD",
            "signing_order": 2,
            "signer_name": "นายสมชาย ผู้ให้เช่า",
            "signer_name_en": "Mr. Somchai Landlord",
            "signer_email": owner["email"],
        },
    )
    assert p_landlord.status_code == 201
    assert p_landlord.json()["signer_name_en"] == "Mr. Somchai Landlord"

    p_tenant = client.post(
        f"/api/v1/contracts/{b1_id}/parties",
        headers=owner_headers,
        json={
            "user_id": str(tenant["id"]),
            "role": "TENANT",
            "signing_order": 1,
            "signer_name": "นายผู้เช่า จองห้อง",
            "signer_name_en": "Mr. Tenant Booker",
            "signer_email": tenant["email"],
        },
    )
    assert p_tenant.status_code == 201
    assert p_tenant.json()["signer_name_en"] == "Mr. Tenant Booker"

    # Submitting BOOKING without contract_payments MUST fail 422 BOOKING_PAYMENT_REQUIRED
    no_pay_sub = client.post(f"/api/v1/contracts/{b1_id}/submit", headers=owner_headers)
    assert no_pay_sub.status_code == 422
    assert no_pay_sub.json()["error_code"] == "BOOKING_PAYMENT_REQUIRED"

    # Create booking payment then submit -> succeeds
    p1_pay = client.post(
        f"/api/v1/contracts/{b1_id}/payments",
        headers=owner_headers,
        json={"purpose": "BOOKING_FEE", "amount": "5000.00", "promptpay_target": "0812345678"},
    )
    assert p1_pay.status_code == 201
    sub1 = client.post(f"/api/v1/contracts/{b1_id}/submit", headers=owner_headers)
    assert sub1.status_code == 200
    assert sub1.json()["status"] == "PENDING_SIGNATURE"

    # 4. Create BOOKING #2 on same property -> submit MUST fail 409 PROPERTY_ALREADY_BOOKED
    b2_id = client.post(
        "/api/v1/contracts",
        headers=owner_headers,
        json={
            "property_id": prop_id,
            "document_type": "BOOKING",
            "language_mode": "TH_EN",
            "booking_amount": "5000.00",
            "monthly_rent": "15000.00",
            "is_business_operator": True,
        },
    ).json()["id"]
    for party_body in (
        {
            "user_id": str(owner["id"]),
            "role": "LANDLORD",
            "signing_order": 2,
            "signer_name": "นายสมชาย",
            "signer_name_en": "Mr. Somchai",
            "signer_email": owner["email"],
        },
        {
            "user_id": str(agent["id"]),
            "role": "AGENT",
            "signing_order": 3,
            "signer_name": "นางสาวเอเจนต์",
            "signer_name_en": "Ms. Agent",
            "signer_email": agent["email"],
        },
        {
            "user_id": str(tenant["id"]),
            "role": "TENANT",
            "signing_order": 1,
            "signer_name": "นายผู้เช่า",
            "signer_name_en": "Mr. Tenant",
            "signer_email": tenant["email"],
        },
    ):
        assert client.post(f"/api/v1/contracts/{b2_id}/parties", headers=owner_headers, json=party_body).status_code == 201
    pay2_id = client.post(
        f"/api/v1/contracts/{b2_id}/payments",
        headers=owner_headers,
        json={
            "purpose": "BOOKING_FEE",
            "amount": "5000.00",
            "promptpay_target": "0812345678",
            "bank_account_info": {"bank_name": "SCB", "account_no": "123-4-56789-0"},
        },
    ).json()["id"]

    blocked_sub = client.post(f"/api/v1/contracts/{b2_id}/submit", headers=owner_headers)
    assert blocked_sub.status_code == 409
    assert blocked_sub.json()["error_code"] == "PROPERTY_ALREADY_BOOKED"

    # 5. Expire/Forfeit BOOKING #1 -> unlocks property -> BOOKING #2 can now be submitted!
    exp_res = client.post(
        f"/api/v1/contracts/{b1_id}/expire",
        headers=owner_headers,
        json={"forfeit": True, "reason": "Customer no-show past deadline"},
    )
    assert exp_res.status_code == 200, exp_res.text
    assert exp_res.json()["status"] == "FORFEITED"

    sub2 = client.post(f"/api/v1/contracts/{b2_id}/submit", headers=owner_headers)
    assert sub2.status_code == 200, sub2.text
    assert sub2.json()["status"] == "PENDING_SIGNATURE"

    # 6. Fetch PromptPay QR via /qr -> verify payload & qr_image_base64 & Cache-Control
    qr_res = client.get(f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/qr", headers=tenant_headers)
    assert qr_res.status_code == 200, qr_res.text
    assert qr_res.headers.get("cache-control") == "no-store, private"
    qr_data = qr_res.json()
    assert qr_data["payload"] == generate_promptpay_payload("0812345678", Decimal("5000.00"))
    assert qr_data["qr_image_base64"].startswith("data:image/png;base64,")

    # 7. Upload slip -> SLIP_UPLOADED -> Signed URL via /slip/signed-url
    slip_img = make_test_image_bytes(fmt="JPEG", size=(800, 1200), include_gps_exif=True)
    slip_res = client.post(
        f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/slip",
        headers=tenant_headers,
        data={"transfer_ref_no": "TXN-2026-999"},
        files={"file": ("slip.jpg", slip_img, "image/jpeg")},
    )
    assert slip_res.status_code == 200, slip_res.text
    assert slip_res.json()["payment_status"] == "SLIP_UPLOADED"

    slip_url_res = client.get(
        f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/slip/signed-url",
        headers=agent_headers,
    )
    assert slip_url_res.status_code == 200, slip_url_res.text
    assert slip_url_res.headers.get("cache-control") == "no-store, private"
    assert slip_url_res.json()["expires_in"] == 600
    assert slip_url_res.json()["url"].startswith("https://")

    # 8. Verify slip: TENANT denied 403; AGENT allowed to REJECT then VERIFY
    tenant_verify = client.post(
        f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/verify",
        headers=tenant_headers,
        json={"status": "VERIFIED"},
    )
    assert tenant_verify.status_code == 403

    agent_reject = client.post(
        f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/verify",
        headers=agent_headers,
        json={"status": "REJECTED", "rejection_reason": "ยอดโอนไม่ชัด"},
    )
    assert agent_reject.status_code == 200
    assert agent_reject.json()["payment_status"] == "REJECTED"

    # Re-upload & VERIFY by AGENT
    assert client.post(
        f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/slip",
        headers=tenant_headers,
        data={"transfer_ref_no": "TXN-2026-1000"},
        files={"file": ("slip2.jpg", slip_img, "image/jpeg")},
    ).status_code == 200

    agent_verify = client.post(
        f"/api/v1/contracts/{b2_id}/payments/{pay2_id}/verify",
        headers=agent_headers,
        json={"status": "VERIFIED"},
    )
    assert agent_verify.status_code == 200, agent_verify.text
    assert agent_verify.json()["payment_status"] == "VERIFIED"

    # 9. Convert-to-Lease from VERIFIED booking: OCPB 3-month cap enforced first
    bad_ocpb_conv = client.post(
        f"/api/v1/contracts/{b2_id}/convert-to-lease",
        headers=owner_headers,
        json={
            "start_date": "2027-01-01",
            "end_date": "2027-12-31",
            "security_deposit": "40000.00",
            "advance_rent": "15000.00",  # 55,000 > 3 * 15,000 (45,000)
            "is_business_operator": True,
        },
    )
    assert bad_ocpb_conv.status_code == 422
    assert bad_ocpb_conv.json()["error_code"] == "OCPB_DEPOSIT_EXCEEDED"

    # Valid conversion: creates RC-YYYY-XXXXXX lease, copies parties + signer_name_en,
    # records terms_snapshot.booking_deduction, and transitions source booking to ENDED
    conv_res = client.post(
        f"/api/v1/contracts/{b2_id}/convert-to-lease",
        headers=owner_headers,
        json={
            "start_date": "2027-01-01",
            "end_date": "2027-12-31",
            "security_deposit": "30000.00",
            "advance_rent": "15000.00",
            "utility_rates": {"water_per_unit": 18, "electric_per_unit": 7},
            "is_business_operator": True,
        },
    )
    assert conv_res.status_code == 201, conv_res.text
    conv_body = conv_res.json()
    assert conv_body["source_booking_status"] == "ENDED"
    assert Decimal(str(conv_body["verified_booking_amount"])) == Decimal("5000.00")
    assert Decimal(str(conv_body["gross_movein_amount"])) == Decimal("45000.00")
    assert Decimal(str(conv_body["net_movein_payable"])) == Decimal("40000.00")

    lease = conv_body["lease"]
    assert lease["contract_code"].startswith("RC-")
    assert len(lease["contract_code"].split("-")[1]) == 4
    assert lease["document_type"] == "LEASE"
    assert lease["language_mode"] == "TH_EN"
    assert lease["source_booking_id"] == b2_id
    assert len(lease["parties"]) == 3
    assert all(p["sign_status"] == "PENDING" for p in lease["parties"])
    assert any(p["signer_name_en"] == "Mr. Somchai" for p in lease["parties"])
    deduction = lease["terms_snapshot"]["booking_deduction"]
    assert deduction["booking_amount"] == "5000.00"
    assert deduction["net_movein_payable"] == "40000.00"
