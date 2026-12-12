import type {
  AttachmentCategory,
  AttachmentDeleteResponse,
  AttachmentOut,
  AttachmentReorderItem,
  AttachmentReorderResponse,
  AuditLogListResponse,
  ConsentCreate,
  ConsentOut,
  ContractCreate,
  ContractDetailOut,
  ContractListResponse,
  ContractOut,
  ContractPartyCreate,
  ContractPartyOut,
  ContractPaymentCreate,
  ContractPaymentListResponse,
  ContractPaymentOut,
  ContractStatus,
  ContractUpdate,
  ConvertBookingToLeaseRequest,
  ConvertBookingToLeaseResponse,
  DecodedJwtPrincipal,
  DocumentType,
  GuestSignerLinkResponse,
  HealthResponse,
  PaymentSlipSignedUrlResponse,
  PdfSignedUrlResponse,
  PdfStatusResponse,
  PromptPayQrResponse,
  PropertyCreate,
  PropertyListResponse,
  PropertyOut,
  PropertyType,
  RequestOtpResponse,
  SignContractRequest,
  SignContractResponse,
  SignedUrlBatchResponse,
  SignedUrlItem,
} from "./types";

// ---------------------------------------------------------------------------
// API Configuration & Cold Start State
// ---------------------------------------------------------------------------

export function getApiBaseUrl(): string {
  const raw = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
  return raw.replace(/\/+$/, "");
}

export interface ColdStartState {
  isWaking: boolean;
  isOffline: boolean;
  lastHealthyAt: number | null;
  message: string | null;
}

type ColdStartListener = (state: ColdStartState) => void;

const coldStartListeners = new Set<ColdStartListener>();
let coldStartState: ColdStartState = {
  isWaking: false,
  isOffline: false,
  lastHealthyAt: null,
  message: null,
};
let slowRequestCounter = 0;

function emitColdStartState(patch: Partial<ColdStartState>): void {
  coldStartState = { ...coldStartState, ...patch };
  coldStartListeners.forEach((listener) => listener(coldStartState));
}

export function subscribeColdStartState(
  listener: ColdStartListener
): () => void {
  coldStartListeners.add(listener);
  listener(coldStartState);
  return () => {
    coldStartListeners.delete(listener);
  };
}

// ---------------------------------------------------------------------------
// Auth Token Storage (JWT only — NEVER used for Signed URLs!)
// ---------------------------------------------------------------------------

const AUTH_TOKEN_KEY = "lease_platform_jwt_session";
type AuthChangeListener = () => void;
const authListeners = new Set<AuthChangeListener>();
let memoryAuthToken: string | null = null;

export function getAuthToken(): string | null {
  if (memoryAuthToken) return memoryAuthToken;
  if (typeof window === "undefined") return null;
  try {
    const stored = window.sessionStorage.getItem(AUTH_TOKEN_KEY);
    if (stored) {
      memoryAuthToken = stored;
      return stored;
    }
  } catch {
    // Ignore storage restriction in private mode
  }
  return null;
}

export function setAuthToken(token: string | null): void {
  const cleaned = token ? token.trim().replace(/^Bearer\s+/i, "") : null;
  memoryAuthToken = cleaned || null;
  if (typeof window !== "undefined") {
    try {
      if (memoryAuthToken) {
        window.sessionStorage.setItem(AUTH_TOKEN_KEY, memoryAuthToken);
      } else {
        window.sessionStorage.removeItem(AUTH_TOKEN_KEY);
      }
    } catch {
      // Ignore storage restriction
    }
  }
  // Always clear Memory-Only Signed URL Cache when identity changes
  clearSignedUrlCache();
  authListeners.forEach((fn) => fn());
}

export function subscribeAuthChange(listener: AuthChangeListener): () => void {
  authListeners.add(listener);
  return () => {
    authListeners.delete(listener);
  };
}

