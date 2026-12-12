"""FastAPI application for lease-contract-platform (Lightweight Single-Container Edition).

Scope:
- Single FastAPI Container on Render Free (512 MB RAM, --workers 1), Same-Origin PWA at /
- Global PostgreSQL exception handlers (P0001, P0002, P0003, P0004, OCPB, lease dates, double-booking)
- User JWT (PBKDF2-HMAC) & 7-day Scoped Signing Link (scope=SIGN_PARTY) + IDOR guards
- Properties, Contracts (BOOKING & LEASE, TH/EN/TH_EN), Parties, Submit, Void, Expire,
  PromptPay EMVCo QR & Slips, Convert-to-Lease, PDPA Consents, Synchronous In-Memory Image
  Upload & Watermarking, Reorder, Delete, Batch Signed URLs (no-store, private), Manual PDPA
  Identity Purge, and Audit Logs.
- Direct Atomic E-Signature (Scoped Signing Link — No OTP, No Email/Resend, No Redis/Celery)
  and Low-RAM Background PDF Generation (asyncio.Semaphore(1) + pg_try_advisory_lock +
  fpdf2/uharfbuzz/PyMuPDF + TemporaryDirectory + gc.collect()).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import gc
import io
import logging
import mimetypes
import secrets
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from psycopg.types.json import Jsonb

from app.auth import (
    AuthPrincipal,
    _require_contract_access,
    create_guest_signer_token,
    create_user_access_token,
    extract_client_ip,
    extract_user_agent,
    get_current_principal,
    hash_password,
    require_user,
    verify_password,
)
from app.config import PROJECT_ROOT, Settings, get_settings
from app.db import check_db_health, get_db_conn, open_db_connection
from app.errors import AppError, ImageValidationError
from app.image_processor import process_image, process_payment_slip
from app.pdf_builder import build_contract_pdf
from app.promptpay import (
    generate_promptpay_qr_data_url,
    mask_promptpay_target,
    normalize_promptpay_target,
)
from app.schemas import (
    AttachmentCategory,
    AttachmentDeleteResponse,
    AttachmentOut,
    AttachmentReorderRequest,
    AttachmentReorderResponse,
    AuditLogListResponse,
    AuditLogOut,
    AuthLoginRequest,
    AuthMeResponse,
    AuthRegisterRequest,
    AuthTokenResponse,
    AuthUserOut,
    ConsentCreate,
    ConsentOut,
    ContractCreate,
    ContractDetailOut,
    ContractExpireRequest,
    ContractListResponse,
    ContractOut,
    ContractPartyCreate,
    ContractPartyOut,
    ContractPaymentCreate,
    ContractPaymentListResponse,
    ContractPaymentOut,
    ContractStatus,
    ContractUpdate,
    ContractVoidRequest,
    ConvertBookingToLeaseRequest,
    ConvertBookingToLeaseResponse,
    DocumentType,
    GuestSignerLinkRequest,
    GuestSignerLinkResponse,
    HealthResponse,
    PaymentSlipSignedUrlResponse,
    PaymentVerifyRequest,
    PdfSignedUrlResponse,
    PdfStatusResponse,
    PromptPayQrResponse,
    PropertyCreate,
    PropertyListResponse,
    PropertyOut,
    PropertyType,
    PurgeIdentityResponse,
    SignContractRequest,
    SignContractResponse,
    SignedUrlBatchRequest,
    SignedUrlBatchResponse,
    SignedUrlItem,
)
from app.storage import (
    LocalStorageAdapter,
    PrivateStorageAdapter,
    get_storage_adapter,
)

logger = logging.getLogger(__name__)

UPLOAD_READ_CHUNK_BYTES = 256 * 1024  # 256 KB streaming chunks
MAX_SIGNATURE_PNG_BYTES = 2 * 1024 * 1024  # 2 MB ceiling for PNG signature image
PNG_MAGIC_BYTES = b"\x89PNG\r\n\x1a\n"
TERMINAL_CONTRACT_STATUSES = frozenset({"VOID", "ENDED", "EXPIRED", "FORFEITED"})

# Serialize PDF generation to 1 concurrent job to stay safely inside Render Free 512 MB RAM
PDF_SEMAPHORE = asyncio.Semaphore(1)


def _get_bangkok_now() -> datetime:
    try:
        tz = ZoneInfo("Asia/Bangkok")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=7))
    return datetime.now(tz)


def _generate_contract_code(document_type: str = "LEASE") -> str:
    """Generate document code: BK-YYYY-XXXXXX for BOOKING, RC-YYYY-XXXXXX for LEASE."""
    year = _get_bangkok_now().strftime("%Y")
    suffix = secrets.token_hex(3).upper()
    prefix = "BK" if str(document_type).upper() == "BOOKING" else "RC"
    return f"{prefix}-{year}-{suffix}"


# Backwards-compatible alias
_generate_contract_no = _generate_contract_code


def _get_contract_code(contract: dict[str, Any], fallback_id: UUID | None = None) -> str:
    code = contract.get("contract_code") or contract.get("contract_no")
    if code:
        return str(code)
    ref_id = fallback_id if fallback_id is not None else contract.get("id", "")
    return str(ref_id)[:8].upper()


def _require_landlord_or_agent_access(
    conn: psycopg.Connection[dict[str, Any]],
    contract_id: UUID,
    principal: AuthPrincipal,
) -> dict[str, Any]:
    """Allow contract owner or an authenticated LANDLORD/AGENT party on the contract."""
    contract = _require_contract_access(
        conn, contract_id, principal, allow_guest=False
    )
    if contract["created_by"] == principal.user_id:
        return contract

    party = conn.execute(
        """
        SELECT id
        FROM contract_parties
        WHERE contract_id = %s
          AND role IN ('LANDLORD', 'AGENT')
          AND (
              user_id = %s
              OR (%s IS NOT NULL AND lower(signer_email) = lower(%s))
          )
        LIMIT 1
        """,
        (contract_id, principal.user_id, principal.email, principal.email),
    ).fetchone()
    if not party:
        raise AppError(
            status_code=403,
            error_code="FORBIDDEN",
            detail="เฉพาะผู้ให้เช่า (LANDLORD) หรือตัวแทน (AGENT) เท่านั้นที่สามารถดำเนินการนี้ได้",
        )
    return contract


def _validate_lease_dates(
    start_date: date | None,
    end_date: date | None,
    *,
    document_type: str = "LEASE",
) -> None:
    if str(document_type).upper() == "BOOKING":
        if start_date is not None and end_date is not None and end_date <= start_date:
            raise AppError(
                status_code=422,
                error_code="INVALID_LEASE_DATES",
                detail="วันสิ้นสุดสัญญาเช่าต้องมากกว่าวันเริ่มต้นสัญญา",
            )
        return

    if start_date is None or end_date is None or end_date <= start_date:
        raise AppError(
            status_code=422,
            error_code="INVALID_LEASE_DATES",
            detail="วันสิ้นสุดสัญญาเช่าต้องมากกว่าวันเริ่มต้นสัญญา",
        )


def _serialize_payment_row(row: dict[str, Any]) -> ContractPaymentOut:
    return ContractPaymentOut(
        id=row["id"],
        contract_id=row["contract_id"],
        purpose=row["purpose"],
        amount=row["amount"],
        promptpay_target=row.get("promptpay_target"),
        bank_account_info=row.get("bank_account_info") or {},
        has_slip=bool(row.get("slip_storage_key")),
        slip_uploaded_at=row.get("slip_uploaded_at"),
        transfer_ref_no=row.get("transfer_ref_no"),
        payment_status=row["payment_status"],
        verified_by=row.get("verified_by"),
        verified_at=row.get("verified_at"),
        rejection_reason=row.get("rejection_reason"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _validate_ocpb_deposit_limit(
    *,
    is_business_operator: bool,
    monthly_rent: Decimal,
    security_deposit: Decimal,
    advance_rent: Decimal,
) -> None:
    if is_business_operator and (security_deposit + advance_rent) > (monthly_rent * Decimal("3")):
        raise AppError(
            status_code=422,
            error_code="OCPB_DEPOSIT_EXCEEDED",
            detail=(
                "ผู้ประกอบธุรกิจตามประกาศ สคบ. เรียกเก็บเงินประกันรวมค่าเช่าล่วงหน้าได้ไม่เกิน "
                "3 เท่าของค่าเช่ารายเดือน"
            ),
        )


def _write_audit_log(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    contract_id: UUID | None,
    principal: AuthPrincipal,
    event_type: str,
    request: Request,
    metadata: dict[str, Any] | None = None,
    actor_party_id: UUID | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO contract_audit_logs (
            contract_id,
            actor_user_id,
            actor_party_id,
            event_type,
            ip_address,
            user_agent,
            metadata
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            contract_id,
            principal.user_id,
            actor_party_id if actor_party_id is not None else principal.party_id,
            event_type,
            extract_client_ip(request),
            extract_user_agent(request),
            Jsonb(metadata or {}),
        ),
    )


def _decode_and_validate_signature_png(raw_base64: str) -> bytes:
    """Decode base64 signature payload and verify PNG magic bytes & <= 2 MB ceiling."""
    cleaned = raw_base64.strip()
    if cleaned.lower().startswith("data:"):
        header, sep, b64_part = cleaned.partition(",")
        if not sep or "base64" not in header.lower():
            raise AppError(
                status_code=422,
                error_code="INVALID_SIGNATURE_IMAGE",
                detail="รูปแบบ Data URL ของลายเซ็นไม่ถูกต้อง ต้องเป็น PNG Base64",
            )
        if "image/png" not in header.lower():
            raise AppError(
                status_code=422,
                error_code="INVALID_SIGNATURE_IMAGE",
                detail="ภาพลายเซ็นต้องเป็นไฟล์ PNG เท่านั้น",
            )
        cleaned = b64_part.strip()

    if not cleaned:
        raise AppError(
            status_code=422,
            error_code="INVALID_SIGNATURE_IMAGE",
            detail="กรุณาวาดลายเซ็นก่อนยืนยันการลงนาม",
        )

    # Fast pre-check on base64 string length before decoding into RAM
    if len(cleaned) > ((MAX_SIGNATURE_PNG_BYTES * 4) // 3) + 128:
        raise AppError(
            status_code=413,
            error_code="SIGNATURE_TOO_LARGE",
            detail="ขนาดภาพลายเซ็นเกิน 2 MB",
        )

    try:
        sig_bytes = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            status_code=422,
            error_code="INVALID_SIGNATURE_IMAGE",
            detail="ข้อมูลภาพลายเซ็น Base64 ไม่ถูกต้อง",
        ) from exc

    if not sig_bytes:
        raise AppError(
            status_code=422,
            error_code="INVALID_SIGNATURE_IMAGE",
            detail="ภาพลายเซ็นว่างเปล่า",
        )

    if len(sig_bytes) > MAX_SIGNATURE_PNG_BYTES:
        raise AppError(
            status_code=413,
            error_code="SIGNATURE_TOO_LARGE",
            detail="ขนาดภาพลายเซ็นเกิน 2 MB",
        )

    if not sig_bytes.startswith(PNG_MAGIC_BYTES):
        raise AppError(
            status_code=422,
            error_code="INVALID_SIGNATURE_IMAGE",
            detail="ภาพลายเซ็นต้องเป็นไฟล์ PNG ที่ถูกต้อง (Magic Bytes ไม่ตรงตามมาตรฐาน PNG)",
        )

    try:
        with Image.open(io.BytesIO(sig_bytes)) as img:
            if img.format != "PNG":
                raise AppError(
                    status_code=422,
                    error_code="INVALID_SIGNATURE_IMAGE",
                    detail="ภาพลายเซ็นต้องเป็นไฟล์ PNG เท่านั้น",
                )
            img.verify()
    except AppError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise AppError(
            status_code=422,
            error_code="INVALID_SIGNATURE_IMAGE",
            detail="ไฟล์ภาพลายเซ็น PNG เสียหายหรือไม่สามารถอ่านได้",
        ) from exc

    return sig_bytes


def _verify_contract_access_on_row(
    conn: psycopg.Connection[dict[str, Any]],
    contract: dict[str, Any],
    principal: AuthPrincipal,
) -> None:
    """Verify principal access against an already-fetched/locked contract row."""
    contract_id = contract["id"]
    if principal.is_guest_signer:
        if principal.scoped_contract_id != contract_id:
            raise AppError(
                status_code=403,
                error_code="FORBIDDEN",
                detail="Access to this contract is denied.",
            )
        return

    if contract["created_by"] == principal.user_id:
        return

    party = conn.execute(
        """
        SELECT id
        FROM contract_parties
        WHERE contract_id = %s
          AND (
              user_id = %s
              OR (%s IS NOT NULL AND lower(signer_email) = lower(%s))
          )
        LIMIT 1
        """,
        (contract_id, principal.user_id, principal.email, principal.email),
    ).fetchone()
    if not party:
        raise AppError(
            status_code=403,
            error_code="FORBIDDEN",
            detail="You do not have access to this contract.",
        )


def _resolve_signing_party(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    contract_id: UUID,
    principal: AuthPrincipal,
    requested_party_id: UUID | None = None,
) -> dict[str, Any]:
    """Resolve the specific `contract_parties` row authorized for this signing caller."""
    if principal.is_guest_signer:
        if requested_party_id is not None and requested_party_id != principal.party_id:
            raise AppError(
                status_code=403,
                error_code="FORBIDDEN",
                detail="Guest signer token cannot sign on behalf of another party.",
            )
        party = conn.execute(
            """
            SELECT *
            FROM contract_parties
            WHERE id = %s AND contract_id = %s
            """,
            (principal.party_id, contract_id),
        ).fetchone()
        if not party:
            raise AppError(
                status_code=403,
                error_code="NOT_A_SIGNING_PARTY",
                detail="ไม่พบสิทธิ์การลงนามของท่านในสัญญาฉบับนี้",
            )
        return party

    if requested_party_id is not None:
        party = conn.execute(
            """
            SELECT *
            FROM contract_parties
            WHERE id = %s
              AND contract_id = %s
              AND (
                  user_id = %s
                  OR (%s IS NOT NULL AND lower(signer_email) = lower(%s))
              )
            """,
            (
                requested_party_id,
                contract_id,
                principal.user_id,
                principal.email,
                principal.email,
            ),
        ).fetchone()
        if not party:
            raise AppError(
                status_code=403,
                error_code="NOT_A_SIGNING_PARTY",
                detail="ท่านไม่มีสิทธิ์ลงนามในนามของคู่สัญญาที่ระบุ",
            )
        return party

    candidates = conn.execute(
        """
        SELECT *
        FROM contract_parties
        WHERE contract_id = %s
          AND (
              user_id = %s
              OR (%s IS NOT NULL AND lower(signer_email) = lower(%s))
          )
        ORDER BY
            CASE WHEN sign_status <> 'SIGNED' THEN 0 ELSE 1 END ASC,
            signing_order ASC,
            created_at ASC
        """,
        (contract_id, principal.user_id, principal.email, principal.email),
    ).fetchall()
    if not candidates:
        raise AppError(
            status_code=403,
            error_code="NOT_A_SIGNING_PARTY",
            detail="บัญชีของท่านไม่ได้อยู่ในรายชื่อผู้ลงนามของสัญญาฉบับนี้",
        )
    return candidates[0]


def _ensure_signing_order_ready(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    contract_id: UUID,
    party: dict[str, Any],
) -> None:
    """Ensure all earlier signing_order parties have already completed signing."""
    row = conn.execute(
        """
        SELECT COUNT(*) AS pending_before
        FROM contract_parties
        WHERE contract_id = %s
          AND signing_order < %s
          AND sign_status <> 'SIGNED'
        """,
        (contract_id, party["signing_order"]),
    ).fetchone()
    if row and int(row["pending_before"]) > 0:
        raise AppError(
            status_code=409,
            error_code="SIGNING_ORDER_NOT_READY",
            detail="ยังไม่ถึงลำดับการลงนามของท่าน กรุณารอให้คู่สัญญาลำดับก่อนหน้าลงนามเสร็จสิ้นก่อน",
        )


async def generate_contract_pdf_background(contract_id: str) -> None:
    """Background task to build & finalize contract PDF inside Render Free 512 MB RAM.

    Guardrails:
    - Serialized by `PDF_SEMAPHORE` (max 1 concurrent PDF build per container).
    - Deduplicated across processes by PostgreSQL `pg_try_advisory_lock(hashtext(contract_id))`.
    - Downloads images & renders PDF strictly inside `tempfile.TemporaryDirectory()`.
    - Enforces Write-Once: skips if `final_pdf_storage_key` already exists.
    - Deletes orphan PDF and records `pdf_status = 'FAILED'` on any failure.
    - Always unlocks advisory lock and calls `gc.collect()` in `finally`.
    """
    async with PDF_SEMAPHORE:
        conn: psycopg.Connection[dict[str, Any]] | None = None
        lock_acquired = False
        uploaded_pdf_key: str | None = None
        storage: PrivateStorageAdapter | None = None
        contract_uuid = UUID(str(contract_id))

        try:
            conn = await run_in_threadpool(open_db_connection)
            storage = get_storage_adapter()

            lock_row = conn.execute(
                "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked",
                (str(contract_uuid),),
            ).fetchone()
            lock_acquired = bool(lock_row and lock_row.get("locked"))
            if not lock_acquired:
                logger.info(
                    "PDF generation already in progress (advisory lock busy) for contract %s",
                    contract_uuid,
                )
                return

            contract = conn.execute(
                "SELECT * FROM contracts WHERE id = %s",
                (contract_uuid,),
            ).fetchone()
            if not contract:
                logger.warning("Background PDF task: contract %s not found", contract_uuid)
                return

            # Write-Once guard: never overwrite a finalized PDF
            if contract.get("pdf_status") == "COMPLETED" or contract.get("final_pdf_storage_key"):
                logger.info(
                    "Background PDF task: contract %s already has a finalized PDF (write-once).",
                    contract_uuid,
                )
                return

            prop = conn.execute(
                "SELECT * FROM properties WHERE id = %s",
                (contract["property_id"],),
            ).fetchone()
            if not prop:
                raise RuntimeError(f"Property {contract['property_id']} not found for contract {contract_uuid}")

            parties = conn.execute(
                """
                SELECT *
                FROM contract_parties
                WHERE contract_id = %s
                ORDER BY signing_order ASC, created_at ASC
                """,
                (contract_uuid,),
            ).fetchall()

            attachments = conn.execute(
                """
                SELECT *
                FROM contract_attachments
                WHERE contract_id = %s
                  AND is_purged = FALSE
                ORDER BY category ASC, sort_order ASC, created_at ASC
                """,
                (contract_uuid,),
            ).fetchall()

            payments = conn.execute(
                """
                SELECT *
                FROM contract_payments
                WHERE contract_id = %s
                ORDER BY created_at ASC
                """,
                (contract_uuid,),
            ).fetchall()

            contract_code = _get_contract_code(contract, contract_uuid)
            settings = get_settings()

            with tempfile.TemporaryDirectory(prefix="lease_pdf_") as tmp_dir_str:
                work_dir = Path(tmp_dir_str)
                sig_dir = work_dir / "signatures"
                att_dir = work_dir / "attachments"
                pay_dir = work_dir / "payments"
                sig_dir.mkdir(parents=True, exist_ok=True)
                att_dir.mkdir(parents=True, exist_ok=True)
                pay_dir.mkdir(parents=True, exist_ok=True)

                # Download party signatures into TemporaryDirectory
                enriched_parties: list[dict[str, Any]] = []
                for party in parties:
                    party_copy = dict(party)
                    sig_key = party.get("signature_storage_key")
                    if sig_key:
                        sig_bytes = await run_in_threadpool(storage.download_bytes, sig_key)
                        sig_path = sig_dir / f"{party['id']}.png"
                        sig_path.write_bytes(sig_bytes)
                        del sig_bytes
                        party_copy["local_signature_path"] = str(sig_path)
                    enriched_parties.append(party_copy)

                # Download non-purged attachments into TemporaryDirectory
                enriched_attachments: list[dict[str, Any]] = []
                for att in attachments:
                    att_copy = dict(att)
                    obj_key = att.get("processed_storage_key")
                    if obj_key:
                        att_bytes = await run_in_threadpool(storage.download_bytes, obj_key)
                        att_path = att_dir / f"{att['id']}.jpg"
                        att_path.write_bytes(att_bytes)
                        del att_bytes
                        att_copy["local_path"] = str(att_path)
                    enriched_attachments.append(att_copy)

                # Download payment slip images into TemporaryDirectory
                enriched_payments: list[dict[str, Any]] = []
                for pay in payments:
                    pay_copy = dict(pay)
                    slip_key = pay.get("slip_storage_key")
                    if slip_key:
                        slip_bytes = await run_in_threadpool(storage.download_bytes, slip_key)
                        slip_path = pay_dir / f"{pay['id']}.jpg"
                        slip_path.write_bytes(slip_bytes)
                        del slip_bytes
                        pay_copy["local_slip_path"] = str(slip_path)
                    enriched_payments.append(pay_copy)

                # Render & optimize PDF (<= 18 MB) on worker thread
                built = await run_in_threadpool(
                    build_contract_pdf,
                    work_dir=work_dir,
                    contract=dict(contract),
                    prop=dict(prop),
                    parties=enriched_parties,
                    attachments=enriched_attachments,
                    payments=enriched_payments,
                    max_pdf_bytes=settings.max_pdf_bytes,
                    settings=settings,
                )

                # Upload finalized PDF (Write-Once) to Private Storage
                pdf_storage_key = f"contracts/{contract_uuid}/final/{contract_code}.pdf"
                pdf_bytes = built.pdf_path.read_bytes()
                await run_in_threadpool(
                    storage.upload_bytes,
                    pdf_storage_key,
                    pdf_bytes,
                    content_type="application/pdf",
                    upsert=False,
                )
                del pdf_bytes
                uploaded_pdf_key = pdf_storage_key

                # Persist final PDF metadata & PDPA purge schedule:
                # LEASE -> end_date + 90 days; BOOKING -> booking_expires_at + 90 days
                conn.execute(
                    """
                    UPDATE contracts
                    SET
                        status = 'ACTIVE',
                        pdf_status = 'COMPLETED',
                        pdf_error_message = NULL,
                        final_pdf_storage_key = %s,
                        final_pdf_sha256 = %s,
                        total_pdf_pages = %s,
                        identity_purge_after = CASE
                            WHEN document_type = 'BOOKING' THEN COALESCE(
                                booking_expires_at + INTERVAL '90 days',
                                NOW() + INTERVAL '90 days'
                            )
                            ELSE COALESCE(
                                end_date + INTERVAL '90 days',
                                NOW() + INTERVAL '90 days'
                            )
                        END,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (
                        pdf_storage_key,
                        built.sha256,
                        built.total_pages,
                        contract_uuid,
                    ),
                )

                conn.execute(
                    """
                    INSERT INTO contract_audit_logs (
                        contract_id,
                        actor_user_id,
                        actor_party_id,
                        event_type,
                        ip_address,
                        user_agent,
                        metadata
                    )
                    VALUES (%s, NULL, NULL, 'PDF_GENERATED', NULL, 'system/background-pdf', %s)
                    """,
                    (
                        contract_uuid,
                        Jsonb(
                            {
                                "final_pdf_storage_key": pdf_storage_key,
                                "final_pdf_sha256": built.sha256,
                                "total_pdf_pages": built.total_pages,
                                "file_size_bytes": built.file_size_bytes,
                                "compression_pass": built.compression_pass,
                                "annex_a_pages": built.annex_a_pages,
                                "annex_b_pages": built.annex_b_pages,
                            }
                        ),
                    ),
                )
                conn.commit()
                # Clear orphan marker after DB commit succeeds
                uploaded_pdf_key = None

                logger.info(
                    "Finalized PDF for contract %s: pages=%d size=%d bytes sha256=%s",
                    contract_uuid,
                    built.total_pages,
                    built.file_size_bytes,
                    built.sha256,
                )
        except Exception as exc:
            error_msg = str(exc)[:1000]
            logger.exception("PDF generation failed for contract %s: %s", contract_uuid, error_msg)

            if conn is not None and not conn.closed:
                try:
                    conn.rollback()
                except Exception:
                    pass

            # Clean up orphan PDF object from Private Storage if uploaded prior to DB error
            if uploaded_pdf_key and storage is not None:
                try:
                    await run_in_threadpool(storage.delete_object, uploaded_pdf_key)
                except Exception as cleanup_exc:
                    logger.error(
                        "Failed to delete orphan PDF '%s' after failure: %s",
                        uploaded_pdf_key,
                        cleanup_exc,
                    )

            if conn is not None and not conn.closed:
                try:
                    conn.execute(
                        """
                        UPDATE contracts
                        SET
                            pdf_status = 'FAILED',
                            pdf_error_message = %s,
                            updated_at = NOW()
                        WHERE id = %s
                          AND final_pdf_storage_key IS NULL
                        """,
                        (error_msg, contract_uuid),
                    )
                    conn.execute(
                        """
                        INSERT INTO contract_audit_logs (
                            contract_id,
                            actor_user_id,
                            actor_party_id,
                            event_type,
                            ip_address,
                            user_agent,
                            metadata
                        )
                        VALUES (%s, NULL, NULL, 'PDF_GENERATION_FAILED', NULL, 'system/background-pdf', %s)
                        """,
                        (contract_uuid, Jsonb({"error": error_msg})),
                    )
                    conn.commit()
                except Exception as db_err:
                    logger.error(
                        "Failed to persist pdf_status='FAILED' for contract %s: %s",
                        contract_uuid,
                        db_err,
                    )
        finally:
            if conn is not None and not conn.closed:
                if lock_acquired:
                    try:
                        conn.execute(
                            "SELECT pg_advisory_unlock(hashtext(%s))",
                            (str(contract_uuid),),
                        )
                        conn.commit()
                    except Exception as unlock_exc:
                        logger.warning(
                            "Failed to release advisory lock for contract %s: %s",
                            contract_uuid,
                            unlock_exc,
                        )
                try:
                    conn.close()
                except Exception:
                    pass
            gc.collect()


