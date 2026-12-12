"""Pydantic v2 request and response schemas for Phase 2 endpoints."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PropertyType = Literal["CONDO", "HOUSE", "TOWNHOME"]
DocumentType = Literal["BOOKING", "LEASE"]
LanguageMode = Literal["TH", "EN", "TH_EN"]
PaymentPurpose = Literal["BOOKING_FEE", "SECURITY_DEPOSIT", "ADVANCE_RENT"]
PaymentStatus = Literal["PENDING", "SLIP_UPLOADED", "VERIFIED", "REJECTED"]
ContractStatus = Literal[
    "DRAFT",
    "PENDING_REVIEW",
    "PENDING_SIGNATURE",
    "ACTIVE",
    "ENDED",
    "VOID",
    "EXPIRED",
    "FORFEITED",
]
PartyRole = Literal["LANDLORD", "TENANT", "WITNESS", "AGENT"]
SignStatus = Literal["PENDING", "VIEWED", "SIGNED", "REJECTED"]
AttachmentCategory = Literal["IDENTITY_OWNERSHIP", "CHECKIN_CONDITION", "INVENTORY"]
PdfStatus = Literal["NONE", "GENERATING", "COMPLETED", "FAILED"]


class ErrorResponse(BaseModel):
    error_code: str
    detail: str


class HealthResponse(BaseModel):
    status: Literal["ok", "error"]
    database: Literal["connected", "disconnected"]
    storage_provider: str


# ---------------------------------------------------------------------------
# Lightweight Auth (PBKDF2-HMAC + JWT)
# ---------------------------------------------------------------------------


class AuthRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=200)
    full_name_en: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=30)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@")[-1]:
            raise ValueError("Invalid email address")
        return cleaned

    @field_validator("full_name")
    @classmethod
    def _strip_full_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("full_name must not be empty")
        return cleaned

    @field_validator("full_name_en", "phone")
    @classmethod
    def _strip_optional(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class AuthLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _normalize_login_email(cls, v: str) -> str:
        return v.strip().lower()


class AuthUserOut(BaseModel):
    id: UUID
    email: str
    full_name: str
    full_name_en: str | None = None
    phone: str | None = None
    is_active: bool = True
    created_at: datetime | None = None


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in_minutes: int
    user: AuthUserOut


class AuthMeResponse(BaseModel):
    principal_type: Literal["user", "guest_signer"]
    user_id: UUID | None = None
    email: str | None = None
    full_name: str | None = None
    party_id: UUID | None = None
    scoped_contract_id: UUID | None = None
    role: PartyRole | None = None
    scope: str | None = None


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------


class PropertyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_type: PropertyType
    project_name: str | None = Field(default=None, max_length=255)
    address_line: str = Field(min_length=1, max_length=1000)
    subdistrict: str | None = Field(default=None, max_length=120)
    district: str | None = Field(default=None, max_length=120)
    province: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=10)
    property_specs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("address_line")
    @classmethod
    def _strip_address(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("address_line must not be empty")
        return cleaned


class PropertyOut(BaseModel):
    id: UUID
    owner_id: UUID
    property_type: PropertyType
    project_name: str | None
    address_line: str
    subdistrict: str | None
    district: str | None
    province: str | None
    postal_code: str | None
    property_specs: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class PropertyListResponse(BaseModel):
    items: list[PropertyOut]
    total: int


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


class ContractCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: UUID
    parent_contract_id: UUID | None = None
    document_type: DocumentType = "LEASE"
    language_mode: LanguageMode = "TH"
    source_booking_id: UUID | None = None
    booking_amount: Decimal | None = Field(default=None, gt=0)
    booking_expires_at: datetime | None = None
    booking_terms: dict[str, Any] = Field(default_factory=dict)
    is_business_operator: bool = False
    start_date: date | None = None
    end_date: date | None = None
    monthly_rent: Decimal = Field(gt=0)
    security_deposit: Decimal = Field(default=Decimal("0"), ge=0)
    advance_rent: Decimal = Field(default=Decimal("0"), ge=0)
    payment_due_day: int = Field(default=5, ge=1, le=31)
    utility_rates: dict[str, Any] = Field(default_factory=dict)
    terms_snapshot: dict[str, Any] = Field(default_factory=dict)


class ContractUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language_mode: LanguageMode | None = None
    booking_amount: Decimal | None = Field(default=None, gt=0)
    booking_expires_at: datetime | None = None
    booking_terms: dict[str, Any] | None = None
    is_business_operator: bool | None = None
    start_date: date | None = None
    end_date: date | None = None
    monthly_rent: Decimal | None = Field(default=None, gt=0)
    security_deposit: Decimal | None = Field(default=None, ge=0)
    advance_rent: Decimal | None = Field(default=None, ge=0)
    payment_due_day: int | None = Field(default=None, ge=1, le=31)
    utility_rates: dict[str, Any] | None = None
    terms_snapshot: dict[str, Any] | None = None


class ContractVoidRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class ContractExpireRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["EXPIRED", "FORFEITED"] | None = None
    forfeit: bool = False
    reason: str | None = Field(default=None, max_length=500)

    def resolved_status(self) -> Literal["EXPIRED", "FORFEITED"]:
        if self.status is not None:
            return self.status
        return "FORFEITED" if self.forfeit else "EXPIRED"


class ContractPartyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID | None = None
    role: PartyRole
    signing_order: int = Field(default=1, ge=1, le=20)
    signer_name: str = Field(min_length=1, max_length=200)
    signer_name_en: str | None = Field(default=None, max_length=200)
    signer_email: str = Field(min_length=3, max_length=255)
    signer_phone: str | None = Field(default=None, max_length=30)

    @field_validator("signer_name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("signer_name must not be empty")
        return cleaned

    @field_validator("signer_name_en")
    @classmethod
    def _clean_name_en(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None

    @field_validator("signer_email")
    @classmethod
    def _clean_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@")[-1]:
            raise ValueError("signer_email must be a valid email address")
        return cleaned


class ContractPartyOut(BaseModel):
    id: UUID
    contract_id: UUID
    user_id: UUID | None
    role: PartyRole
    signing_order: int
    signer_name: str
    signer_name_en: str | None = None
    signer_email: str
    signer_phone: str | None
    sign_status: SignStatus
    signed_at: datetime | None
    verification_method: str | None
    created_at: datetime
    updated_at: datetime


class AttachmentOut(BaseModel):
    id: UUID
    contract_id: UUID
    uploaded_by: UUID
    category: AttachmentCategory
    room_tag: str | None
    caption: str | None
    sort_order: int
    mime_type: str
    file_size_bytes: int
    has_watermark: bool
    captured_at: datetime | None
    is_purged: bool
    purged_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ContractPaymentOut(BaseModel):
    id: UUID
    contract_id: UUID
    purpose: PaymentPurpose
    amount: Decimal
    promptpay_target: str | None = None
    bank_account_info: dict[str, Any] = Field(default_factory=dict)
    has_slip: bool = False
    slip_uploaded_at: datetime | None = None
    transfer_ref_no: str | None = None
    payment_status: PaymentStatus
    verified_by: UUID | None = None
    verified_at: datetime | None = None
    rejection_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class ContractOut(BaseModel):
    id: UUID
    contract_code: str | None = None
    contract_no: str | None = None
    property_id: UUID
    created_by: UUID
    parent_contract_id: UUID | None
    document_type: DocumentType = "LEASE"
    language_mode: LanguageMode = "TH"
    source_booking_id: UUID | None = None
    booking_amount: Decimal | None = None
    booking_expires_at: datetime | None = None
    booking_terms: dict[str, Any] = Field(default_factory=dict)
    status: ContractStatus
    is_business_operator: bool
    start_date: date | None
    end_date: date | None
    monthly_rent: Decimal
    security_deposit: Decimal
    advance_rent: Decimal
    payment_due_day: int
    utility_rates: dict[str, Any]
    terms_snapshot: dict[str, Any]
    is_locked: bool
    locked_at: datetime | None
    pdf_status: PdfStatus
    pdf_error_message: str | None
    final_pdf_sha256: str | None
    total_pdf_pages: int | None
    identity_purge_after: datetime | None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _sync_contract_code(cls, data: Any) -> Any:
        if isinstance(data, dict):
            code = data.get("contract_code") or data.get("contract_no")
            if code is not None:
                data = dict(data)
                data.setdefault("contract_code", code)
                data.setdefault("contract_no", code)
        return data


class ContractDetailOut(ContractOut):
    property: PropertyOut | None = None
    parties: list[ContractPartyOut] = Field(default_factory=list)
    attachments: list[AttachmentOut] = Field(default_factory=list)
    payments: list[ContractPaymentOut] = Field(default_factory=list)


class ContractListResponse(BaseModel):
    items: list[ContractOut]
    total: int


# ---------------------------------------------------------------------------
# PDPA Consents
# ---------------------------------------------------------------------------


class ConsentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: str = Field(
        default="IDENTITY_DOCUMENT_PROCESSING",
        min_length=1,
        max_length=100,
    )
    consent_version: str = Field(default="v1.0", min_length=1, max_length=32)
    consented: bool = True


class ConsentOut(BaseModel):
    id: UUID
    user_id: UUID
    contract_id: UUID | None
    purpose: str
    consent_version: str
    consented: bool
    consented_at: datetime
    revoked_at: datetime | None
    created_at: datetime


# ---------------------------------------------------------------------------
# Attachments (Reorder & Batch Signed URLs)
# ---------------------------------------------------------------------------


class AttachmentReorderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: UUID
    sort_order: int = Field(ge=0)


class AttachmentReorderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AttachmentReorderItem] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _ensure_unique_ids(self) -> AttachmentReorderRequest:
        seen = [item.attachment_id for item in self.items]
        if len(seen) != len(set(seen)):
            raise ValueError("Duplicate attachment_id in reorder request")
        return self


class AttachmentReorderResponse(BaseModel):
    items: list[AttachmentOut]


class AttachmentDeleteResponse(BaseModel):
    deleted: bool
    attachment_id: UUID


class SignedUrlBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_ids: list[UUID] | None = Field(default=None, max_length=50)


class SignedUrlItem(BaseModel):
    attachment_id: UUID
    category: AttachmentCategory
    is_purged: bool
    url: str | None
    expires_in: int


class SignedUrlBatchResponse(BaseModel):
    items: list[SignedUrlItem]
    expires_in: int


# ---------------------------------------------------------------------------
# Audit Logs
# ---------------------------------------------------------------------------


class AuditLogOut(BaseModel):
    id: int
    contract_id: UUID | None
    actor_user_id: UUID | None
    actor_party_id: UUID | None
    event_type: str
    ip_address: str | None
    user_agent: str | None
    metadata: dict[str, Any]
    created_at: datetime


class AuditLogListResponse(BaseModel):
    items: list[AuditLogOut]
    total: int


# ---------------------------------------------------------------------------
# Direct Atomic E-Signature (Scoped Signing Link — No OTP) & PDF Lifecycle
# ---------------------------------------------------------------------------


class SignContractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signature_image_base64: str | None = Field(default=None, min_length=1)
    signature_png_base64: str | None = Field(default=None, min_length=1)
    accepted_terms: bool
    party_id: UUID | None = None
    verify_payment_now: bool = False

    @model_validator(mode="after")
    def _validate_signature_present(self) -> SignContractRequest:
        raw = (self.signature_image_base64 or self.signature_png_base64 or "").strip()
        if not raw:
            raise ValueError("signature_image_base64 is required")
        return self

    def resolved_signature_base64(self) -> str:
        return (self.signature_image_base64 or self.signature_png_base64 or "").strip()


class SignContractResponse(BaseModel):
    party: ContractPartyOut
    contract_id: UUID
    contract_status: ContractStatus
    is_locked: bool
    all_parties_signed: bool
    pdf_status: PdfStatus


class PdfStatusResponse(BaseModel):
    contract_id: UUID
    contract_status: ContractStatus
    pdf_status: PdfStatus
    pdf_error_message: str | None = None
    final_pdf_sha256: str | None = None
    total_pdf_pages: int | None = None


class PdfSignedUrlResponse(BaseModel):
    contract_id: UUID
    url: str
    expires_in: int
    sha256: str | None = None
    total_pages: int | None = None
    filename: str


# ---------------------------------------------------------------------------
# Manual PDPA Identity Purge (Owner-triggered on terminated contracts)
# ---------------------------------------------------------------------------


class PurgeIdentityResponse(BaseModel):
    contract_id: UUID
    contract_status: ContractStatus
    purged_count: int
    storage_objects_deleted: int
    purged_attachment_ids: list[UUID] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Phase 6: Booking Payments, PromptPay EMVCo QR, Guest Link & Convert-to-Lease
# ---------------------------------------------------------------------------


class ContractPaymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: PaymentPurpose = "BOOKING_FEE"
    amount: Decimal = Field(gt=0)
    promptpay_target: str | None = Field(default=None, max_length=32)
    bank_account_info: dict[str, Any] = Field(default_factory=dict)


class ContractPaymentListResponse(BaseModel):
    items: list[ContractPaymentOut]
    total: int


class PromptPayQrResponse(BaseModel):
    payment_id: UUID
    contract_id: UUID
    purpose: PaymentPurpose
    amount: Decimal
    promptpay_target: str
    promptpay_target_masked: str
    bank_account_info: dict[str, Any] = Field(default_factory=dict)
    payload: str
    qr_image_base64: str
    emvco_payload: str
    qr_png_base64: str


class PaymentVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["VERIFIED", "REJECTED"] | None = None
    action: Literal["VERIFY", "REJECT", "VERIFIED", "REJECTED"] | None = None
    rejection_reason: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_decision(self) -> PaymentVerifyRequest:
        if self.status is None and self.action is None:
            raise ValueError("Either 'status' ('VERIFIED'/'REJECTED') or 'action' ('VERIFY'/'REJECT') is required.")
        return self

    def resolved_status(self) -> Literal["VERIFIED", "REJECTED"]:
        raw = (self.status or self.action or "").upper()
        if raw in {"VERIFY", "VERIFIED"}:
            return "VERIFIED"
        return "REJECTED"

    def resolved_rejection_reason(self) -> str:
        return (self.rejection_reason or self.reason or "").strip()


class PaymentSlipSignedUrlResponse(BaseModel):
    payment_id: UUID
    url: str
    expires_in: int


class GuestSignerLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expires_minutes: int | None = Field(default=10080, ge=5, le=10080)
    target_path: Literal["payment", "sign"] | None = None


class GuestSignerLinkResponse(BaseModel):
    party_id: UUID
    contract_id: UUID
    role: PartyRole
    scope: str = "SIGN_PARTY"
    signer_name: str
    signer_email: str
    token: str
    expires_in_minutes: int
    invite_url: str
    full_invite_url: str
    guest_url: str


class ConvertBookingToLeaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: date
    end_date: date
    monthly_rent: Decimal | None = Field(default=None, gt=0)
    security_deposit: Decimal | None = Field(default=None, ge=0)
    advance_rent: Decimal | None = Field(default=None, ge=0)
    payment_due_day: int | None = Field(default=None, ge=1, le=31)
    is_business_operator: bool | None = None
    language_mode: LanguageMode | None = None
    utility_rates: dict[str, Any] | None = None
    terms_snapshot: dict[str, Any] | None = None


class ConvertBookingToLeaseResponse(BaseModel):
    lease: ContractDetailOut
    source_booking_id: UUID
    source_booking_status: ContractStatus
    verified_booking_amount: Decimal
    gross_movein_amount: Decimal
    net_movein_payable: Decimal