export function decodeAuthPrincipal(
  token: string | null = getAuthToken()
): DecodedJwtPrincipal | null {
  if (!token) return null;
  try {
    const parts = token.split(".");
    if (parts.length < 2) return null;
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, "=");
    const json = atob(padded);
    const payload = JSON.parse(json) as Record<string, unknown>;
    const tokenType =
      String(payload.token_type || "user").toLowerCase() === "guest_signer"
        ? "guest_signer"
        : "user";
    return {
      tokenType,
      userId: typeof payload.sub === "string" ? payload.sub : undefined,
      email:
        typeof payload.email === "string"
          ? payload.email
          : typeof payload.signer_email === "string"
            ? payload.signer_email
            : undefined,
      partyId:
        typeof payload.party_id === "string" ? payload.party_id : undefined,
      contractId:
        typeof payload.contract_id === "string"
          ? payload.contract_id
          : undefined,
      exp: typeof payload.exp === "number" ? payload.exp : undefined,
    };
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// Standardized Thai Error Mapping for Every Backend Error Code
// ---------------------------------------------------------------------------

export const THAI_ERROR_MESSAGES: Record<string, string> = {
  // Auth & Access Control
  AUTHENTICATION_REQUIRED:
    "กรุณาเข้าสู่ระบบหรือระบุโทเค็นยืนยันตัวตนก่อนใช้งาน",
  INVALID_AUTH_HEADER: "รูปแบบหัวข้อการยืนยันตัวตน (Bearer Token) ไม่ถูกต้อง",
  TOKEN_EXPIRED:
    "เซสชันหมดอายุแล้ว กรุณาระบุโทเค็นใหม่หรือเข้าสู่ระบบอีกครั้ง",
  INVALID_TOKEN: "โทเค็นยืนยันตัวตนไม่ถูกต้อง กรุณาตรวจสอบอีกครั้ง",
  INVALID_TOKEN_TYPE: "ประเภทโทเค็นไม่รองรับสำหรับการใช้งานนี้",
  INVALID_SIGNER_TOKEN:
    "ลิงก์หรือโทเค็นสำหรับผู้ลงนามไม่ถูกต้องหรือไม่พบในสัญญาฉบับนี้",
  USER_UNAUTHORIZED: "ไม่พบบัญชีผู้ใช้หรือบัญชีถูกระงับการใช้งาน",
  USER_TOKEN_REQUIRED:
    "การดำเนินการนี้ต้องใช้บัญชีผู้ใช้ที่ลงทะเบียนแล้ว (ไม่รองรับลิงก์ผู้ลงนามชั่วคราว)",
  FORBIDDEN: "คุณไม่มีสิทธิ์เข้าถึงหรือดำเนินการกับสัญญาฉบับนี้",

  // Resources
  PROPERTY_NOT_FOUND: "ไม่พบข้อมูลทรัพย์สินที่ระบุ",
  CONTRACT_NOT_FOUND: "ไม่พบสัญญาเช่าที่ระบุ",
  ATTACHMENT_NOT_FOUND: "ไม่พบรูปภาพแนบที่ระบุในสัญญาฉบับนี้",

  // Contract Lifecycle & Database Triggers
  CONTRACT_LOCKED:
    "สัญญานี้ถูกล็อกถาวรแล้วหลังจากมีการลงนามฝ่ายแรก ไม่สามารถแก้ไขข้อมูลหรือรูปภาพได้",
  INVALID_CONTRACT_STATE:
    "สถานะปัจจุบันของสัญญาไม่รองรับการดำเนินการนี้",
  CONTRACT_ALREADY_VOID: "สัญญาฉบับนี้ถูกยกเลิกไปแล้ว",
  OCPB_DEPOSIT_EXCEEDED:
    "ผู้ประกอบธุรกิจตามประกาศ สคบ. เรียกเก็บเงินประกันรวมค่าเช่าล่วงหน้าได้ไม่เกิน 3 เท่าของค่าเช่ารายเดือน",
  INVALID_LEASE_DATES: "วันสิ้นสุดสัญญาเช่าต้องมากกว่าวันเริ่มต้นสัญญา",
  MISSING_REQUIRED_PARTIES:
    "กรุณาเพิ่มรายชื่อคู่สัญญาอย่างน้อย ผู้ให้เช่า (LANDLORD) และ ผู้เช่า (TENANT) ก่อนส่งลงนาม",

  // PDPA & Image Upload
  PDPA_CONSENT_REQUIRED:
    "กรุณายืนยันความยินยอม PDPA ก่อนอัปโหลดเอกสารแสดงตัวตนหรือหลักฐานกรรมสิทธิ์",
  ATTACHMENT_LIMIT_REACHED:
    "จำนวนรูปภาพแนบครบโควตาสูงสุด 50 รูปต่อสัญญาแล้ว กรุณาลบรูปที่ไม่จำเป็นก่อนเพิ่มใหม่",
  EMPTY_FILE: "ไฟล์ที่อัปโหลดว่างเปล่า กรุณาเลือกไฟล์ใหม่อีกครั้ง",
  FILE_TOO_LARGE: "ขนาดไฟล์เกิน 10 MB กรุณาย่อขนาดภาพก่อนอัปโหลด",
  UNSUPPORTED_IMAGE_TYPE:
    "ไม่รองรับชนิดไฟล์นี้ รองรับเฉพาะ JPEG, PNG, WebP และ HEIC/HEIF เท่านั้น",
  INVALID_FILE_SIGNATURE:
    "ตรวจพบเนื้อหาไฟล์ไม่ตรงกับประเภทรูปภาพที่อนุญาต (Magic Bytes ไม่ผ่าน)",
  INVALID_IMAGE: "ไฟล์รูปภาพเสียหายหรือไม่สามารถประมวลผลได้ กรุณาเลือกไฟล์อื่น",

  // E-Signature & OTP
  NOT_A_SIGNING_PARTY: "บัญชีของท่านไม่อยู่ในรายชื่อผู้มีสิทธิ์ลงนามในสัญญาฉบับนี้",
  ALREADY_SIGNED: "ท่านได้ลงนามในสัญญาฉบับนี้เรียบร้อยแล้ว",
  SIGNING_ORDER_NOT_READY:
    "ยังไม่ถึงลำดับการลงนามของท่าน กรุณารอให้คู่สัญญาลำดับก่อนหน้าลงนามให้เสร็จสิ้นก่อน",
  TERMS_NOT_ACCEPTED: "กรุณาติ๊กยอมรับข้อตกลงและเงื่อนไขแห่งสัญญาก่อนลงนาม",
  INVALID_SIGNATURE_IMAGE:
    "ภาพลายเซ็นไม่ถูกต้อง กรุณาวาดลายเซ็นใหม่อีกครั้ง (รองรับ PNG เท่านั้น)",
  SIGNATURE_TOO_LARGE: "ขนาดภาพลายเซ็นเกิน 2 MB กรุณาล้างและวาดลายเซ็นใหม่",
  OTP_NOT_FOUND:
    "ไม่พบรหัส OTP หรือรหัสถูกใช้งานไปแล้ว กรุณากดขอรหัส OTP ใหม่",
  OTP_LOCKED:
    "กรอกรหัส OTP ผิดครบ 5 ครั้งแล้ว ระบบล็อกรหัสเดิมชั่วคราว กรุณากดขอรหัส OTP ใหม่",
  OTP_EXPIRED: "รหัส OTP หมดอายุแล้ว กรุณากดขอรหัส OTP ใหม่",
  INVALID_OTP: "รหัส OTP ไม่ถูกต้อง กรุณาตรวจสอบตัวเลข 6 หลักอีกครั้ง",

  // Email / Resend
  EMAIL_NOT_CONFIGURED:
    "ระบบส่งอีเมล (Resend) ยังไม่ได้ตั้งค่าในเซิร์ฟเวอร์ กรุณาติดต่อผู้ดูแลระบบ",
  EMAIL_DELIVERY_FAILED:
    "ไม่สามารถส่งอีเมลรหัส OTP ได้ในขณะนี้ กรุณาลองใหม่อีกครั้ง",
  INVALID_RECIPIENT_EMAIL: "ที่อยู่อีเมลผู้รับไม่ถูกต้อง",

  // PDF Lifecycle
  PDF_NOT_READY: "ไฟล์ PDF ยังไม่พร้อมดาวน์โหลด กรุณารอระบบสร้างเอกสารสักครู่",
  PDF_ALREADY_COMPLETED: "ไฟล์ PDF ฉบับสมบูรณ์ถูกสร้างเรียบร้อยแล้ว (Write-Once)",
  PDF_ALREADY_GENERATING: "ระบบกำลังสร้างไฟล์ PDF อยู่ กรุณารอสักครู่",
  PDF_RETRY_NOT_ALLOWED:
    "สามารถกดสร้าง PDF ใหม่ได้เฉพาะกรณีที่การสร้างก่อนหน้าล้มเหลวเท่านั้น",
  PARTIES_NOT_ALL_SIGNED:
    "คู่สัญญายังลงนามไม่ครบทุกฝ่าย จึงยังไม่สามารถสร้างไฟล์ PDF ฉบับสมบูรณ์ได้",
  PDF_BUILD_FAILED:
    "การสร้างไฟล์ PDF ขัดข้อง กรุณากดปุ่มลองสร้างใหม่อีกครั้ง",

  // Booking & Payments (Phase 6)
  PROPERTY_ALREADY_BOOKED:
    "ห้อง/ทรัพย์สินนี้มีใบจองที่อยู่ระหว่างดำเนินการหรือมีผลบังคับใช้อยู่แล้ว ไม่สามารถจองซ้อนได้",
  BOOKING_AMOUNT_REQUIRED: "กรุณาระบุจำนวนเงินจองมากกว่า 0 บาท",
  INVALID_SOURCE_BOOKING:
    "ใบจองต้นทางไม่ถูกต้อง ต้องเป็นเอกสารประเภทใบจอง (BOOKING) ของทรัพย์สินเดียวกัน",
  PAYMENT_NOT_FOUND: "ไม่พบรายการชำระเงินที่ระบุ",
  PAYMENT_VERIFIED_IMMUTABLE:
    "รายการชำระเงินนี้ผ่านการตรวจรับ (VERIFIED) แล้ว ไม่สามารถแก้ไขหรือเปลี่ยนสลิปได้",
  BOOKING_PAYMENT_NOT_VERIFIED:
    "กรุณาตรวจสอบและยืนยันสลิปโอนเงินจอง (VERIFIED) ก่อนดำเนินการต่อ",
  BOOKING_NOT_ACTIVE:
    "สามารถแปลงเป็นสัญญาเช่าได้เฉพาะใบจองที่ลงนามครบและมีสถานะ ACTIVE แล้วเท่านั้น",
  BOOKING_ALREADY_CONVERTED:
    "ใบจองนี้ถูกแปลงเป็นสัญญาเช่าฉบับเต็มเรียบร้อยแล้ว",
  PROMPTPAY_TARGET_MISSING:
    "รายการชำระเงินนี้ยังไม่ได้ระบุหมายเลขพร้อมเพย์สำหรับสร้าง QR Code",
  INVALID_PROMPTPAY_TARGET:
    "รูปแบบหมายเลขพร้อมเพย์ไม่ถูกต้อง (รองรับเบอร์มือถือ 10 หลัก, เลขประชาชน/ผู้เสียภาษี 13 หลัก หรือ e-Wallet 15 หลัก)",
  SLIP_NOT_FOUND: "ยังไม่มีการแนบสลิปโอนเงินสำหรับรายการนี้",
  SLIP_REQUIRED_FOR_VERIFICATION:
    "ต้องมีการแนบสลิปโอนเงินก่อนจึงจะสามารถยืนยันรับเงิน (VERIFIED) ได้",
  REJECTION_REASON_REQUIRED: "กรุณาระบุเหตุผลเมื่อปฏิเสธสลิปโอนเงิน",

  // Storage & Database
  STORAGE_ERROR:
    "ระบบจัดเก็บไฟล์ชั่วคราวขัดข้อง กรุณาลองใหม่อีกครั้งในภายหลัง",
  STORAGE_MISCONFIGURED:
    "การตั้งค่า Private Storage บนเซิร์ฟเวอร์ไม่สมบูรณ์ กรุณาตรวจสอบ Environment Variables",
  DUPLICATE_RESOURCE: "พบข้อมูลซ้ำในระบบ กรุณาตรวจสอบข้อมูลอีกครั้ง",
  INVALID_REFERENCE: "ไม่พบข้อมูลอ้างอิงที่ระบุในระบบ",
  CHECK_VIOLATION: "ข้อมูลไม่ผ่านเงื่อนไขตรวจสอบความถูกต้องของระบบ",
  DATABASE_RULE_VIOLATION: "การดำเนินการไม่ผ่านเงื่อนไขของฐานข้อมูล",
  INVALID_CRON_SECRET: "รหัสยืนยันสำหรับงานตั้งเวลาไม่ถูกต้อง",

  // Network / Client
  NETWORK_ERROR:
    "ไม่สามารถเชื่อมต่อเซิร์ฟเวอร์ได้ เซิร์ฟเวอร์อาจกำลังตื่นจากโหมดประหยัดพลังงาน (Cold Start) กรุณารอสักครู่แล้วลองใหม่",
  TIMEOUT_ERROR:
    "การเชื่อมต่อใช้เวลานานเกินกำหนด เซิร์ฟเวอร์อาจกำลังตื่นจาก Cold Start กรุณาลองใหม่อีกครั้ง",
};

export const EN_ERROR_MESSAGES: Record<string, string> = {
  AUTHENTICATION_REQUIRED: "Please sign in or provide a valid access token.",
  FORBIDDEN: "You do not have permission to access this document.",
  CONTRACT_LOCKED:
    "This document is permanently locked after the first signature and cannot be edited.",
  OCPB_DEPOSIT_EXCEEDED:
    "OCPB limit exceeded: combined security deposit and advance rent cannot exceed 3 months' rent.",
  INVALID_LEASE_DATES: "Lease end date must be later than the start date.",
  PDPA_CONSENT_REQUIRED:
    "PDPA consent is required before uploading identity or ownership documents.",
  ATTACHMENT_LIMIT_REACHED:
    "Maximum quota of 50 photos per contract has been reached.",
  INVALID_FILE_SIGNATURE:
    "Invalid file signature (Magic Bytes). Only genuine JPEG, PNG, WebP, or HEIC images are allowed.",
  SIGNING_ORDER_NOT_READY:
    "Not your signing turn yet. Please wait for the preceding party to sign first.",
  OTP_LOCKED:
    "OTP locked after 5 failed attempts. Please request a fresh OTP.",
  INVALID_OTP: "Invalid 6-digit OTP code.",
  PROPERTY_ALREADY_BOOKED:
    "This property already has an active or pending booking and cannot be double-booked.",
  PAYMENT_VERIFIED_IMMUTABLE:
    "This payment has already been verified and cannot be modified.",
  BOOKING_PAYMENT_NOT_VERIFIED:
    "Booking deposit transfer slip must be verified before completing this step.",
  BOOKING_ALREADY_CONVERTED:
    "This booking has already been converted into a full lease agreement.",
};

export function mapErrorToEnglish(
  errorCode?: string | null,
  rawDetail?: string | null
): string {
  const code = (errorCode || "").toUpperCase();
  if (code && EN_ERROR_MESSAGES[code]) {
    return EN_ERROR_MESSAGES[code];
  }
  return rawDetail?.trim() || "An unexpected error occurred. Please try again.";
}

export class ApiError extends Error {
  status: number;
  errorCode: string;
  rawDetail: string;
  englishMessage: string;
  extra?: Record<string, unknown>;

  constructor(
    status: number,
    errorCode: string,
    rawDetail: string,
    extra?: Record<string, unknown>
  ) {
    const mapped = mapErrorToThai(errorCode, rawDetail, extra);
    super(mapped);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
    this.rawDetail = rawDetail;
    this.englishMessage = mapErrorToEnglish(errorCode, rawDetail);
    this.extra = extra;
  }
}

export function mapErrorToThai(
  errorCode?: string | null,
  rawDetail?: string | null,
  extra?: Record<string, unknown>
): string {
  const code = (errorCode || "").toUpperCase();
  if (code === "INVALID_OTP" && typeof extra?.attempts_remaining === "number") {
    return `รหัส OTP ไม่ถูกต้อง (เหลือโอกาสกรอกอีก ${extra.attempts_remaining} ครั้ง)`;
  }
  if (code && THAI_ERROR_MESSAGES[code]) {
    return THAI_ERROR_MESSAGES[code];
  }
  if (rawDetail && rawDetail.trim()) {
    return rawDetail.trim();
  }
  return "เกิดข้อผิดพลาดในการเชื่อมต่อระบบ กรุณาลองใหม่อีกครั้ง";
}

// ---------------------------------------------------------------------------
// Memory-Only Signed URL Cache (STRICTLY IN RAM — NEVER localStorage)
// ---------------------------------------------------------------------------

interface CachedSignedEntry {
  url: string | null;
  isPurged: boolean;
  expiresAtMs: number;
}

const SIGNED_URL_SAFETY_BUFFER_MS = 45_000; // Refresh 45s prior to 600s TTL expiry
const attachmentUrlCache = new Map<string, CachedSignedEntry>();
const attachmentRetryTracker = new Map<string, number>();
const pdfUrlCache = new Map<
  string,
  { data: PdfSignedUrlResponse; expiresAtMs: number }
>();
const slipUrlCache = new Map<
  string,
  { data: PaymentSlipSignedUrlResponse; expiresAtMs: number }
>();

function cacheKey(contractId: string, attachmentId: string): string {
  return `${contractId}:${attachmentId}`;
}

export function clearSignedUrlCache(): void {
  attachmentUrlCache.clear();
  attachmentRetryTracker.clear();
  pdfUrlCache.clear();
  slipUrlCache.clear();
}

export function getCachedAttachmentSignedUrl(
  contractId: string,
  attachmentId: string
): CachedSignedEntry | null {
  const entry = attachmentUrlCache.get(cacheKey(contractId, attachmentId));
  if (!entry) return null;
  if (entry.isPurged) return entry;
  if (Date.now() >= entry.expiresAtMs) {
    attachmentUrlCache.delete(cacheKey(contractId, attachmentId));
    return null;
  }
  return entry;
}

export function primeAttachmentSignedUrlCache(
  contractId: string,
  items: SignedUrlItem[]
): void {
  const now = Date.now();
  for (const item of items) {
    const ttlMs = Math.max(0, (item.expires_in || 600) * 1000 - SIGNED_URL_SAFETY_BUFFER_MS);
    attachmentUrlCache.set(cacheKey(contractId, item.attachment_id), {
      url: item.url,
      isPurged: item.is_purged,
      expiresAtMs: item.is_purged ? Number.MAX_SAFE_INTEGER : now + ttlMs,
    });
  }
}

/**
 * Auto-refreshes an expired Signed URL at most ONCE per attachment to prevent infinite loops.
 */
export async function refreshExpiredSignedUrlOnce(
  contractId: string,
  attachmentId: string
): Promise<string | null> {
  const key = cacheKey(contractId, attachmentId);
  const attempts = attachmentRetryTracker.get(key) ?? 0;
  if (attempts >= 1) {
    return null;
  }
  attachmentRetryTracker.set(key, attempts + 1);
  attachmentUrlCache.delete(key);

  const batch = await fetchAttachmentSignedUrls(
    contractId,
    [attachmentId],
    true
  );
  const found = batch.items.find((i) => i.attachment_id === attachmentId);
  return found && !found.is_purged ? found.url : null;
}

export function resetSignedUrlRetry(
  contractId: string,
  attachmentId: string
): void {
  attachmentRetryTracker.delete(cacheKey(contractId, attachmentId));
}

// ---------------------------------------------------------------------------
// Core Fetch Wrapper (JWT + Cold Start Detection + Error Mapping)
// ---------------------------------------------------------------------------

interface RequestOptions {
  method?: string;
  body?: unknown;
  formData?: FormData;
  timeoutMs?: number;
  skipAuth?: boolean;
  trackColdStart?: boolean;
}

async function apiRequest<T>(
  path: string,
  options: RequestOptions = {}
): Promise<T> {
  const {
    method = "GET",
    body,
    formData,
    timeoutMs = 65_000, // Generous for Render Free cold start (30-50s)
    skipAuth = false,
    trackColdStart = true,
  } = options;

  const url = `${getApiBaseUrl()}${path}`;
  const headers = new Headers();
  headers.set("Accept", "application/json");

  if (!skipAuth) {
    const token = getAuthToken();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
  }

  let requestBody: BodyInit | undefined;
  if (formData) {
    requestBody = formData;
  } else if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    requestBody = JSON.stringify(body);
  }

  const controller = new AbortController();
  const timeoutHandle = setTimeout(() => controller.abort(), timeoutMs);

  let markedSlow = false;
  const slowHandle = trackColdStart
    ? setTimeout(() => {
        markedSlow = true;
        slowRequestCounter += 1;
        emitColdStartState({
          isWaking: true,
          isOffline: false,
          message:
            "กำลังปลุกเซิร์ฟเวอร์จากโหมดประหยัดพลังงาน (Render Free Cold Start) อาจใช้เวลาประมาณ 20–45 วินาทีในครั้งแรก...",
        });
      }, 3_500)
    : null;

  try {
    const response = await fetch(url, {
      method,
      headers,
      body: requestBody,
      cache: "no-store",
      signal: controller.signal,
    });

    if (trackColdStart) {
      emitColdStartState({
        isWaking: false,
        isOffline: false,
        lastHealthyAt: Date.now(),
        message: null,
      });
    }

    if (!response.ok) {
      let errorCode = `HTTP_${response.status}`;
      let detail = response.statusText || "Request failed";
      let extra: Record<string, unknown> | undefined;

      try {
        const parsed = (await response.json()) as Record<string, unknown>;
        if (typeof parsed.error_code === "string") {
          errorCode = parsed.error_code;
        }
        if (typeof parsed.detail === "string") {
          detail = parsed.detail;
        } else if (Array.isArray(parsed.detail)) {
          detail = parsed.detail
            .map((item) => {
              if (typeof item === "object" && item && "msg" in item) {
                return String((item as { msg: unknown }).msg);
              }
              return String(item);
            })
            .join(", ");
        }
        if (parsed.extra && typeof parsed.extra === "object") {
          extra = parsed.extra as Record<string, unknown>;
        }
      } catch {
        // Non-JSON error body
      }

      throw new ApiError(response.status, errorCode, detail, extra);
    }

    if (response.status === 204) {
      return undefined as T;
    }

    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) {
      throw err;
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      if (trackColdStart) {
        emitColdStartState({
          isWaking: false,
          isOffline: true,
          message:
            "เซิร์ฟเวอร์ตอบสนองช้ากว่าปกติ (อาจกำลังเริ่มทำงานใหม่) กดลองเชื่อมต่ออีกครั้งได้ทันที",
        });
      }
      throw new ApiError(0, "TIMEOUT_ERROR", "Request timed out");
    }
    if (trackColdStart) {
      emitColdStartState({
        isWaking: false,
        isOffline: true,
        message:
          "ยังไม่สามารถเชื่อมต่อ API ได้ในขณะนี้ (Render Free อาจกำลังตื่นจากโหมดหลับ หรือยังไม่ได้เปิดเซิร์ฟเวอร์)",
      });
    }
    throw new ApiError(
      0,
      "NETWORK_ERROR",
      err instanceof Error ? err.message : "Network error"
    );
  } finally {
    clearTimeout(timeoutHandle);
    if (slowHandle) clearTimeout(slowHandle);
    if (markedSlow) {
      slowRequestCounter = Math.max(0, slowRequestCounter - 1);
      if (slowRequestCounter === 0 && coldStartState.isWaking) {
        emitColdStartState({ isWaking: false });
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Endpoint Functions
// ---------------------------------------------------------------------------

export async function checkApiHealth(): Promise<HealthResponse> {
  return apiRequest<HealthResponse>("/health", {
    skipAuth: true,
    timeoutMs: 65_000,
    trackColdStart: true,
  });
}

// Properties
export async function listProperties(
  propertyType?: PropertyType
): Promise<PropertyListResponse> {
  const qs = propertyType ? `?property_type=${encodeURIComponent(propertyType)}` : "";
  return apiRequest<PropertyListResponse>(`/api/v1/properties${qs}`);
}

export async function createProperty(
  payload: PropertyCreate
): Promise<PropertyOut> {
  return apiRequest<PropertyOut>("/api/v1/properties", {
    method: "POST",
    body: payload,
  });
}

// Contracts
export async function listContracts(
  status?: ContractStatus,
  documentType?: DocumentType
): Promise<ContractListResponse> {
  const params = new URLSearchParams();
  if (status) params.set("status", status);
  if (documentType) params.set("document_type", documentType);
  const qs = params.toString() ? `?${params.toString()}` : "";
  return apiRequest<ContractListResponse>(`/api/v1/contracts${qs}`);
}

export async function createContract(
  payload: ContractCreate
): Promise<ContractOut> {
  return apiRequest<ContractOut>("/api/v1/contracts", {
    method: "POST",
    body: payload,
  });
}

export async function getContract(contractId: string): Promise<ContractDetailOut> {
  return apiRequest<ContractDetailOut>(`/api/v1/contracts/${contractId}`);
}

export async function updateContract(
  contractId: string,
  payload: ContractUpdate
): Promise<ContractOut> {
  return apiRequest<ContractOut>(`/api/v1/contracts/${contractId}`, {
    method: "PATCH",
    body: payload,
  });
}

export async function addContractParty(
  contractId: string,
  payload: ContractPartyCreate
): Promise<ContractPartyOut> {
  return apiRequest<ContractPartyOut>(
    `/api/v1/contracts/${contractId}/parties`,
    {
      method: "POST",
      body: payload,
    }
  );
}

export async function submitContract(contractId: string): Promise<ContractOut> {
  return apiRequest<ContractOut>(`/api/v1/contracts/${contractId}/submit`, {
    method: "POST",
  });
}

export async function voidContract(
  contractId: string,
  reason?: string
): Promise<ContractOut> {
  return apiRequest<ContractOut>(`/api/v1/contracts/${contractId}/void`, {
    method: "POST",
    body: reason ? { reason } : {},
  });
}

// PDPA Consent
export async function recordPdpaConsent(
  contractId: string,
  payload: ConsentCreate = {}
): Promise<ConsentOut> {
  return apiRequest<ConsentOut>(`/api/v1/contracts/${contractId}/consents`, {
    method: "POST",
    body: {
      purpose: payload.purpose ?? "IDENTITY_DOCUMENT_PROCESSING",
      consent_version: payload.consent_version ?? "v1.0",
      consented: payload.consented ?? true,
    },
  });
}

// Attachments
export async function uploadAttachment(
  contractId: string,
  params: {
    file: File;
    category: AttachmentCategory;
    room_tag?: string | null;
    caption?: string | null;
    sort_order?: number | null;
  }
): Promise<AttachmentOut> {
  const formData = new FormData();
  formData.append("file", params.file);
  formData.append("category", params.category);
  if (params.room_tag) formData.append("room_tag", params.room_tag);
  if (params.caption) formData.append("caption", params.caption.slice(0, 100));
  if (params.sort_order !== undefined && params.sort_order !== null) {
    formData.append("sort_order", String(params.sort_order));
  }

  return apiRequest<AttachmentOut>(
    `/api/v1/contracts/${contractId}/attachments`,
    {
      method: "POST",
      formData,
      timeoutMs: 90_000,
    }
  );
}

export async function reorderAttachments(
  contractId: string,
  items: AttachmentReorderItem[]
): Promise<AttachmentReorderResponse> {
  return apiRequest<AttachmentReorderResponse>(
    `/api/v1/contracts/${contractId}/attachments/reorder`,
    {
      method: "PATCH",
      body: { items },
    }
  );
}

export async function deleteAttachment(
  contractId: string,
  attachmentId: string
): Promise<AttachmentDeleteResponse> {
  const res = await apiRequest<AttachmentDeleteResponse>(
    `/api/v1/contracts/${contractId}/attachments/${attachmentId}`,
    {
      method: "DELETE",
    }
  );
  attachmentUrlCache.delete(cacheKey(contractId, attachmentId));
  attachmentRetryTracker.delete(cacheKey(contractId, attachmentId));
  return res;
}

export async function fetchAttachmentSignedUrls(
  contractId: string,
  attachmentIds?: string[],
  forceRefresh = false
): Promise<SignedUrlBatchResponse> {
  if (!forceRefresh && attachmentIds && attachmentIds.length > 0) {
    const cachedItems: SignedUrlItem[] = [];
    const missingIds: string[] = [];

    for (const id of attachmentIds) {
      const cached = getCachedAttachmentSignedUrl(contractId, id);
      if (cached) {
        cachedItems.push({
          attachment_id: id,
          category: "CHECKIN_CONDITION",
          is_purged: cached.isPurged,
          url: cached.url,
          expires_in: Math.max(
            0,
            Math.floor((cached.expiresAtMs - Date.now()) / 1000)
          ),
        });
      } else {
        missingIds.push(id);
      }
    }

    if (missingIds.length === 0) {
      return { items: cachedItems, expires_in: 600 };
    }

    const fresh = await apiRequest<SignedUrlBatchResponse>(
      `/api/v1/contracts/${contractId}/attachments/signed-urls`,
      {
        method: "POST",
        body: { attachment_ids: missingIds },
      }
    );
    primeAttachmentSignedUrlCache(contractId, fresh.items);
    return {
      items: [...cachedItems, ...fresh.items],
      expires_in: fresh.expires_in,
    };
  }

  const res = await apiRequest<SignedUrlBatchResponse>(
    `/api/v1/contracts/${contractId}/attachments/signed-urls`,
    {
      method: "POST",
      body: attachmentIds ? { attachment_ids: attachmentIds } : {},
    }
  );
  primeAttachmentSignedUrlCache(contractId, res.items);
  return res;
}

// Signing (OTP + PNG Signature)
export async function requestSigningOtp(
  contractId: string,
  partyId?: string | null
): Promise<RequestOtpResponse> {
  return apiRequest<RequestOtpResponse>(
    `/api/v1/contracts/${contractId}/sign/request-otp`,
    {
      method: "POST",
      body: partyId ? { party_id: partyId } : {},
    }
  );
}

export async function signContract(
  contractId: string,
  payload: SignContractRequest
): Promise<SignContractResponse> {
  return apiRequest<SignContractResponse>(
    `/api/v1/contracts/${contractId}/sign`,
    {
      method: "POST",
      body: payload,
    }
  );
}

// PDF Polling, Signed URL & Retry
export async function getPdfStatus(
  contractId: string
): Promise<PdfStatusResponse> {
  return apiRequest<PdfStatusResponse>(
    `/api/v1/contracts/${contractId}/pdf/status`,
    {
      trackColdStart: false,
    }
  );
}

export async function getPdfSignedUrl(
  contractId: string,
  forceRefresh = false
): Promise<PdfSignedUrlResponse> {
  if (!forceRefresh) {
    const cached = pdfUrlCache.get(contractId);
    if (cached && Date.now() < cached.expiresAtMs) {
      return cached.data;
    }
  }
  const data = await apiRequest<PdfSignedUrlResponse>(
    `/api/v1/contracts/${contractId}/pdf/signed-url`
  );
  const ttlMs = Math.max(
    0,
    (data.expires_in || 600) * 1000 - SIGNED_URL_SAFETY_BUFFER_MS
  );
  pdfUrlCache.set(contractId, { data, expiresAtMs: Date.now() + ttlMs });
  return data;
}

export async function retryPdfGeneration(
  contractId: string
): Promise<PdfStatusResponse> {
  pdfUrlCache.delete(contractId);
  return apiRequest<PdfStatusResponse>(
    `/api/v1/contracts/${contractId}/pdf/retry`,
    {
      method: "POST",
    }
  );
}

// Audit Logs
export async function listAuditLogs(
  contractId: string,
  limit = 100,
  offset = 0
): Promise<AuditLogListResponse> {
  return apiRequest<AuditLogListResponse>(
    `/api/v1/contracts/${contractId}/audit-logs?limit=${limit}&offset=${offset}`
  );
}

// Phase 6: Guest Link, PromptPay EMVCo Payments & Convert Booking to Lease
export async function issueGuestSignerLink(
  contractId: string,
  partyId: string,
  options?: { expires_minutes?: number; target_path?: "payment" | "sign" }
): Promise<GuestSignerLinkResponse> {
  return apiRequest<GuestSignerLinkResponse>(
    `/api/v1/contracts/${contractId}/parties/${partyId}/guest-link`,
    {
      method: "POST",
      body: options ?? {},
    }
  );
}

export async function listContractPayments(
  contractId: string
): Promise<ContractPaymentListResponse> {
  return apiRequest<ContractPaymentListResponse>(
    `/api/v1/contracts/${contractId}/payments`
  );
}

export async function createContractPayment(
  contractId: string,
  payload: ContractPaymentCreate
): Promise<ContractPaymentOut> {
  return apiRequest<ContractPaymentOut>(
    `/api/v1/contracts/${contractId}/payments`,
    {
      method: "POST",
      body: payload,
    }
  );
}

export async function getPaymentPromptPayQr(
  contractId: string,
  paymentId: string
): Promise<PromptPayQrResponse> {
  return apiRequest<PromptPayQrResponse>(
    `/api/v1/contracts/${contractId}/payments/${paymentId}/qr`
  );
}

export async function uploadPaymentSlip(
  contractId: string,
  paymentId: string,
  params: { file: File; transfer_ref_no?: string | null }
): Promise<ContractPaymentOut> {
  const formData = new FormData();
  formData.append("file", params.file);
  if (params.transfer_ref_no?.trim()) {
    formData.append("transfer_ref_no", params.transfer_ref_no.trim());
  }
  const res = await apiRequest<ContractPaymentOut>(
    `/api/v1/contracts/${contractId}/payments/${paymentId}/slip`,
    {
      method: "POST",
      formData,
      timeoutMs: 90_000,
    }
  );
  slipUrlCache.delete(cacheKey(contractId, paymentId));
  return res;
}

export async function getPaymentSlipSignedUrl(
  contractId: string,
  paymentId: string,
  forceRefresh = false
): Promise<PaymentSlipSignedUrlResponse> {
  const key = cacheKey(contractId, paymentId);
  if (!forceRefresh) {
    const cached = slipUrlCache.get(key);
    if (cached && Date.now() < cached.expiresAtMs) {
      return cached.data;
    }
  }
  const data = await apiRequest<PaymentSlipSignedUrlResponse>(
    `/api/v1/contracts/${contractId}/payments/${paymentId}/slip/signed-url`
  );
  const ttlMs = Math.max(
    0,
    (data.expires_in || 600) * 1000 - SIGNED_URL_SAFETY_BUFFER_MS
  );
  slipUrlCache.set(key, { data, expiresAtMs: Date.now() + ttlMs });
  return data;
}

export async function verifyOrRejectPayment(
  contractId: string,
  paymentId: string,
  payload: { action: "VERIFY" | "REJECT"; rejection_reason?: string | null }
): Promise<ContractPaymentOut> {
  return apiRequest<ContractPaymentOut>(
    `/api/v1/contracts/${contractId}/payments/${paymentId}/verify`,
    {
      method: "POST",
      body: payload,
    }
  );
}

export async function convertBookingToLease(
  bookingId: string,
  payload: ConvertBookingToLeaseRequest
): Promise<ConvertBookingToLeaseResponse> {
  return apiRequest<ConvertBookingToLeaseResponse>(
    `/api/v1/contracts/${bookingId}/convert-to-lease`,
    {
      method: "POST",
      body: payload,
    }
  );
}