def _serialize_audit_row(row: dict[str, Any]) -> AuditLogOut:
    ip_val = row.get("ip_address")
    return AuditLogOut(
        id=row["id"],
        contract_id=row["contract_id"],
        actor_user_id=row["actor_user_id"],
        actor_party_id=row["actor_party_id"],
        event_type=row["event_type"],
        ip_address=str(ip_val) if ip_val is not None else None,
        user_agent=row["user_agent"],
        metadata=row["metadata"] or {},
        created_at=row["created_at"],
    )


async def _read_upload_limited(upload: UploadFile, *, max_bytes: int) -> bytes:
    """Stream uploaded file in chunks and reject immediately once size > max_bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ImageValidationError(
                f"File size exceeds the maximum allowed limit of {max_bytes // (1024 * 1024)} MB.",
                error_code="FILE_TOO_LARGE",
                status_code=413,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory enforcing security guardrails on startup."""
    cfg = settings or get_settings()
    cfg.validate_runtime_guards()

    application = FastAPI(
        title="Lease Contract Platform API",
        version="1.0.0",
        description=(
            "Lightweight Free-Tier Lease Contract Platform API (Single FastAPI Container + "
            "Same-Origin PWA + Neon PostgreSQL + Private Storage + Scoped Link Direct E-Sign + "
            "Low-RAM fpdf2 PDF Engine)."
        ),
    )

    @application.middleware("http")
    async def add_security_and_no_store_headers(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store, private")
            response.headers.setdefault("Pragma", "no-cache")
        return response

    # -----------------------------------------------------------------------
    # Global Exception Handlers
    # -----------------------------------------------------------------------

    @application.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        body: dict[str, Any] = {
            "error_code": exc.error_code,
            "detail": exc.detail,
        }
        if exc.extra:
            body["extra"] = exc.extra
        return JSONResponse(status_code=exc.status_code, content=body)

    @application.exception_handler(psycopg.errors.RaiseException)
    async def handle_pg_raise_exception(
        _request: Request,
        exc: psycopg.errors.RaiseException,
    ) -> JSONResponse:
        sqlstate = getattr(exc, "sqlstate", None)
        hint = getattr(getattr(exc, "diag", None), "message_hint", None)

        if sqlstate == "P0001" or hint == "CONTRACT_LOCKED":
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={
                    "error_code": "CONTRACT_LOCKED",
                    "detail": "สัญญานี้ถูกล็อกแล้วหลังจากมีการลงนาม ไม่สามารถแก้ไขข้อมูลหรือรูปภาพได้",
                },
            )

        if sqlstate == "P0002" or hint == "ATTACHMENT_LIMIT_REACHED":
            return JSONResponse(
                status_code=422,
                content={
                    "error_code": "ATTACHMENT_LIMIT_REACHED",
                    "detail": "จำนวนรูปภาพแนบครบโควตาสูงสุด 50 รูปต่อสัญญาแล้ว",
                },
            )

        if sqlstate == "P0003" or hint == "INVALID_SOURCE_BOOKING":
            return JSONResponse(
                status_code=422,
                content={
                    "error_code": "INVALID_SOURCE_BOOKING",
                    "detail": "ใบจองต้นทางไม่ถูกต้อง ต้องเป็นเอกสารประเภทใบจอง (BOOKING) ของทรัพย์สินเดียวกันเท่านั้น",
                },
            )

        if sqlstate == "P0004" or hint == "PAYMENT_VERIFIED_IMMUTABLE":
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "error_code": "PAYMENT_VERIFIED_IMMUTABLE",
                    "detail": "รายการชำระเงินนี้ผ่านการตรวจรับ (VERIFIED) แล้ว ไม่สามารถแก้ไขหรือลบได้",
                },
            )

        logger.error("Unhandled PostgreSQL RaiseException (sqlstate=%s): %s", sqlstate, exc)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "error_code": "DATABASE_RULE_VIOLATION",
                "detail": "การดำเนินการไม่ผ่านเงื่อนไขของฐานข้อมูล",
            },
        )

    @application.exception_handler(psycopg.errors.CheckViolation)
    async def handle_pg_check_violation(
        _request: Request,
        exc: psycopg.errors.CheckViolation,
    ) -> JSONResponse:
        constraint = getattr(getattr(exc, "diag", None), "constraint_name", None) or ""

        if constraint == "chk_ocpb_deposit_limit":
            return JSONResponse(
                status_code=422,
                content={
                    "error_code": "OCPB_DEPOSIT_EXCEEDED",
                    "detail": (
                        "ผู้ประกอบธุรกิจตามประกาศ สคบ. เรียกเก็บเงินประกันรวมค่าเช่าล่วงหน้าได้ไม่เกิน "
                        "3 เท่าของค่าเช่ารายเดือน"
                    ),
                },
            )

        if constraint == "chk_valid_lease_dates":
            return JSONResponse(
                status_code=422,
                content={
                    "error_code": "INVALID_LEASE_DATES",
                    "detail": "วันสิ้นสุดสัญญาเช่าต้องมากกว่าวันเริ่มต้นสัญญา",
                },
            )

        if constraint == "chk_booking_requires_amount":
            return JSONResponse(
                status_code=422,
                content={
                    "error_code": "BOOKING_AMOUNT_REQUIRED",
                    "detail": "กรุณาระบุจำนวนเงินจอง (booking_amount) มากกว่า 0 บาท",
                },
            )

        return JSONResponse(
            status_code=422,
            content={
                "error_code": "CHECK_VIOLATION",
                "detail": f"ข้อมูลไม่ผ่านเงื่อนไขตรวจสอบ ({constraint or 'constraint'})",
            },
        )

    @application.exception_handler(psycopg.errors.UniqueViolation)
    async def handle_pg_unique_violation(
        _request: Request,
        exc: psycopg.errors.UniqueViolation,
    ) -> JSONResponse:
        constraint = getattr(getattr(exc, "diag", None), "constraint_name", None) or ""
        if constraint == "idx_unique_active_booking_per_property":
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "error_code": "PROPERTY_ALREADY_BOOKED",
                    "detail": "ห้อง/ทรัพย์สินนี้มีใบจองที่อยู่ระหว่างดำเนินการหรือมีผลบังคับใช้อยู่แล้ว ไม่สามารถจองซ้อนได้",
                },
            )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "error_code": "DUPLICATE_RESOURCE",
                "detail": f"พบข้อมูลซ้ำในระบบ ({constraint or 'unique_constraint'})",
            },
        )

    @application.exception_handler(psycopg.errors.ForeignKeyViolation)
    async def handle_pg_fk_violation(
        _request: Request,
        exc: psycopg.errors.ForeignKeyViolation,
    ) -> JSONResponse:
        constraint = getattr(getattr(exc, "diag", None), "constraint_name", None) or ""
        return JSONResponse(
            status_code=422,
            content={
                "error_code": "INVALID_REFERENCE",
                "detail": f"ไม่พบข้อมูลอ้างอิงที่ระบุ ({constraint or 'foreign_key'})",
            },
        )

    # -----------------------------------------------------------------------
    # 0. PWA Static Root & Local Private Storage Signed Download
    # -----------------------------------------------------------------------

    static_dir = PROJECT_ROOT / "static"
    if static_dir.is_dir():
        application.mount(
            "/static",
            StaticFiles(directory=str(static_dir)),
            name="static",
        )

    @application.get("/", include_in_schema=False)
    async def serve_pwa_root() -> Response:
        index_file = static_dir / "index.html"
        if index_file.is_file():
            return FileResponse(
                path=str(index_file),
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "service": "lease-contract-platform",
                "status": "api_ready",
                "docs": "/docs",
                "health": "/health",
                "note": "Frontend PWA (static/index.html) will be connected in Chat 2.",
            },
        )

    @application.get("/sw.js", include_in_schema=False)
    async def serve_service_worker() -> Response:
        sw_file = static_dir / "sw.js"
        if sw_file.is_file():
            return FileResponse(
                path=str(sw_file),
                media_type="application/javascript; charset=utf-8",
                headers={
                    "Cache-Control": "no-cache",
                    "Service-Worker-Allowed": "/",
                },
            )
        return Response(status_code=status.HTTP_404_NOT_FOUND)

    @application.get("/manifest.json", include_in_schema=False)
    async def serve_manifest() -> Response:
        manifest_file = static_dir / "manifest.json"
        if manifest_file.is_file():
            return FileResponse(
                path=str(manifest_file),
                media_type="application/manifest+json; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )
        return Response(status_code=status.HTTP_404_NOT_FOUND)

    @application.get("/favicon.ico", include_in_schema=False)
    async def serve_favicon() -> Response:
        icon_file = static_dir / "icon-192.png"
        if icon_file.is_file():
            return FileResponse(
                path=str(icon_file),
                media_type="image/png",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @application.get("/api/v1/storage/local", tags=["Private Storage"])
    async def download_local_signed_object(
        token: str = Query(..., min_length=10),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> Response:
        if not isinstance(storage, LocalStorageAdapter):
            raise AppError(
                status_code=404,
                error_code="LOCAL_STORAGE_DISABLED",
                detail="Local private storage endpoint is only active when STORAGE_PROVIDER=local.",
            )
        object_key = storage.verify_signed_token(token)
        data = await run_in_threadpool(storage.download_bytes, object_key)
        guessed_type, _ = mimetypes.guess_type(object_key)
        media_type = guessed_type or "application/octet-stream"
        return Response(
            content=data,
            media_type=media_type,
            headers={
                "Cache-Control": "no-store, private",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # -----------------------------------------------------------------------
    # 1. Health Check & Lightweight Auth (PBKDF2-HMAC + JWT)
    # -----------------------------------------------------------------------

    @application.get("/health", response_model=HealthResponse, tags=["Health"])
    async def health_check(response: Response) -> HealthResponse:
        current_cfg = get_settings()
        try:
            ok = await run_in_threadpool(check_db_health)
            if ok:
                return HealthResponse(
                    status="ok",
                    database="connected",
                    storage_provider=current_cfg.storage_provider,
                )
        except Exception as exc:
            logger.warning("Health check DB connectivity failed: %s", exc)

        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(
            status="error",
            database="disconnected",
            storage_provider=current_cfg.storage_provider,
        )

    @application.post(
        "/api/v1/auth/register",
        response_model=AuthTokenResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["Auth"],
    )
    def register_user(
        payload: AuthRegisterRequest,
        response: Response,
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> AuthTokenResponse:
        existing = conn.execute(
            "SELECT id FROM users WHERE lower(email) = lower(%s) LIMIT 1",
            (payload.email,),
        ).fetchone()
        if existing:
            raise AppError(
                status_code=409,
                error_code="EMAIL_ALREADY_EXISTS",
                detail="อีเมลนี้ถูกใช้งานในระบบแล้ว กรุณาเข้าสู่ระบบหรือใช้อีเมลอื่น",
            )

        pw_hash = hash_password(payload.password)
        user_row = conn.execute(
            """
            INSERT INTO users (
                email,
                password_hash,
                phone,
                full_name,
                full_name_en
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, email, phone, full_name, full_name_en, is_active, created_at
            """,
            (
                payload.email,
                pw_hash,
                payload.phone,
                payload.full_name,
                payload.full_name_en,
            ),
        ).fetchone()
        conn.commit()

        current_cfg = get_settings()
        access_token = create_user_access_token(
            user_id=user_row["id"],
            email=user_row["email"],
            expires_minutes=current_cfg.jwt_expire_minutes,
        )
        response.headers["Cache-Control"] = "no-store, private"
        return AuthTokenResponse(
            access_token=access_token,
            expires_in_minutes=current_cfg.jwt_expire_minutes,
            user=AuthUserOut.model_validate(user_row),
        )

    @application.post(
        "/api/v1/auth/login",
        response_model=AuthTokenResponse,
        tags=["Auth"],
    )
    def login_user(
        payload: AuthLoginRequest,
        response: Response,
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> AuthTokenResponse:
        user_row = conn.execute(
            """
            SELECT id, email, password_hash, phone, full_name, full_name_en, is_active, created_at
            FROM users
            WHERE lower(email) = lower(%s)
            LIMIT 1
            """,
            (payload.email,),
        ).fetchone()
        if (
            not user_row
            or not user_row.get("is_active")
            or not verify_password(payload.password, user_row.get("password_hash"))
        ):
            raise AppError(
                status_code=401,
                error_code="INVALID_CREDENTIALS",
                detail="อีเมลหรือรหัสผ่านไม่ถูกต้อง",
            )

        current_cfg = get_settings()
        access_token = create_user_access_token(
            user_id=user_row["id"],
            email=user_row["email"],
            expires_minutes=current_cfg.jwt_expire_minutes,
        )
        response.headers["Cache-Control"] = "no-store, private"
        return AuthTokenResponse(
            access_token=access_token,
            expires_in_minutes=current_cfg.jwt_expire_minutes,
            user=AuthUserOut.model_validate(user_row),
        )

    @application.get(
        "/api/v1/auth/me",
        response_model=AuthMeResponse,
        tags=["Auth"],
    )
    def get_auth_me(
        response: Response,
        principal: AuthPrincipal = Depends(get_current_principal),
    ) -> AuthMeResponse:
        response.headers["Cache-Control"] = "no-store, private"
        return AuthMeResponse(
            principal_type=principal.principal_type,
            user_id=principal.user_id,
            email=principal.email,
            full_name=principal.full_name,
            party_id=principal.party_id,
            scoped_contract_id=principal.scoped_contract_id,
            role=principal.role,
            scope=principal.scope,
        )

    # -----------------------------------------------------------------------
    # 2. Properties (Condo / House / Townhome)
    # -----------------------------------------------------------------------

    @application.post(
        "/api/v1/properties",
        response_model=PropertyOut,
        status_code=status.HTTP_201_CREATED,
        tags=["Properties"],
    )
    def create_property(
        payload: PropertyCreate,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> PropertyOut:
        row = conn.execute(
            """
            INSERT INTO properties (
                owner_id,
                property_type,
                project_name,
                address_line,
                subdistrict,
                district,
                province,
                postal_code,
                property_specs
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                principal.user_id,
                payload.property_type,
                payload.project_name,
                payload.address_line,
                payload.subdistrict,
                payload.district,
                payload.province,
                payload.postal_code,
                Jsonb(payload.property_specs),
            ),
        ).fetchone()
        conn.commit()
        return PropertyOut.model_validate(row)

    @application.get(
        "/api/v1/properties",
        response_model=PropertyListResponse,
        tags=["Properties"],
    )
    def list_properties(
        property_type: PropertyType | None = Query(default=None),
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> PropertyListResponse:
        if property_type is not None:
            rows = conn.execute(
                """
                SELECT *
                FROM properties
                WHERE owner_id = %s AND property_type = %s
                ORDER BY created_at DESC
                """,
                (principal.user_id, property_type),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT *
                FROM properties
                WHERE owner_id = %s
                ORDER BY created_at DESC
                """,
                (principal.user_id,),
            ).fetchall()

        items = [PropertyOut.model_validate(r) for r in rows]
        return PropertyListResponse(items=items, total=len(items))

    # -----------------------------------------------------------------------
    # 3. Contracts CRUD & Lifecycle (Draft -> Submit / Void)
    # -----------------------------------------------------------------------

    @application.get(
        "/api/v1/contracts",
        response_model=ContractListResponse,
        tags=["Contracts"],
    )
    def list_contracts(
        status_filter: ContractStatus | None = Query(default=None, alias="status"),
        document_type: DocumentType | None = Query(default=None),
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractListResponse:
        if principal.is_guest_signer:
            params: list[Any] = [principal.scoped_contract_id]
            sql = "SELECT * FROM contracts WHERE id = %s"
            if status_filter is not None:
                sql += " AND status = %s"
                params.append(status_filter)
            if document_type is not None:
                sql += " AND document_type = %s"
                params.append(document_type)
            rows = conn.execute(sql, tuple(params)).fetchall()
        else:
            params = [principal.user_id, principal.user_id, principal.email, principal.email]
            sql = """
                SELECT DISTINCT c.*
                FROM contracts c
                LEFT JOIN contract_parties cp ON cp.contract_id = c.id
                WHERE (
                    c.created_by = %s
                    OR cp.user_id = %s
                    OR (%s IS NOT NULL AND lower(cp.signer_email) = lower(%s))
                )
            """
            if status_filter is not None:
                sql += " AND c.status = %s"
                params.append(status_filter)
            if document_type is not None:
                sql += " AND c.document_type = %s"
                params.append(document_type)
            sql += " ORDER BY c.created_at DESC"
            rows = conn.execute(sql, tuple(params)).fetchall()

        items = [ContractOut.model_validate(r) for r in rows]
        return ContractListResponse(items=items, total=len(items))

    @application.post(
        "/api/v1/contracts",
        response_model=ContractOut,
        status_code=status.HTTP_201_CREATED,
        tags=["Contracts"],
    )
    def create_contract(
        payload: ContractCreate,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractOut:
        prop = conn.execute(
            "SELECT id, owner_id FROM properties WHERE id = %s",
            (payload.property_id,),
        ).fetchone()
        if not prop:
            raise AppError(
                status_code=404,
                error_code="PROPERTY_NOT_FOUND",
                detail="Property not found.",
            )
        if prop["owner_id"] != principal.user_id:
            raise AppError(
                status_code=403,
                error_code="FORBIDDEN",
                detail="You can only create contracts for properties you own.",
            )

        if payload.parent_contract_id is not None:
            _require_contract_access(
                conn,
                payload.parent_contract_id,
                principal,
                require_owner=True,
            )

        if payload.document_type == "BOOKING":
            if payload.booking_amount is None or payload.booking_amount <= Decimal("0"):
                raise AppError(
                    status_code=422,
                    error_code="BOOKING_AMOUNT_REQUIRED",
                    detail="กรุณาระบุจำนวนเงินจอง (booking_amount) มากกว่า 0 บาท",
                )
            if payload.source_booking_id is not None:
                raise AppError(
                    status_code=422,
                    error_code="INVALID_SOURCE_BOOKING",
                    detail="ใบจองไม่สามารถอ้างอิง source_booking_id ได้",
                )
        elif payload.source_booking_id is not None:
            src_booking = _require_contract_access(
                conn,
                payload.source_booking_id,
                principal,
                require_owner=True,
            )
            if src_booking.get("document_type") != "BOOKING" or src_booking.get("property_id") != payload.property_id:
                raise AppError(
                    status_code=422,
                    error_code="INVALID_SOURCE_BOOKING",
                    detail="ใบจองต้นทางต้องเป็นเอกสารประเภท BOOKING ของทรัพย์สินเดียวกัน",
                )

        _validate_lease_dates(
            payload.start_date,
            payload.end_date,
            document_type=payload.document_type,
        )
        _validate_ocpb_deposit_limit(
            is_business_operator=payload.is_business_operator,
            monthly_rent=payload.monthly_rent,
            security_deposit=payload.security_deposit,
            advance_rent=payload.advance_rent,
        )

        contract_code = _generate_contract_code(payload.document_type)
        row = conn.execute(
            """
            INSERT INTO contracts (
                contract_code,
                property_id,
                created_by,
                parent_contract_id,
                document_type,
                language_mode,
                source_booking_id,
                booking_amount,
                booking_expires_at,
                booking_terms,
                status,
                is_business_operator,
                start_date,
                end_date,
                monthly_rent,
                security_deposit,
                advance_rent,
                payment_due_day,
                utility_rates,
                terms_snapshot
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                'DRAFT', %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            RETURNING *
            """,
            (
                contract_code,
                payload.property_id,
                principal.user_id,
                payload.parent_contract_id,
                payload.document_type,
                payload.language_mode,
                payload.source_booking_id,
                payload.booking_amount,
                payload.booking_expires_at,
                Jsonb(payload.booking_terms),
                payload.is_business_operator,
                payload.start_date,
                payload.end_date,
                payload.monthly_rent,
                payload.security_deposit,
                payload.advance_rent,
                payload.payment_due_day,
                Jsonb(payload.utility_rates),
                Jsonb(payload.terms_snapshot),
            ),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=row["id"],
            principal=principal,
            event_type="CONTRACT_CREATED",
            request=request,
            metadata={
                "contract_code": contract_code,
                "property_id": str(payload.property_id),
                "document_type": payload.document_type,
                "language_mode": payload.language_mode,
                "is_business_operator": payload.is_business_operator,
                "booking_amount": str(payload.booking_amount) if payload.booking_amount is not None else None,
            },
        )
        conn.commit()
        return ContractOut.model_validate(row)

    @application.get(
        "/api/v1/contracts/{contract_id}",
        response_model=ContractDetailOut,
        tags=["Contracts"],
    )
    def get_contract(
        contract_id: UUID,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractDetailOut:
        contract = _require_contract_access(conn, contract_id, principal)

        prop = conn.execute(
            "SELECT * FROM properties WHERE id = %s",
            (contract["property_id"],),
        ).fetchone()
        parties = conn.execute(
            """
            SELECT *
            FROM contract_parties
            WHERE contract_id = %s
            ORDER BY signing_order ASC, created_at ASC
            """,
            (contract_id,),
        ).fetchall()
        attachments = conn.execute(
            """
            SELECT *
            FROM contract_attachments
            WHERE contract_id = %s
            ORDER BY category ASC, sort_order ASC, created_at ASC
            """,
            (contract_id,),
        ).fetchall()
        payments = conn.execute(
            """
            SELECT *
            FROM contract_payments
            WHERE contract_id = %s
            ORDER BY created_at ASC
            """,
            (contract_id,),
        ).fetchall()

        return ContractDetailOut(
            **ContractOut.model_validate(contract).model_dump(),
            property=PropertyOut.model_validate(prop) if prop else None,
            parties=[ContractPartyOut.model_validate(p) for p in parties],
            attachments=[AttachmentOut.model_validate(a) for a in attachments],
            payments=[_serialize_payment_row(pay) for pay in payments],
        )

    @application.patch(
        "/api/v1/contracts/{contract_id}",
        response_model=ContractOut,
        tags=["Contracts"],
    )
    def update_contract(
        contract_id: UUID,
        payload: ContractUpdate,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractOut:
        existing = _require_contract_access(
            conn, contract_id, principal, require_owner=True
        )
        if existing["is_locked"]:
            raise AppError(
                status_code=403,
                error_code="CONTRACT_LOCKED",
                detail="สัญญานี้ถูกล็อกแล้วหลังจากมีการลงนาม ไม่สามารถแก้ไขข้อมูลหรือรูปภาพได้",
            )
        if existing["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot modify contract in '{existing['status']}' status.",
            )

        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            return ContractOut.model_validate(existing)

        doc_type = existing.get("document_type", "LEASE")
        merged_start = updates.get("start_date", existing["start_date"])
        merged_end = updates.get("end_date", existing["end_date"])
        merged_business = updates.get(
            "is_business_operator", existing["is_business_operator"]
        )
        merged_rent = Decimal(str(updates.get("monthly_rent", existing["monthly_rent"])))
        merged_deposit = Decimal(
            str(updates.get("security_deposit", existing["security_deposit"]))
        )
        merged_advance = Decimal(
            str(updates.get("advance_rent", existing["advance_rent"]))
        )

        _validate_lease_dates(merged_start, merged_end, document_type=doc_type)
        _validate_ocpb_deposit_limit(
            is_business_operator=merged_business,
            monthly_rent=merged_rent,
            security_deposit=merged_deposit,
            advance_rent=merged_advance,
        )

        allowed_columns = (
            "language_mode",
            "booking_amount",
            "booking_expires_at",
            "booking_terms",
            "is_business_operator",
            "start_date",
            "end_date",
            "monthly_rent",
            "security_deposit",
            "advance_rent",
            "payment_due_day",
            "utility_rates",
            "terms_snapshot",
        )
        set_clauses: list[str] = []
        values: list[Any] = []
        for col in allowed_columns:
            if col in updates:
                set_clauses.append(f"{col} = %s")
                val = updates[col]
                if col in {"utility_rates", "terms_snapshot", "booking_terms"}:
                    val = Jsonb(val)
                values.append(val)

        set_clauses.append("updated_at = NOW()")
        values.append(contract_id)

        updated = conn.execute(
            f"UPDATE contracts SET {', '.join(set_clauses)} WHERE id = %s RETURNING *",
            tuple(values),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="CONTRACT_UPDATED",
            request=request,
            metadata={"updated_fields": sorted(updates.keys())},
        )
        conn.commit()
        return ContractOut.model_validate(updated)

    @application.post(
        "/api/v1/contracts/{contract_id}/parties",
        response_model=ContractPartyOut,
        status_code=status.HTTP_201_CREATED,
        tags=["Contracts"],
    )
    def add_contract_party(
        contract_id: UUID,
        payload: ContractPartyCreate,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractPartyOut:
        contract = _require_contract_access(
            conn, contract_id, principal, require_owner=True
        )
        if contract["is_locked"]:
            raise AppError(
                status_code=403,
                error_code="CONTRACT_LOCKED",
                detail="สัญญานี้ถูกล็อกแล้วหลังจากมีการลงนาม ไม่สามารถเพิ่มหรือแก้ไขคู่สัญญาได้",
            )
        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot add parties to contract in '{contract['status']}' status.",
            )

        party = conn.execute(
            """
            INSERT INTO contract_parties (
                contract_id,
                user_id,
                role,
                signing_order,
                signer_name,
                signer_name_en,
                signer_email,
                signer_phone
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                contract_id,
                payload.user_id,
                payload.role,
                payload.signing_order,
                payload.signer_name,
                payload.signer_name_en,
                payload.signer_email,
                payload.signer_phone,
            ),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="PARTY_ADDED",
            request=request,
            metadata={
                "party_id": str(party["id"]),
                "role": payload.role,
                "signing_order": payload.signing_order,
            },
        )
        conn.commit()
        return ContractPartyOut.model_validate(party)

    @application.post(
        "/api/v1/contracts/{contract_id}/submit",
        response_model=ContractOut,
        tags=["Contracts"],
    )
    def submit_contract(
        contract_id: UUID,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractOut:
        contract = _require_contract_access(
            conn, contract_id, principal, require_owner=True
        )
        if contract["is_locked"]:
            raise AppError(
                status_code=403,
                error_code="CONTRACT_LOCKED",
                detail="สัญญานี้ถูกล็อกแล้ว",
            )
        if contract["status"] not in {"DRAFT", "PENDING_REVIEW"}:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot submit contract from '{contract['status']}' status.",
            )

        role_rows = conn.execute(
            "SELECT role FROM contract_parties WHERE contract_id = %s",
            (contract_id,),
        ).fetchall()
        roles = {r["role"] for r in role_rows}
        if len(role_rows) < 2 or "TENANT" not in roles or not (roles & {"LANDLORD", "AGENT"}):
            raise AppError(
                status_code=422,
                error_code="MISSING_REQUIRED_PARTIES",
                detail="ต้องระบุคู่สัญญาอย่างน้อย 2 ฝ่าย (ผู้ให้เช่า/ตัวแทน และ ผู้เช่า) ก่อนส่งลงนาม",
            )

        if contract.get("document_type") == "BOOKING":
            active_booking = conn.execute(
                """
                SELECT id
                FROM contracts
                WHERE property_id = %s
                  AND document_type = 'BOOKING'
                  AND status IN ('PENDING_SIGNATURE', 'ACTIVE')
                  AND id <> %s
                LIMIT 1
                """,
                (contract["property_id"], contract_id),
            ).fetchone()
            if active_booking:
                raise AppError(
                    status_code=409,
                    error_code="PROPERTY_ALREADY_BOOKED",
                    detail="ห้อง/ทรัพย์สินนี้มีใบจองที่อยู่ระหว่างดำเนินการหรือมีผลบังคับใช้อยู่แล้ว ไม่สามารถจองซ้อนได้",
                )

            pay_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM contract_payments WHERE contract_id = %s",
                (contract_id,),
            ).fetchone()
            if not pay_count_row or int(pay_count_row["cnt"]) <= 0:
                raise AppError(
                    status_code=422,
                    error_code="BOOKING_PAYMENT_REQUIRED",
                    detail="กรุณาตั้งค่ารายการเงินจอง (contract_payments) อย่างน้อย 1 รายการก่อนส่งใบจองลงนาม",
                )

        updated = conn.execute(
            """
            UPDATE contracts
            SET status = 'PENDING_SIGNATURE', updated_at = NOW()
            WHERE id = %s
            RETURNING *
            """,
            (contract_id,),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="CONTRACT_SUBMITTED",
            request=request,
            metadata={"previous_status": contract["status"], "new_status": "PENDING_SIGNATURE"},
        )
        conn.commit()
        return ContractOut.model_validate(updated)

    @application.post(
        "/api/v1/contracts/{contract_id}/void",
        response_model=ContractOut,
        tags=["Contracts"],
    )
    def void_contract(
        contract_id: UUID,
        request: Request,
        payload: ContractVoidRequest | None = None,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractOut:
        contract = _require_contract_access(
            conn, contract_id, principal, require_owner=True
        )
        if contract["status"] == "VOID":
            raise AppError(
                status_code=409,
                error_code="CONTRACT_ALREADY_VOID",
                detail="สัญญานี้ถูกยกเลิกแล้ว",
            )

        updated = conn.execute(
            """
            UPDATE contracts
            SET
                status = 'VOID',
                identity_purge_after = NOW() + INTERVAL '7 days',
                updated_at = NOW()
            WHERE id = %s
            RETURNING *
            """,
            (contract_id,),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="CONTRACT_VOIDED",
            request=request,
            metadata={
                "previous_status": contract["status"],
                "reason": payload.reason if payload else None,
                "identity_purge_after": updated["identity_purge_after"].isoformat()
                if updated and updated.get("identity_purge_after")
                else None,
            },
        )
        conn.commit()
        return ContractOut.model_validate(updated)

    @application.post(
        "/api/v1/contracts/{contract_id}/expire",
        response_model=ContractOut,
        tags=["Contracts"],
    )
    def expire_booking_contract(
        contract_id: UUID,
        request: Request,
        payload: ContractExpireRequest | None = None,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractOut:
        """Close an expired or forfeited BOOKING to release the property lock for new bookings."""
        contract = _require_landlord_or_agent_access(conn, contract_id, principal)
        if str(contract.get("document_type") or "LEASE").upper() != "BOOKING":
            raise AppError(
                status_code=422,
                error_code="ONLY_BOOKING_CAN_EXPIRE",
                detail="สามารถปิดใบจองหมดอายุหรือริบเงินจองได้เฉพาะเอกสารประเภทใบจอง (BOOKING) เท่านั้น",
            )
        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"ไม่สามารถปิดใบจองจากสถานะ '{contract['status']}' ได้",
            )

        target_status = payload.resolved_status() if payload else "EXPIRED"
        reason = (payload.reason or "").strip() or None if payload else None

        updated = conn.execute(
            """
            UPDATE contracts
            SET
                status = %s,
                identity_purge_after = COALESCE(identity_purge_after, NOW() + INTERVAL '7 days'),
                updated_at = NOW()
            WHERE id = %s
            RETURNING *
            """,
            (target_status, contract_id),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="BOOKING_FORFEITED" if target_status == "FORFEITED" else "BOOKING_EXPIRED",
            request=request,
            metadata={
                "previous_status": contract["status"],
                "new_status": target_status,
                "reason": reason,
            },
        )
        conn.commit()
        return ContractOut.model_validate(updated)

    # -----------------------------------------------------------------------
    # 4. PDPA Consents
    # -----------------------------------------------------------------------

    @application.post(
        "/api/v1/contracts/{contract_id}/consents",
        response_model=ConsentOut,
        status_code=status.HTTP_201_CREATED,
        tags=["PDPA Consents"],
    )
    def record_pdpa_consent(
        contract_id: UUID,
        payload: ConsentCreate,
        request: Request,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ConsentOut:
        if not principal.is_user:
            raise AppError(
                status_code=403,
                error_code="USER_TOKEN_REQUIRED",
                detail="Recording PDPA consent requires an authenticated user account.",
            )
        _require_contract_access(conn, contract_id, principal, allow_guest=False)

        row = conn.execute(
            """
            INSERT INTO pdpa_consents (
                user_id,
                contract_id,
                purpose,
                consent_version,
                consented,
                ip_address,
                user_agent
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                principal.user_id,
                contract_id,
                payload.purpose,
                payload.consent_version,
                payload.consented,
                extract_client_ip(request),
                extract_user_agent(request),
            ),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="PDPA_CONSENT_RECORDED",
            request=request,
            metadata={
                "consent_id": str(row["id"]),
                "purpose": payload.purpose,
                "consent_version": payload.consent_version,
                "consented": payload.consented,
            },
        )
        conn.commit()
        return ConsentOut.model_validate(row)

    # -----------------------------------------------------------------------
    # 5. Synchronous In-Memory Attachments Pipeline
    # -----------------------------------------------------------------------

    @application.post(
        "/api/v1/contracts/{contract_id}/attachments",
        response_model=AttachmentOut,
        status_code=status.HTTP_201_CREATED,
        tags=["Attachments"],
    )
    async def upload_attachment(
        contract_id: UUID,
        request: Request,
        file: UploadFile = File(...),
        category: AttachmentCategory = Form(...),
        room_tag: str | None = Form(default=None, max_length=80),
        caption: str | None = Form(default=None, max_length=100),
        sort_order: int | None = Form(default=None, ge=0),
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> AttachmentOut:
        current_cfg = get_settings()

        # Step 1: Verify access & prevent IDOR (block guest signers even if party.user_id is set)
        if not principal.is_user:
            raise AppError(
                status_code=403,
                error_code="USER_TOKEN_REQUIRED",
                detail="Uploading attachments requires an authenticated user account.",
            )
        contract = _require_contract_access(conn, contract_id, principal, allow_guest=False)

        # Step 2: Check lock & contract state BEFORE consuming CPU/RAM on image processing
        if contract["is_locked"]:
            raise AppError(
                status_code=403,
                error_code="CONTRACT_LOCKED",
                detail="สัญญานี้ถูกล็อกแล้วหลังจากมีการลงนาม ไม่สามารถอัปโหลดรูปภาพเพิ่มได้",
            )
        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot upload attachments to contract in '{contract['status']}' status.",
            )

        # Step 3: Pre-check 50-photo quota (DB trigger P0002 + FOR UPDATE enforces atomically later)
        count_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM contract_attachments WHERE contract_id = %s",
            (contract_id,),
        ).fetchone()
        if (count_row["cnt"] if count_row else 0) >= current_cfg.max_photos_per_contract:
            raise AppError(
                status_code=422,
                error_code="ATTACHMENT_LIMIT_REACHED",
                detail="จำนวนรูปภาพแนบครบโควตาสูงสุด 50 รูปต่อสัญญาแล้ว",
            )

        # Step 4: Require active PDPA consent for IDENTITY_OWNERSHIP documents
        if category == "IDENTITY_OWNERSHIP":
            consent_row = conn.execute(
                """
                SELECT id
                FROM pdpa_consents
                WHERE user_id = %s
                  AND contract_id = %s
                  AND consented = TRUE
                  AND revoked_at IS NULL
                LIMIT 1
                """,
                (principal.user_id, contract_id),
            ).fetchone()
            if not consent_row:
                raise AppError(
                    status_code=422,
                    error_code="PDPA_CONSENT_REQUIRED",
                    detail="กรุณาบันทึกความยินยอม PDPA ก่อนอัปโหลดเอกสารแสดงตัวตนหรือกรรมสิทธิ์",
                )

        # Step 5: Stream raw upload bytes in memory with hard 10 MB ceiling (no tmp/uploads/)
        raw_bytes = await _read_upload_limited(file, max_bytes=current_cfg.max_upload_bytes)
        await file.close()

        contract_code = _get_contract_code(contract, contract_id)

        # Step 6: Synchronous in-memory image validation, EXIF strip, resize & Thai watermarking
        try:
            processed = await run_in_threadpool(
                process_image,
                raw_bytes,
                category=category,
                contract_code=contract_code,
                max_upload_bytes=current_cfg.max_upload_bytes,
            )
        except ImageValidationError as exc:
            if exc.error_code == "UNSUPPORTED_IMAGE_TYPE":
                raise ImageValidationError(
                    exc.detail,
                    error_code="INVALID_FILE_SIGNATURE",
                    status_code=422,
                ) from exc
            raise
        # Release raw upload buffer immediately to conserve 512 MB RAM
        del raw_bytes

        # Step 7: Upload processed JPEG bytes to Private Storage
        attachment_id = uuid4()
        storage_key = (
            f"contracts/{contract_id}/attachments/{category.lower()}/{attachment_id}.jpg"
        )
        await run_in_threadpool(
            storage.upload_bytes,
            storage_key,
            processed.data,
            content_type=processed.mime_type,
            upsert=False,
        )

        # Step 8: Insert metadata with FOR UPDATE lock; rollback & purge orphan storage object on any DB/Trigger error
        try:
            lock_row = conn.execute(
                "SELECT is_locked FROM contracts WHERE id = %s FOR UPDATE",
                (contract_id,),
            ).fetchone()
            if not lock_row:
                raise AppError(
                    status_code=404,
                    error_code="CONTRACT_NOT_FOUND",
                    detail="Contract not found.",
                )

            resolved_sort_order = sort_order
            if resolved_sort_order is None:
                order_row = conn.execute(
                    """
                    SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order
                    FROM contract_attachments
                    WHERE contract_id = %s AND category = %s
                    """,
                    (contract_id, category),
                ).fetchone()
                resolved_sort_order = int(order_row["next_order"]) if order_row else 0

            inserted = conn.execute(
                """
                INSERT INTO contract_attachments (
                    id,
                    contract_id,
                    uploaded_by,
                    category,
                    room_tag,
                    caption,
                    sort_order,
                    processed_storage_key,
                    mime_type,
                    file_size_bytes,
                    has_watermark,
                    captured_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    attachment_id,
                    contract_id,
                    principal.user_id,
                    category,
                    room_tag.strip() if room_tag else None,
                    caption.strip() if caption else None,
                    resolved_sort_order,
                    storage_key,
                    processed.mime_type,
                    processed.file_size_bytes,
                    processed.has_watermark,
                    processed.captured_at,
                ),
            ).fetchone()

            _write_audit_log(
                conn,
                contract_id=contract_id,
                principal=principal,
                event_type="ATTACHMENT_UPLOADED",
                request=request,
                metadata={
                    "attachment_id": str(attachment_id),
                    "category": category,
                    "file_size_bytes": processed.file_size_bytes,
                    "width": processed.width,
                    "height": processed.height,
                    "has_watermark": processed.has_watermark,
                },
            )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            # Immediately remove orphan file from Private Storage
            try:
                await run_in_threadpool(storage.delete_object, storage_key)
            except Exception as cleanup_exc:
                logger.error(
                    "Failed to delete orphan storage object '%s' after DB error: %s",
                    storage_key,
                    cleanup_exc,
                )
            raise

        return AttachmentOut.model_validate(inserted)

    @application.patch(
        "/api/v1/contracts/{contract_id}/attachments/reorder",
        response_model=AttachmentReorderResponse,
        tags=["Attachments"],
    )
    def reorder_attachments(
        contract_id: UUID,
        payload: AttachmentReorderRequest,
        request: Request,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> AttachmentReorderResponse:
        contract = _require_contract_access(
            conn, contract_id, principal, allow_guest=False
        )
        if contract["is_locked"]:
            raise AppError(
                status_code=403,
                error_code="CONTRACT_LOCKED",
                detail="สัญญานี้ถูกล็อกแล้ว ไม่สามารถจัดเรียงรูปภาพได้",
            )

        requested_ids = [item.attachment_id for item in payload.items]
        existing_rows = conn.execute(
            """
            SELECT id
            FROM contract_attachments
            WHERE contract_id = %s AND id = ANY(%s)
            """,
            (contract_id, requested_ids),
        ).fetchall()
        found_ids = {r["id"] for r in existing_rows}
        missing = [str(aid) for aid in requested_ids if aid not in found_ids]
        if missing:
            raise AppError(
                status_code=404,
                error_code="ATTACHMENT_NOT_FOUND",
                detail=f"Attachments not found in this contract: {', '.join(missing)}",
            )

        for item in payload.items:
            conn.execute(
                """
                UPDATE contract_attachments
                SET sort_order = %s, updated_at = NOW()
                WHERE id = %s AND contract_id = %s
                """,
                (item.sort_order, item.attachment_id, contract_id),
            )

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="ATTACHMENTS_REORDERED",
            request=request,
            metadata={"count": len(payload.items)},
        )
        conn.commit()

        rows = conn.execute(
            """
            SELECT *
            FROM contract_attachments
            WHERE contract_id = %s
            ORDER BY category ASC, sort_order ASC, created_at ASC
            """,
            (contract_id,),
        ).fetchall()
        return AttachmentReorderResponse(
            items=[AttachmentOut.model_validate(r) for r in rows]
        )

    @application.delete(
        "/api/v1/contracts/{contract_id}/attachments/{attachment_id}",
        response_model=AttachmentDeleteResponse,
        tags=["Attachments"],
    )
    async def delete_attachment(
        contract_id: UUID,
        attachment_id: UUID,
        request: Request,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> AttachmentDeleteResponse:
        contract = _require_contract_access(
            conn, contract_id, principal, allow_guest=False
        )
        if contract["is_locked"]:
            raise AppError(
                status_code=403,
                error_code="CONTRACT_LOCKED",
                detail="สัญญานี้ถูกล็อกแล้ว ไม่สามารถลบรูปภาพได้",
            )

        # Lock parent row & delete metadata first (DB trigger P0001 prevents race)
        conn.execute(
            "SELECT is_locked FROM contracts WHERE id = %s FOR UPDATE",
            (contract_id,),
        ).fetchone()

        target = conn.execute(
            """
            DELETE FROM contract_attachments
            WHERE id = %s AND contract_id = %s
            RETURNING id, category, processed_storage_key, is_purged
            """,
            (attachment_id, contract_id),
        ).fetchone()

        if not target:
            conn.rollback()
            raise AppError(
                status_code=404,
                error_code="ATTACHMENT_NOT_FOUND",
                detail="Attachment not found.",
            )

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="ATTACHMENT_DELETED",
            request=request,
            metadata={
                "attachment_id": str(attachment_id),
                "category": target["category"],
            },
        )
        conn.commit()

        # Delete from Private Storage only AFTER DB commit succeeds
        if not target["is_purged"] and target["processed_storage_key"]:
            try:
                await run_in_threadpool(
                    storage.delete_object, target["processed_storage_key"]
                )
            except Exception as exc:
                logger.error(
                    "Deleted attachment %s in DB, but failed to delete storage key '%s': %s",
                    attachment_id,
                    target["processed_storage_key"],
                    exc,
                )

        return AttachmentDeleteResponse(deleted=True, attachment_id=attachment_id)

    @application.post(
        "/api/v1/contracts/{contract_id}/attachments/signed-urls",
        response_model=SignedUrlBatchResponse,
        tags=["Attachments"],
    )
    async def create_attachment_signed_urls(
        contract_id: UUID,
        response: Response,
        payload: SignedUrlBatchRequest | None = None,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> SignedUrlBatchResponse:
        _require_contract_access(conn, contract_id, principal)
        current_cfg = get_settings()
        ttl = current_cfg.signed_url_ttl_seconds

        if payload and payload.attachment_ids:
            rows = conn.execute(
                """
                SELECT id, category, processed_storage_key, is_purged
                FROM contract_attachments
                WHERE contract_id = %s AND id = ANY(%s)
                ORDER BY category ASC, sort_order ASC, created_at ASC
                """,
                (contract_id, payload.attachment_ids),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, category, processed_storage_key, is_purged
                FROM contract_attachments
                WHERE contract_id = %s
                ORDER BY category ASC, sort_order ASC, created_at ASC
                """,
                (contract_id,),
            ).fetchall()

        signed_items: list[SignedUrlItem] = []
        for row in rows:
            if row["is_purged"]:
                signed_items.append(
                    SignedUrlItem(
                        attachment_id=row["id"],
                        category=row["category"],
                        is_purged=True,
                        url=None,
                        expires_in=0,
                    )
                )
            else:
                signed_url = await run_in_threadpool(
                    storage.create_signed_url,
                    row["processed_storage_key"],
                    expires_in=ttl,
                )
                signed_items.append(
                    SignedUrlItem(
                        attachment_id=row["id"],
                        category=row["category"],
                        is_purged=False,
                        url=signed_url,
                        expires_in=ttl,
                    )
                )

        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return SignedUrlBatchResponse(items=signed_items, expires_in=ttl)

    # -----------------------------------------------------------------------
    # 6. Audit Logs
    # -----------------------------------------------------------------------

    @application.get(
        "/api/v1/contracts/{contract_id}/audit-logs",
        response_model=AuditLogListResponse,
        tags=["Audit Logs"],
    )
    def list_audit_logs(
        contract_id: UUID,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> AuditLogListResponse:
        _require_contract_access(conn, contract_id, principal)

        total_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM contract_audit_logs WHERE contract_id = %s",
            (contract_id,),
        ).fetchone()
        rows = conn.execute(
            """
            SELECT *
            FROM contract_audit_logs
            WHERE contract_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            (contract_id, limit, offset),
        ).fetchall()

        return AuditLogListResponse(
            items=[_serialize_audit_row(r) for r in rows],
            total=int(total_row["cnt"]) if total_row else 0,
        )

    # -----------------------------------------------------------------------
    # 7. Direct Atomic E-Signature (Scoped Signing Link — No OTP)
    # -----------------------------------------------------------------------

    @application.post(
        "/api/v1/contracts/{contract_id}/sign",
        response_model=SignContractResponse,
        tags=["Signing"],
    )
    async def sign_contract(
        contract_id: UUID,
        payload: SignContractRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> SignContractResponse:
        if not payload.accepted_terms:
            raise AppError(
                status_code=422,
                error_code="TERMS_NOT_ACCEPTED",
                detail="กรุณายอมรับข้อตกลงและเงื่อนไขแห่งสัญญาก่อนลงนาม",
            )

        # Validate PNG signature (magic bytes \x89PNG\r\n\x1a\n + <= 2 MB) before acquiring DB lock
        sig_bytes = _decode_and_validate_signature_png(payload.resolved_signature_base64())

        uploaded_signature_key: str | None = None
        all_parties_signed = False
        verification_method = (
            "SCOPED_LINK_ESIGN" if principal.is_guest_signer else "ACCOUNT_ESIGN"
        )

        try:
            # Step 1: Lock contract row atomically inside a single transaction
            contract = conn.execute(
                "SELECT * FROM contracts WHERE id = %s FOR UPDATE",
                (contract_id,),
            ).fetchone()
            if not contract:
                raise AppError(
                    status_code=404,
                    error_code="CONTRACT_NOT_FOUND",
                    detail="Contract not found.",
                )

            _verify_contract_access_on_row(conn, contract, principal)

            if contract["status"] != "PENDING_SIGNATURE":
                raise AppError(
                    status_code=409,
                    error_code="INVALID_CONTRACT_STATE",
                    detail="สามารถลงนามได้เฉพาะสัญญาที่มีสถานะรอลงนาม (PENDING_SIGNATURE) เท่านั้น",
                )

            party = _resolve_signing_party(
                conn,
                contract_id=contract_id,
                principal=principal,
                requested_party_id=payload.party_id,
            )
            if party["sign_status"] == "SIGNED":
                raise AppError(
                    status_code=409,
                    error_code="ALREADY_SIGNED",
                    detail="ท่านได้ลงนามในสัญญาฉบับนี้เรียบร้อยแล้ว",
                )

            _ensure_signing_order_ready(conn, contract_id=contract_id, party=party)

            # Guest signers are strictly forbidden from verifying payment slips on behalf of the owner
            if principal.is_guest_signer and payload.verify_payment_now:
                raise AppError(
                    status_code=403,
                    error_code="FORBIDDEN",
                    detail="Guest signer token cannot verify payments on behalf of the landlord.",
                )

            # Booking flow guard: When contract_payments exist on a BOOKING, LANDLORD/AGENT
            # can sign only after a payment slip is VERIFIED (or atomically verify an uploaded
            # slip when `verify_payment_now=True` by an authenticated owner/landlord).
            payment_to_verify_now: dict[str, Any] | None = None
            if (
                str(contract.get("document_type") or "LEASE").upper() == "BOOKING"
                and str(party.get("role") or "").upper() in {"LANDLORD", "AGENT"}
            ):
                booking_payments = conn.execute(
                    """
                    SELECT *
                    FROM contract_payments
                    WHERE contract_id = %s
                    ORDER BY created_at ASC
                    """,
                    (contract_id,),
                ).fetchall()
                if booking_payments:
                    booking_fee_rows = [
                        p
                        for p in booking_payments
                        if str(p.get("purpose") or "").upper() == "BOOKING_FEE"
                    ]
                    target_payments = booking_fee_rows or booking_payments
                    has_verified = any(
                        str(p.get("payment_status") or "").upper() == "VERIFIED"
                        for p in target_payments
                    )
                    if not has_verified:
                        if payload.verify_payment_now:
                            slip_candidates = [
                                p
                                for p in target_payments
                                if str(p.get("payment_status") or "").upper() == "SLIP_UPLOADED"
                                and p.get("slip_storage_key")
                            ]
                            if not slip_candidates:
                                raise AppError(
                                    status_code=409,
                                    error_code="BOOKING_PAYMENT_NOT_VERIFIED",
                                    detail="ไม่พบสลิปโอนเงินจองที่แนบไว้ในระบบ ไม่สามารถยืนยันรับเงินพร้อมลงนามได้",
                                )
                            payment_to_verify_now = slip_candidates[-1]
                        else:
                            raise AppError(
                                status_code=409,
                                error_code="BOOKING_PAYMENT_NOT_VERIFIED",
                                detail="กรุณาตรวจสอบและยืนยันสลิปโอนเงินจอง (VERIFIED) ก่อนลงนามรับจอง",
                            )

            # Step 2: If verify_payment_now=True on a BOOKING with uploaded slip, atomically mark VERIFIED
            if payment_to_verify_now is not None:
                verifier_user_id = (
                    principal.user_id
                    or party.get("user_id")
                    or contract["created_by"]
                )
                verified_pay = conn.execute(
                    """
                    UPDATE contract_payments
                    SET
                        payment_status = 'VERIFIED',
                        verified_by = %s,
                        verified_at = NOW(),
                        rejection_reason = NULL,
                        updated_at = NOW()
                    WHERE id = %s AND contract_id = %s
                    RETURNING *
                    """,
                    (verifier_user_id, payment_to_verify_now["id"], contract_id),
                ).fetchone()
                _write_audit_log(
                    conn,
                    contract_id=contract_id,
                    principal=principal,
                    actor_party_id=party["id"],
                    event_type="PAYMENT_VERIFIED",
                    request=request,
                    metadata={
                        "payment_id": str(payment_to_verify_now["id"]),
                        "purpose": verified_pay["purpose"] if verified_pay else payment_to_verify_now["purpose"],
                        "amount": str(verified_pay["amount"] if verified_pay else payment_to_verify_now["amount"]),
                        "verified_during_signing": True,
                    },
                )

            # Step 3: Upload verified signature PNG to Private Storage (deleted on rollback)
            signature_key = (
                f"contracts/{contract_id}/signatures/{party['id']}_{uuid4().hex[:8]}.png"
            )
            await run_in_threadpool(
                storage.upload_bytes,
                signature_key,
                sig_bytes,
                content_type="image/png",
                upsert=False,
            )
            del sig_bytes
            uploaded_signature_key = signature_key

            # Step 4: Mark party SIGNED (trigger auto-locks contracts.is_locked = TRUE)
            signed_party = conn.execute(
                """
                UPDATE contract_parties
                SET
                    sign_status = 'SIGNED',
                    signature_storage_key = %s,
                    signed_at = NOW(),
                    signed_ip = %s,
                    signed_user_agent = %s,
                    verification_method = %s,
                    updated_at = NOW()
                WHERE id = %s AND contract_id = %s
                RETURNING *
                """,
                (
                    signature_key,
                    extract_client_ip(request),
                    extract_user_agent(request),
                    verification_method,
                    party["id"],
                    contract_id,
                ),
            ).fetchone()

            # Step 5: Write PARTY_SIGNED audit log
            _write_audit_log(
                conn,
                contract_id=contract_id,
                principal=principal,
                actor_party_id=party["id"],
                event_type="PARTY_SIGNED",
                request=request,
                metadata={
                    "party_id": str(party["id"]),
                    "role": party["role"],
                    "signing_order": party["signing_order"],
                    "verification_method": verification_method,
                    "signature_storage_key": signature_key,
                },
            )

            # Step 6: If all parties have signed, set pdf_status = 'GENERATING' in the SAME transaction
            rem_row = conn.execute(
                """
                SELECT COUNT(*) AS remaining
                FROM contract_parties
                WHERE contract_id = %s AND sign_status <> 'SIGNED'
                """,
                (contract_id,),
            ).fetchone()
            remaining = int(rem_row["remaining"]) if rem_row else 0

            if remaining == 0:
                all_parties_signed = True
                updated_contract = conn.execute(
                    """
                    UPDATE contracts
                    SET
                        pdf_status = 'GENERATING',
                        pdf_error_message = NULL,
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING status, is_locked, pdf_status
                    """,
                    (contract_id,),
                ).fetchone()
            else:
                updated_contract = conn.execute(
                    "SELECT status, is_locked, pdf_status FROM contracts WHERE id = %s",
                    (contract_id,),
                ).fetchone()

            # Step 7: Commit transaction FIRST before scheduling any background PDF task
            conn.commit()
            uploaded_signature_key = None
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            if uploaded_signature_key:
                try:
                    await run_in_threadpool(storage.delete_object, uploaded_signature_key)
                except Exception as cleanup_exc:
                    logger.error(
                        "Failed to delete orphan signature '%s' after rollback: %s",
                        uploaded_signature_key,
                        cleanup_exc,
                    )
            raise

        # Strictly AFTER conn.commit() succeeds: enqueue background PDF generation
        if all_parties_signed:
            background_tasks.add_task(generate_contract_pdf_background, str(contract_id))

        return SignContractResponse(
            party=ContractPartyOut.model_validate(signed_party),
            contract_id=contract_id,
            contract_status=updated_contract["status"] if updated_contract else contract["status"],
            is_locked=bool(updated_contract["is_locked"]) if updated_contract else True,
            all_parties_signed=all_parties_signed,
            pdf_status=updated_contract["pdf_status"] if updated_contract else contract["pdf_status"],
        )

    # -----------------------------------------------------------------------
    # 8. Phase 3: PDF Polling Status, Signed URL & Retry
    # -----------------------------------------------------------------------

    @application.get(
        "/api/v1/contracts/{contract_id}/pdf/status",
        response_model=PdfStatusResponse,
        tags=["PDF"],
    )
    def get_contract_pdf_status(
        contract_id: UUID,
        response: Response,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> PdfStatusResponse:
        contract = _require_contract_access(conn, contract_id, principal)
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return PdfStatusResponse(
            contract_id=contract["id"],
            contract_status=contract["status"],
            pdf_status=contract["pdf_status"],
            pdf_error_message=contract.get("pdf_error_message"),
            final_pdf_sha256=contract.get("final_pdf_sha256"),
            total_pdf_pages=contract.get("total_pdf_pages"),
        )

    @application.get(
        "/api/v1/contracts/{contract_id}/pdf/signed-url",
        response_model=PdfSignedUrlResponse,
        tags=["PDF"],
    )
    async def get_contract_pdf_signed_url(
        contract_id: UUID,
        response: Response,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> PdfSignedUrlResponse:
        contract = _require_contract_access(conn, contract_id, principal)
        if contract["pdf_status"] != "COMPLETED" or not contract.get("final_pdf_storage_key"):
            raise AppError(
                status_code=409,
                error_code="PDF_NOT_READY",
                detail=f"ไฟล์ PDF ของสัญญายังไม่พร้อมดาวน์โหลด (สถานะปัจจุบัน: {contract['pdf_status']})",
            )

        current_cfg = get_settings()
        ttl = current_cfg.signed_url_ttl_seconds
        signed_url = await run_in_threadpool(
            storage.create_signed_url,
            contract["final_pdf_storage_key"],
            expires_in=ttl,
        )

        contract_code = _get_contract_code(contract, contract_id)
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return PdfSignedUrlResponse(
            contract_id=contract["id"],
            url=signed_url,
            expires_in=ttl,
            sha256=contract.get("final_pdf_sha256"),
            total_pages=contract.get("total_pdf_pages"),
            filename=f"{contract_code}.pdf",
        )

    @application.post(
        "/api/v1/contracts/{contract_id}/pdf/retry",
        response_model=PdfStatusResponse,
        tags=["PDF"],
    )
    def retry_contract_pdf(
        contract_id: UUID,
        request: Request,
        background_tasks: BackgroundTasks,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> PdfStatusResponse:
        contract = conn.execute(
            "SELECT * FROM contracts WHERE id = %s FOR UPDATE",
            (contract_id,),
        ).fetchone()
        if not contract:
            raise AppError(
                status_code=404,
                error_code="CONTRACT_NOT_FOUND",
                detail="Contract not found.",
            )

        _verify_contract_access_on_row(conn, contract, principal)

        if contract["pdf_status"] == "COMPLETED" or contract.get("final_pdf_storage_key"):
            raise AppError(
                status_code=409,
                error_code="PDF_ALREADY_COMPLETED",
                detail="ไฟล์ PDF ของสัญญาถูกสร้างเสร็จสมบูรณ์แล้ว (Write-Once)",
            )
        if contract["pdf_status"] == "GENERATING":
            raise AppError(
                status_code=409,
                error_code="PDF_ALREADY_GENERATING",
                detail="ระบบกำลังสร้างไฟล์ PDF ของสัญญานี้อยู่ กรุณารอสักครู่",
            )
        if contract["pdf_status"] != "FAILED":
            raise AppError(
                status_code=409,
                error_code="PDF_RETRY_NOT_ALLOWED",
                detail="สามารถสั่งสร้าง PDF ใหม่ได้เฉพาะกรณีที่สถานะเป็น FAILED เท่านั้น",
            )

        rem_row = conn.execute(
            """
            SELECT COUNT(*) AS remaining
            FROM contract_parties
            WHERE contract_id = %s AND sign_status <> 'SIGNED'
            """,
            (contract_id,),
        ).fetchone()
        if rem_row and int(rem_row["remaining"]) > 0:
            raise AppError(
                status_code=409,
                error_code="PARTIES_NOT_ALL_SIGNED",
                detail="คู่สัญญายังลงนามไม่ครบทุกฝ่าย ไม่สามารถสร้างไฟล์ PDF ได้",
            )

        updated = conn.execute(
            """
            UPDATE contracts
            SET
                pdf_status = 'GENERATING',
                pdf_error_message = NULL,
                updated_at = NOW()
            WHERE id = %s
            RETURNING *
            """,
            (contract_id,),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="PDF_RETRY_REQUESTED",
            request=request,
            metadata={"previous_error": contract.get("pdf_error_message")},
        )
        conn.commit()

        # Enqueue background PDF task strictly AFTER conn.commit()
        background_tasks.add_task(generate_contract_pdf_background, str(contract_id))

        return PdfStatusResponse(
            contract_id=updated["id"],
            contract_status=updated["status"],
            pdf_status=updated["pdf_status"],
            pdf_error_message=updated.get("pdf_error_message"),
            final_pdf_sha256=updated.get("final_pdf_sha256"),
            total_pdf_pages=updated.get("total_pdf_pages"),
        )

    # -----------------------------------------------------------------------
    # 9. Manual PDPA Identity Purge (Owner-Only, Terminal Contracts)
    # -----------------------------------------------------------------------

    @application.post(
        "/api/v1/contracts/{contract_id}/purge-identity",
        response_model=PurgeIdentityResponse,
        tags=["PDPA"],
    )
    async def purge_contract_identity_attachments(
        contract_id: UUID,
        request: Request,
        response: Response,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> PurgeIdentityResponse:
        # Lock contract row atomically and enforce owner-only access
        contract = conn.execute(
            "SELECT * FROM contracts WHERE id = %s FOR UPDATE",
            (contract_id,),
        ).fetchone()
        if not contract:
            raise AppError(
                status_code=404,
                error_code="CONTRACT_NOT_FOUND",
                detail="Contract not found.",
            )
        if contract["created_by"] != principal.user_id:
            raise AppError(
                status_code=403,
                error_code="FORBIDDEN",
                detail="Only the contract owner can purge identity attachments.",
            )

        if contract["status"] not in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=(
                    "สามารถลบเอกสารยืนยันตัวตนตาม PDPA ได้เฉพาะสัญญาที่สิ้นสุดหรือยกเลิกแล้ว "
                    "(ENDED, VOID, EXPIRED, FORFEITED) เท่านั้น"
                ),
            )

        targets = conn.execute(
            """
            SELECT id, processed_storage_key
            FROM contract_attachments
            WHERE contract_id = %s
              AND category = 'IDENTITY_OWNERSHIP'
              AND is_purged = FALSE
            ORDER BY sort_order ASC, created_at ASC
            """,
            (contract_id,),
        ).fetchall()

        purged_ids: list[UUID] = []
        storage_deleted = 0
        for row in targets:
            key = row.get("processed_storage_key")
            if key:
                await run_in_threadpool(storage.delete_object, key)
                storage_deleted += 1

            # Update ONLY is_purged + purged_at (+ updated_at) to satisfy trg_guard_contract_attachments
            # PDPA purge exception even when contracts.is_locked = TRUE
            conn.execute(
                """
                UPDATE contract_attachments
                SET
                    is_purged = TRUE,
                    purged_at = NOW(),
                    updated_at = NOW()
                WHERE id = %s AND contract_id = %s
                """,
                (row["id"], contract_id),
            )
            purged_ids.append(row["id"])

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="PDPA_IDENTITY_PURGED",
            request=request,
            metadata={
                "contract_status": contract["status"],
                "purged_count": len(purged_ids),
                "storage_objects_deleted": storage_deleted,
                "attachment_ids": [str(aid) for aid in purged_ids],
                "mode": "manual",
            },
        )
        conn.commit()

        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return PurgeIdentityResponse(
            contract_id=contract_id,
            contract_status=contract["status"],
            purged_count=len(purged_ids),
            storage_objects_deleted=storage_deleted,
            purged_attachment_ids=purged_ids,
        )

    # -----------------------------------------------------------------------
    # 10. Scoped Signing Link, PromptPay EMVCo Payments & Convert-to-Lease
    # -----------------------------------------------------------------------

    def _issue_party_invite_or_guest_link(
        *,
        contract_id: UUID,
        party_id: UUID,
        request: Request,
        payload: GuestSignerLinkRequest | None,
        principal: AuthPrincipal,
        conn: psycopg.Connection[dict[str, Any]],
        prefer_pwa_invite_url: bool,
    ) -> GuestSignerLinkResponse:
        contract = _require_contract_access(
            conn, contract_id, principal, require_owner=True
        )
        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot issue guest link for contract in '{contract['status']}' status.",
            )

        party = conn.execute(
            """
            SELECT *
            FROM contract_parties
            WHERE id = %s AND contract_id = %s
            """,
            (party_id, contract_id),
        ).fetchone()
        if not party:
            raise AppError(
                status_code=404,
                error_code="PARTY_NOT_FOUND",
                detail="ไม่พบคู่สัญญาที่ระบุในเอกสารฉบับนี้",
            )

        current_cfg = get_settings()
        ttl_minutes = (
            payload.expires_minutes
            if payload and payload.expires_minutes is not None
            else current_cfg.signing_link_expire_minutes
        )
        token = create_guest_signer_token(
            contract_id=contract_id,
            party_id=party["id"],
            role=party["role"],
            signer_email=party["signer_email"],
            expires_minutes=ttl_minutes,
        )

        default_target = (
            "payment"
            if str(contract.get("document_type") or "LEASE").upper() == "BOOKING"
            else "sign"
        )
        target_path = (
            payload.target_path if payload and payload.target_path else default_target
        )
        invite_url = f"/?sign_token={token}"
        request_base = str(request.base_url).rstrip("/")
        full_invite_url = f"{request_base}{invite_url}"

        if prefer_pwa_invite_url:
            guest_url = invite_url
        else:
            guest_url = (
                f"{request_base}/contracts/{contract_id}/{target_path}?signer_token={token}"
            )

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            actor_party_id=party["id"],
            event_type="GUEST_SIGNER_LINK_ISSUED",
            request=request,
            metadata={
                "party_id": str(party["id"]),
                "role": party["role"],
                "scope": "SIGN_PARTY",
                "target_path": target_path,
                "expires_in_minutes": ttl_minutes,
            },
        )
        conn.commit()

        return GuestSignerLinkResponse(
            party_id=party["id"],
            contract_id=contract_id,
            role=party["role"],
            scope="SIGN_PARTY",
            signer_name=party["signer_name"],
            signer_email=party["signer_email"],
            token=token,
            expires_in_minutes=ttl_minutes,
            invite_url=invite_url,
            full_invite_url=full_invite_url,
            guest_url=guest_url,
        )

    @application.post(
        "/api/v1/contracts/{contract_id}/parties/{party_id}/invite-link",
        response_model=GuestSignerLinkResponse,
        tags=["Booking & Payments"],
    )
    def issue_party_invite_link(
        contract_id: UUID,
        party_id: UUID,
        request: Request,
        payload: GuestSignerLinkRequest | None = None,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> GuestSignerLinkResponse:
        return _issue_party_invite_or_guest_link(
            contract_id=contract_id,
            party_id=party_id,
            request=request,
            payload=payload,
            principal=principal,
            conn=conn,
            prefer_pwa_invite_url=True,
        )

    @application.post(
        "/api/v1/contracts/{contract_id}/parties/{party_id}/guest-link",
        response_model=GuestSignerLinkResponse,
        tags=["Booking & Payments"],
    )
    def issue_guest_signer_link(
        contract_id: UUID,
        party_id: UUID,
        request: Request,
        payload: GuestSignerLinkRequest | None = None,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> GuestSignerLinkResponse:
        return _issue_party_invite_or_guest_link(
            contract_id=contract_id,
            party_id=party_id,
            request=request,
            payload=payload,
            principal=principal,
            conn=conn,
            prefer_pwa_invite_url=False,
        )

    @application.post(
        "/api/v1/contracts/{contract_id}/payments",
        response_model=ContractPaymentOut,
        status_code=status.HTTP_201_CREATED,
        tags=["Booking & Payments"],
    )
    def create_contract_payment(
        contract_id: UUID,
        payload: ContractPaymentCreate,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractPaymentOut:
        contract = _require_contract_access(
            conn, contract_id, principal, require_owner=True
        )
        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot create payment for contract in '{contract['status']}' status.",
            )

        cleaned_target: str | None = None
        if payload.promptpay_target and payload.promptpay_target.strip():
            _sub, _enc, normalized = normalize_promptpay_target(payload.promptpay_target)
            cleaned_target = normalized

        row = conn.execute(
            """
            INSERT INTO contract_payments (
                contract_id,
                purpose,
                amount,
                promptpay_target,
                bank_account_info,
                payment_status
            )
            VALUES (%s, %s, %s, %s, %s, 'PENDING')
            RETURNING *
            """,
            (
                contract_id,
                payload.purpose,
                payload.amount,
                cleaned_target,
                Jsonb(payload.bank_account_info),
            ),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=contract_id,
            principal=principal,
            event_type="PAYMENT_CREATED",
            request=request,
            metadata={
                "payment_id": str(row["id"]),
                "purpose": payload.purpose,
                "amount": str(payload.amount),
                "has_promptpay": bool(cleaned_target),
            },
        )
        conn.commit()
        return _serialize_payment_row(row)

    @application.get(
        "/api/v1/contracts/{contract_id}/payments",
        response_model=ContractPaymentListResponse,
        tags=["Booking & Payments"],
    )
    def list_contract_payments(
        contract_id: UUID,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractPaymentListResponse:
        _require_contract_access(conn, contract_id, principal)
        rows = conn.execute(
            """
            SELECT *
            FROM contract_payments
            WHERE contract_id = %s
            ORDER BY created_at ASC
            """,
            (contract_id,),
        ).fetchall()
        items = [_serialize_payment_row(r) for r in rows]
        return ContractPaymentListResponse(items=items, total=len(items))

    @application.get(
        "/api/v1/contracts/{contract_id}/payments/{payment_id}/qr",
        response_model=PromptPayQrResponse,
        tags=["Booking & Payments"],
    )
    @application.get(
        "/api/v1/contracts/{contract_id}/payments/{payment_id}/promptpay-qr",
        response_model=PromptPayQrResponse,
        tags=["Booking & Payments"],
        include_in_schema=True,
    )
    async def get_payment_promptpay_qr(
        contract_id: UUID,
        payment_id: UUID,
        response: Response,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> PromptPayQrResponse:
        _require_contract_access(conn, contract_id, principal)
        payment = conn.execute(
            """
            SELECT *
            FROM contract_payments
            WHERE id = %s AND contract_id = %s
            """,
            (payment_id, contract_id),
        ).fetchone()
        if not payment:
            raise AppError(
                status_code=404,
                error_code="PAYMENT_NOT_FOUND",
                detail="ไม่พบรายการชำระเงินที่ระบุ",
            )

        target = (payment.get("promptpay_target") or "").strip()
        if not target:
            raise AppError(
                status_code=422,
                error_code="PROMPTPAY_TARGET_MISSING",
                detail="รายการชำระเงินนี้ยังไม่ได้ระบุหมายเลขพร้อมเพย์สำหรับสร้าง QR Code",
            )

        # Server-side amount lock: amount is read strictly from DB row
        emvco_payload, qr_data_url = await run_in_threadpool(
            generate_promptpay_qr_data_url,
            target,
            amount=payment["amount"],
        )

        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return PromptPayQrResponse(
            payment_id=payment["id"],
            contract_id=contract_id,
            purpose=payment["purpose"],
            amount=payment["amount"],
            promptpay_target=target,
            promptpay_target_masked=mask_promptpay_target(target),
            bank_account_info=payment.get("bank_account_info") or {},
            payload=emvco_payload,
            qr_image_base64=qr_data_url,
            emvco_payload=emvco_payload,
            qr_png_base64=qr_data_url,
        )

    @application.post(
        "/api/v1/contracts/{contract_id}/payments/{payment_id}/slip",
        response_model=ContractPaymentOut,
        tags=["Booking & Payments"],
    )
    async def upload_payment_slip(
        contract_id: UUID,
        payment_id: UUID,
        request: Request,
        file: UploadFile = File(...),
        transfer_ref_no: str | None = Form(default=None, max_length=100),
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> ContractPaymentOut:
        current_cfg = get_settings()
        contract = _require_contract_access(conn, contract_id, principal)

        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot upload payment slip for contract in '{contract['status']}' status.",
            )

        payment = conn.execute(
            """
            SELECT *
            FROM contract_payments
            WHERE id = %s AND contract_id = %s
            """,
            (payment_id, contract_id),
        ).fetchone()
        if not payment:
            raise AppError(
                status_code=404,
                error_code="PAYMENT_NOT_FOUND",
                detail="ไม่พบรายการชำระเงินที่ระบุ",
            )
        if payment["payment_status"] == "VERIFIED":
            raise AppError(
                status_code=409,
                error_code="PAYMENT_VERIFIED_IMMUTABLE",
                detail="รายการชำระเงินนี้ผ่านการตรวจรับ (VERIFIED) แล้ว ไม่สามารถเปลี่ยนสลิปได้",
            )

        raw_bytes = await _read_upload_limited(file, max_bytes=current_cfg.max_upload_bytes)
        await file.close()

        contract_code = _get_contract_code(contract, contract_id)
        try:
            processed = await run_in_threadpool(
                process_payment_slip,
                raw_bytes,
                contract_code=contract_code,
                max_upload_bytes=current_cfg.max_upload_bytes,
            )
        except ImageValidationError as exc:
            if exc.error_code == "UNSUPPORTED_IMAGE_TYPE":
                raise ImageValidationError(
                    exc.detail,
                    error_code="INVALID_FILE_SIGNATURE",
                    status_code=422,
                ) from exc
            raise
        del raw_bytes

        new_slip_key = f"contracts/{contract_id}/payments/{payment_id}_{uuid4().hex[:8]}.jpg"
        await run_in_threadpool(
            storage.upload_bytes,
            new_slip_key,
            processed.data,
            content_type=processed.mime_type,
            upsert=False,
        )

        old_slip_key: str | None = None
        try:
            locked_pay = conn.execute(
                """
                SELECT *
                FROM contract_payments
                WHERE id = %s AND contract_id = %s
                FOR UPDATE
                """,
                (payment_id, contract_id),
            ).fetchone()
            if not locked_pay:
                raise AppError(
                    status_code=404,
                    error_code="PAYMENT_NOT_FOUND",
                    detail="ไม่พบรายการชำระเงินที่ระบุ",
                )
            if locked_pay["payment_status"] == "VERIFIED":
                raise AppError(
                    status_code=409,
                    error_code="PAYMENT_VERIFIED_IMMUTABLE",
                    detail="รายการชำระเงินนี้ผ่านการตรวจรับ (VERIFIED) แล้ว ไม่สามารถเปลี่ยนสลิปได้",
                )

            old_slip_key = locked_pay.get("slip_storage_key")
            cleaned_ref = transfer_ref_no.strip() if transfer_ref_no and transfer_ref_no.strip() else None

            updated = conn.execute(
                """
                UPDATE contract_payments
                SET
                    slip_storage_key = %s,
                    slip_uploaded_at = NOW(),
                    transfer_ref_no = %s,
                    payment_status = 'SLIP_UPLOADED',
                    rejection_reason = NULL,
                    updated_at = NOW()
                WHERE id = %s AND contract_id = %s
                RETURNING *
                """,
                (new_slip_key, cleaned_ref, payment_id, contract_id),
            ).fetchone()

            _write_audit_log(
                conn,
                contract_id=contract_id,
                principal=principal,
                event_type="PAYMENT_SLIP_UPLOADED",
                request=request,
                metadata={
                    "payment_id": str(payment_id),
                    "purpose": updated["purpose"],
                    "amount": str(updated["amount"]),
                    "transfer_ref_no": cleaned_ref,
                    "file_size_bytes": processed.file_size_bytes,
                },
            )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                await run_in_threadpool(storage.delete_object, new_slip_key)
            except Exception as cleanup_exc:
                logger.error(
                    "Failed to delete orphan slip '%s' after DB error: %s",
                    new_slip_key,
                    cleanup_exc,
                )
            raise

        # Clean up replaced previous slip after DB commit succeeds
        if old_slip_key and old_slip_key != new_slip_key:
            try:
                await run_in_threadpool(storage.delete_object, old_slip_key)
            except Exception as old_exc:
                logger.warning("Failed to delete old slip '%s': %s", old_slip_key, old_exc)

        return _serialize_payment_row(updated)

    @application.get(
        "/api/v1/contracts/{contract_id}/payments/{payment_id}/slip/signed-url",
        response_model=PaymentSlipSignedUrlResponse,
        tags=["Booking & Payments"],
    )
    @application.get(
        "/api/v1/contracts/{contract_id}/payments/{payment_id}/slip-signed-url",
        response_model=PaymentSlipSignedUrlResponse,
        tags=["Booking & Payments"],
        include_in_schema=True,
    )
    async def get_payment_slip_signed_url(
        contract_id: UUID,
        payment_id: UUID,
        response: Response,
        principal: AuthPrincipal = Depends(get_current_principal),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
        storage: PrivateStorageAdapter = Depends(get_storage_adapter),
    ) -> PaymentSlipSignedUrlResponse:
        _require_contract_access(conn, contract_id, principal)
        payment = conn.execute(
            """
            SELECT id, slip_storage_key
            FROM contract_payments
            WHERE id = %s AND contract_id = %s
            """,
            (payment_id, contract_id),
        ).fetchone()
        if not payment:
            raise AppError(
                status_code=404,
                error_code="PAYMENT_NOT_FOUND",
                detail="ไม่พบรายการชำระเงินที่ระบุ",
            )
        if not payment.get("slip_storage_key"):
            raise AppError(
                status_code=404,
                error_code="SLIP_NOT_FOUND",
                detail="ยังไม่มีการแนบสลิปโอนเงินสำหรับรายการนี้",
            )

        current_cfg = get_settings()
        ttl = current_cfg.signed_url_ttl_seconds
        signed_url = await run_in_threadpool(
            storage.create_signed_url,
            payment["slip_storage_key"],
            expires_in=ttl,
        )
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return PaymentSlipSignedUrlResponse(
            payment_id=payment["id"],
            url=signed_url,
            expires_in=ttl,
        )

    @application.post(
        "/api/v1/contracts/{contract_id}/payments/{payment_id}/verify",
        response_model=ContractPaymentOut,
        tags=["Booking & Payments"],
    )
    def verify_or_reject_payment(
        contract_id: UUID,
        payment_id: UUID,
        payload: PaymentVerifyRequest,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ContractPaymentOut:
        contract = _require_landlord_or_agent_access(conn, contract_id, principal)
        if contract["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="INVALID_CONTRACT_STATE",
                detail=f"Cannot verify or reject payment for contract in '{contract['status']}' status.",
            )

        payment = conn.execute(
            """
            SELECT *
            FROM contract_payments
            WHERE id = %s AND contract_id = %s
            FOR UPDATE
            """,
            (payment_id, contract_id),
        ).fetchone()
        if not payment:
            raise AppError(
                status_code=404,
                error_code="PAYMENT_NOT_FOUND",
                detail="ไม่พบรายการชำระเงินที่ระบุ",
            )
        if payment["payment_status"] == "VERIFIED":
            raise AppError(
                status_code=409,
                error_code="PAYMENT_VERIFIED_IMMUTABLE",
                detail="รายการชำระเงินนี้ผ่านการตรวจรับ (VERIFIED) แล้ว ไม่สามารถแก้ไขได้",
            )

        decision = payload.resolved_status()
        if decision == "VERIFIED":
            if not payment.get("slip_storage_key"):
                raise AppError(
                    status_code=422,
                    error_code="SLIP_REQUIRED_FOR_VERIFICATION",
                    detail="ต้องมีการแนบสลิปโอนเงินก่อนจึงจะสามารถยืนยันรับเงิน (VERIFIED) ได้",
                )
            updated = conn.execute(
                """
                UPDATE contract_payments
                SET
                    payment_status = 'VERIFIED',
                    verified_by = %s,
                    verified_at = NOW(),
                    rejection_reason = NULL,
                    updated_at = NOW()
                WHERE id = %s AND contract_id = %s
                RETURNING *
                """,
                (principal.user_id, payment_id, contract_id),
            ).fetchone()
            _write_audit_log(
                conn,
                contract_id=contract_id,
                principal=principal,
                event_type="PAYMENT_VERIFIED",
                request=request,
                metadata={
                    "payment_id": str(payment_id),
                    "purpose": updated["purpose"],
                    "amount": str(updated["amount"]),
                },
            )
        else:
            reason = payload.resolved_rejection_reason()
            if not reason:
                raise AppError(
                    status_code=422,
                    error_code="REJECTION_REASON_REQUIRED",
                    detail="กรุณาระบุเหตุผลเมื่อปฏิเสธสลิปโอนเงิน",
                )
            updated = conn.execute(
                """
                UPDATE contract_payments
                SET
                    payment_status = 'REJECTED',
                    rejection_reason = %s,
                    verified_by = NULL,
                    verified_at = NULL,
                    updated_at = NOW()
                WHERE id = %s AND contract_id = %s
                RETURNING *
                """,
                (reason, payment_id, contract_id),
            ).fetchone()
            _write_audit_log(
                conn,
                contract_id=contract_id,
                principal=principal,
                event_type="PAYMENT_REJECTED",
                request=request,
                metadata={
                    "payment_id": str(payment_id),
                    "purpose": updated["purpose"],
                    "reason": reason,
                },
            )

        conn.commit()
        return _serialize_payment_row(updated)

    @application.post(
        "/api/v1/contracts/{booking_id}/convert-to-lease",
        response_model=ConvertBookingToLeaseResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["Booking & Payments"],
    )
    def convert_booking_to_lease(
        booking_id: UUID,
        payload: ConvertBookingToLeaseRequest,
        request: Request,
        principal: AuthPrincipal = Depends(require_user),
        conn: psycopg.Connection[dict[str, Any]] = Depends(get_db_conn),
    ) -> ConvertBookingToLeaseResponse:
        # Lock source booking row atomically to prevent double conversion
        booking = conn.execute(
            "SELECT * FROM contracts WHERE id = %s FOR UPDATE",
            (booking_id,),
        ).fetchone()
        if not booking:
            raise AppError(
                status_code=404,
                error_code="CONTRACT_NOT_FOUND",
                detail="ไม่พบใบจองที่ระบุ",
            )
        if booking["created_by"] != principal.user_id:
            agent_row = conn.execute(
                """
                SELECT id
                FROM contract_parties
                WHERE contract_id = %s
                  AND role IN ('LANDLORD', 'AGENT')
                  AND (
                      user_id = %s
                      OR (%s IS NOT NULL AND lower(signer_email) = lower(%s))
                  )
                LIMIT 1
                """,
                (booking_id, principal.user_id, principal.email, principal.email),
            ).fetchone()
            if not agent_row:
                raise AppError(
                    status_code=403,
                    error_code="FORBIDDEN",
                    detail="Only the contract owner, LANDLORD, or AGENT can convert a booking to a lease.",
                )
        if str(booking.get("document_type") or "LEASE").upper() != "BOOKING":
            raise AppError(
                status_code=422,
                error_code="INVALID_SOURCE_BOOKING",
                detail="เอกสารต้นทางต้องเป็นใบจอง (BOOKING) เท่านั้นจึงจะสามารถแปลงเป็นสัญญาเช่าได้",
            )
        if booking["status"] in TERMINAL_CONTRACT_STATUSES:
            raise AppError(
                status_code=409,
                error_code="BOOKING_NOT_ACTIVE",
                detail=(
                    f"ไม่สามารถแปลงใบจองในสถานะ '{booking['status']}' เป็นสัญญาเช่าได้"
                ),
            )

        # Prevent duplicate conversion to multiple non-VOID leases
        existing_lease = conn.execute(
            """
            SELECT id
            FROM contracts
            WHERE source_booking_id = %s
              AND status <> 'VOID'
            LIMIT 1
            """,
            (booking_id,),
        ).fetchone()
        if existing_lease:
            raise AppError(
                status_code=409,
                error_code="BOOKING_ALREADY_CONVERTED",
                detail="ใบจองนี้ถูกแปลงเป็นสัญญาเช่าฉบับเต็มเรียบร้อยแล้ว",
            )

        # Sum VERIFIED BOOKING_FEE payments from contract_payments
        verified_rows = conn.execute(
            """
            SELECT amount
            FROM contract_payments
            WHERE contract_id = %s
              AND purpose = 'BOOKING_FEE'
              AND payment_status = 'VERIFIED'
            """,
            (booking_id,),
        ).fetchall()
        verified_booking_amount = sum(
            (Decimal(str(r["amount"])) for r in verified_rows),
            Decimal("0.00"),
        )
        if booking["status"] != "ACTIVE" and verified_booking_amount <= Decimal("0"):
            raise AppError(
                status_code=409,
                error_code="BOOKING_NOT_ACTIVE",
                detail=(
                    f"สามารถแปลงเป็นสัญญาเช่าได้เฉพาะใบจองสถานะ ACTIVE หรือที่มีสลิปเงินจอง VERIFIED แล้วเท่านั้น "
                    f"(สถานะปัจจุบัน: {booking['status']})"
                ),
            )
        if verified_booking_amount <= Decimal("0"):
            raise AppError(
                status_code=409,
                error_code="BOOKING_PAYMENT_NOT_VERIFIED",
                detail="ไม่พบยอดเงินจองที่ยืนยันการรับเงินแล้ว (VERIFIED) ไม่สามารถแปลงเป็นสัญญาเช่าได้",
            )

        _validate_lease_dates(payload.start_date, payload.end_date, document_type="LEASE")

        monthly_rent = (
            payload.monthly_rent
            if payload.monthly_rent is not None
            else Decimal(str(booking["monthly_rent"]))
        )
        security_deposit = (
            payload.security_deposit
            if payload.security_deposit is not None
            else Decimal(str(booking["security_deposit"]))
        )
        advance_rent = (
            payload.advance_rent
            if payload.advance_rent is not None
            else Decimal(str(booking["advance_rent"]))
        )
        payment_due_day = (
            payload.payment_due_day
            if payload.payment_due_day is not None
            else int(booking["payment_due_day"])
        )
        is_business_operator = (
            payload.is_business_operator
            if payload.is_business_operator is not None
            else bool(booking["is_business_operator"])
        )
        language_mode = payload.language_mode or booking.get("language_mode") or "TH"

        _validate_ocpb_deposit_limit(
            is_business_operator=is_business_operator,
            monthly_rent=monthly_rent,
            security_deposit=security_deposit,
            advance_rent=advance_rent,
        )

        gross_movein_amount = security_deposit + advance_rent
        net_movein_payable = max(
            Decimal("0.00"),
            gross_movein_amount - verified_booking_amount,
        )

        merged_utility = dict(booking.get("utility_rates") or {})
        if payload.utility_rates:
            merged_utility.update(payload.utility_rates)

        source_booking_code = _get_contract_code(booking, booking_id)
        merged_terms = dict(booking.get("terms_snapshot") or {})
        if payload.terms_snapshot:
            merged_terms.update(payload.terms_snapshot)
        deduction_snapshot = {
            "source_booking_id": str(booking_id),
            "source_booking_code": source_booking_code,
            "source_booking_no": source_booking_code,
            "booking_amount": f"{verified_booking_amount:.2f}",
            "verified_booking_amount": f"{verified_booking_amount:.2f}",
            "gross_movein_amount": f"{gross_movein_amount:.2f}",
            "net_movein_payable": f"{net_movein_payable:.2f}",
        }
        merged_terms["booking_deduction"] = deduction_snapshot
        merged_terms["booking_credit"] = deduction_snapshot

        lease_code = _generate_contract_code("LEASE")
        new_lease = conn.execute(
            """
            INSERT INTO contracts (
                contract_code,
                property_id,
                created_by,
                parent_contract_id,
                document_type,
                language_mode,
                source_booking_id,
                booking_amount,
                booking_expires_at,
                booking_terms,
                status,
                is_business_operator,
                start_date,
                end_date,
                monthly_rent,
                security_deposit,
                advance_rent,
                payment_due_day,
                utility_rates,
                terms_snapshot
            )
            VALUES (
                %s, %s, %s, NULL, 'LEASE', %s, %s, NULL, NULL, %s,
                'DRAFT', %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            RETURNING *
            """,
            (
                lease_code,
                booking["property_id"],
                booking["created_by"],
                language_mode,
                booking_id,
                Jsonb({}),
                is_business_operator,
                payload.start_date,
                payload.end_date,
                monthly_rent,
                security_deposit,
                advance_rent,
                payment_due_day,
                Jsonb(merged_utility),
                Jsonb(merged_terms),
            ),
        ).fetchone()

        # Copy parties from booking into the new DRAFT lease (with fresh PENDING sign_status)
        booking_parties = conn.execute(
            """
            SELECT user_id, role, signing_order, signer_name, signer_name_en, signer_email, signer_phone
            FROM contract_parties
            WHERE contract_id = %s
            ORDER BY signing_order ASC, created_at ASC
            """,
            (booking_id,),
        ).fetchall()

        copied_parties: list[dict[str, Any]] = []
        for bp in booking_parties:
            inserted_party = conn.execute(
                """
                INSERT INTO contract_parties (
                    contract_id,
                    user_id,
                    role,
                    signing_order,
                    signer_name,
                    signer_name_en,
                    signer_email,
                    signer_phone
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    new_lease["id"],
                    bp["user_id"],
                    bp["role"],
                    bp["signing_order"],
                    bp["signer_name"],
                    bp.get("signer_name_en"),
                    bp["signer_email"],
                    bp["signer_phone"],
                ),
            ).fetchone()
            copied_parties.append(inserted_party)

        # Mark source booking as ENDED (converted); allowed by fn_guard_locked_contract
        updated_booking = conn.execute(
            """
            UPDATE contracts
            SET status = 'ENDED', updated_at = NOW()
            WHERE id = %s
            RETURNING status
            """,
            (booking_id,),
        ).fetchone()

        _write_audit_log(
            conn,
            contract_id=booking_id,
            principal=principal,
            event_type="BOOKING_CONVERTED_TO_LEASE",
            request=request,
            metadata={
                "new_lease_id": str(new_lease["id"]),
                "new_lease_code": lease_code,
                "verified_booking_amount": f"{verified_booking_amount:.2f}",
                "net_movein_payable": f"{net_movein_payable:.2f}",
            },
        )
        _write_audit_log(
            conn,
            contract_id=new_lease["id"],
            principal=principal,
            event_type="LEASE_CREATED_FROM_BOOKING",
            request=request,
            metadata={
                "source_booking_id": str(booking_id),
                "source_booking_code": source_booking_code,
                "verified_booking_amount": f"{verified_booking_amount:.2f}",
                "gross_movein_amount": f"{gross_movein_amount:.2f}",
                "net_movein_payable": f"{net_movein_payable:.2f}",
            },
        )

        prop = conn.execute(
            "SELECT * FROM properties WHERE id = %s",
            (new_lease["property_id"],),
        ).fetchone()
        conn.commit()

        lease_detail = ContractDetailOut(
            **ContractOut.model_validate(new_lease).model_dump(),
            property=PropertyOut.model_validate(prop) if prop else None,
            parties=[ContractPartyOut.model_validate(p) for p in copied_parties],
            attachments=[],
            payments=[],
        )

        return ConvertBookingToLeaseResponse(
            lease=lease_detail,
            source_booking_id=booking_id,
            source_booking_status=updated_booking["status"] if updated_booking else "ENDED",
            verified_booking_amount=verified_booking_amount,
            gross_movein_amount=gross_movein_amount,
            net_movein_payable=net_movein_payable,
        )

    return application


app = create_app()
