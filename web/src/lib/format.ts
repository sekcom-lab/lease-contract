import type {
  AttachmentCategory,
  ContractStatus,
  DocumentType,
  LanguageMode,
  PartyRole,
  PaymentPurpose,
  PaymentStatus,
  PdfStatus,
  PropertyType,
  SignStatus,
} from "./types";

const THAI_MONTHS_SHORT = [
  "ม.ค.",
  "ก.พ.",
  "มี.ค.",
  "เม.ย.",
  "พ.ค.",
  "มิ.ย.",
  "ก.ค.",
  "ส.ค.",
  "ก.ย.",
  "ต.ค.",
  "พ.ย.",
  "ธ.ค.",
];

export function formatBaht(value: string | number | null | undefined): string {
  const num = Number(value ?? 0);
  if (Number.isNaN(num)) return "0 บาท";
  return `${num.toLocaleString("th-TH", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })} บาท`;
}

export function formatThaiDate(isoDate: string | null | undefined): string {
  if (!isoDate) return "-";
  const raw = isoDate.slice(0, 10);
  const parts = raw.split("-").map(Number);
  if (parts.length !== 3 || parts.some((n) => Number.isNaN(n))) return isoDate;
  const [y, m, d] = parts;
  const monthLabel = THAI_MONTHS_SHORT[m - 1] ?? String(m);
  return `${d} ${monthLabel} ${y + 543}`;
}

export function formatThaiDateTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  try {
    return new Intl.DateTimeFormat("th-TH", {
      timeZone: "Asia/Bangkok",
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(date) + " น.";
  } catch {
    return iso;
  }
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export const PROPERTY_TYPE_LABELS: Record<PropertyType, string> = {
  CONDO: "คอนโดมิเนียม",
  HOUSE: "บ้านเดี่ยว / บ้านพักอาศัย",
  TOWNHOME: "ทาวน์โฮม / ทาวน์เฮาส์",
};

export const CONTRACT_STATUS_META: Record<
  ContractStatus,
  { label: string; badgeClass: string }
> = {
  DRAFT: {
    label: "แบบร่าง",
    badgeClass: "bg-slate-100 text-slate-700 border-slate-200",
  },
  PENDING_REVIEW: {
    label: "รอตรวจสอบ",
    badgeClass: "bg-sky-50 text-sky-700 border-sky-200",
  },
  PENDING_SIGNATURE: {
    label: "รอลงนาม",
    badgeClass: "bg-amber-50 text-amber-800 border-amber-200",
  },
  ACTIVE: {
    label: "มีผลบังคับใช้",
    badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200",
  },
  ENDED: {
    label: "สิ้นสุดสัญญา",
    badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200",
  },
  VOID: {
    label: "ยกเลิก",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
  },
  EXPIRED: {
    label: "ใบจองหมดอายุ",
    badgeClass: "bg-slate-100 text-slate-600 border-slate-300",
  },
  FORFEITED: {
    label: "ริบเงินจอง",
    badgeClass: "bg-rose-50 text-rose-800 border-rose-300",
  },
};

export const PARTY_ROLE_LABELS: Record<PartyRole, string> = {
  LANDLORD: "ผู้ให้เช่า",
  TENANT: "ผู้เช่า",
  WITNESS: "พยาน",
  AGENT: "ตัวแทน / นายหน้า",
};

export const SIGN_STATUS_META: Record<
  SignStatus,
  { label: string; badgeClass: string }
> = {
  PENDING: {
    label: "รอลงนาม",
    badgeClass: "bg-amber-50 text-amber-800 border-amber-200",
  },
  VIEWED: {
    label: "เปิดดูแล้ว",
    badgeClass: "bg-sky-50 text-sky-700 border-sky-200",
  },
  SIGNED: {
    label: "ลงนามแล้ว",
    badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200",
  },
  REJECTED: {
    label: "ปฏิเสธ",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
  },
};

export const PDF_STATUS_META: Record<
  PdfStatus,
  { label: string; badgeClass: string }
> = {
  NONE: {
    label: "ยังไม่สร้าง PDF",
    badgeClass: "bg-slate-100 text-slate-600 border-slate-200",
  },
  GENERATING: {
    label: "กำลังสร้าง PDF...",
    badgeClass: "bg-blue-50 text-blue-700 border-blue-200",
  },
  COMPLETED: {
    label: "PDF พร้อมดาวน์โหลด",
    badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200",
  },
  FAILED: {
    label: "สร้าง PDF ไม่สำเร็จ",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
  },
};

export const CATEGORY_META: Record<
  AttachmentCategory,
  {
    title: string;
    shortTitle: string;
    annex: string;
    description: string;
  }
> = {
  IDENTITY_OWNERSHIP: {
    title: "เอกสารแสดงตัวตน / กรรมสิทธิ์",
    shortTitle: "เอกสารตัวตน",
    annex: "ภาคผนวก ก (2 รูป/หน้า)",
    description:
      "บัตรประชาชน โฉนด หรือหนังสือกรรมสิทธิ์ห้องชุด — ประทับลายน้ำเอียง 35° และลบอัตโนมัติหลังสิ้นสุดสัญญา 90 วันตาม PDPA",
  },
  CHECKIN_CONDITION: {
    title: "สภาพทรัพย์สินและมิเตอร์น้ำ–ไฟ",
    shortTitle: "สภาพห้อง & มิเตอร์",
    annex: "ภาคผนวก ข (4 รูป/หน้า)",
    description:
      "ภาพถ่ายมิเตอร์น้ำประปา–มิเตอร์ไฟฟ้า (ขึ้นหน้าแรกภาคผนวก ข เสมอ) และสภาพห้อง/บ้านก่อนเข้าอยู่พร้อมวัน-เวลาไทย",
  },
  INVENTORY: {
    title: "รายการทรัพย์สินและอุปกรณ์",
    shortTitle: "เฟอร์นิเจอร์/อุปกรณ์",
    annex: "ภาคผนวก ข (4 รูป/หน้า)",
    description:
      "เฟอร์นิเจอร์ เครื่องใช้ไฟฟ้า กุญแจ คีย์การ์ด และอุปกรณ์ตกแต่งที่ส่งมอบพร้อมทรัพย์สิน",
  },
};

export const ROOM_TAG_OPTIONS: Record<
  AttachmentCategory,
  Array<{ value: string; label: string }>
> = {
  IDENTITY_OWNERSHIP: [
    { value: "ID_CARD", label: "บัตรประจำตัวประชาชน" },
    { value: "TITLE_DEED", label: "โฉนดที่ดิน / หนังสือกรรมสิทธิ์ห้องชุด" },
    { value: "POWER_OF_ATTORNEY", label: "หนังสือมอบอำนาจ / เอกสารสิทธิ์" },
  ],
  CHECKIN_CONDITION: [
    { value: "METER_WATER", label: "มิเตอร์น้ำประปา (ขึ้นหน้าแรก)" },
    { value: "METER_ELECTRIC", label: "มิเตอร์ไฟฟ้า (ขึ้นหน้าแรก)" },
    { value: "LIVING_ROOM", label: "ห้องนั่งเล่น" },
    { value: "BEDROOM", label: "ห้องนอน" },
    { value: "BATHROOM", label: "ห้องน้ำ" },
    { value: "KITCHEN", label: "ห้องครัว" },
    { value: "BALCONY", label: "ระเบียง" },
    { value: "PARKING", label: "ที่จอดรถ" },
    { value: "EXTERIOR", label: "ภายนอกอาคาร" },
  ],
  INVENTORY: [
    { value: "LIVING_ROOM", label: "ห้องนั่งเล่น" },
    { value: "BEDROOM", label: "ห้องนอน" },
    { value: "KITCHEN", label: "ห้องครัว / เครื่องใช้ไฟฟ้า" },
    { value: "BATHROOM", label: "ห้องน้ำ / เครื่องทำน้ำอุ่น" },
    { value: "KEYS_CARDS", label: "กุญแจ / คีย์การ์ด / รีโมท" },
  ],
};

export const ROOM_TAG_LABEL_MAP: Record<string, string> = {
  METER_WATER: "มิเตอร์น้ำประปา",
  METER_ELECTRIC: "มิเตอร์ไฟฟ้า",
  LIVING_ROOM: "ห้องนั่งเล่น",
  BEDROOM: "ห้องนอน",
  BATHROOM: "ห้องน้ำ",
  KITCHEN: "ห้องครัว",
  BALCONY: "ระเบียง",
  PARKING: "ที่จอดรถ",
  EXTERIOR: "ภายนอกอาคาร",
  ID_CARD: "บัตรประจำตัวประชาชน",
  TITLE_DEED: "โฉนดที่ดิน / น.ส.4",
  POWER_OF_ATTORNEY: "หนังสือมอบอำนาจ",
  KEYS_CARDS: "กุญแจ / คีย์การ์ด",
};

export const CAPTION_QUICK_CHIPS: Record<AttachmentCategory, string[]> = {
  IDENTITY_OWNERSHIP: [
    "สำเนาบัตรประชาชนผู้ให้เช่า (ใช้ทำสัญญาเช่าเท่านั้น)",
    "สำเนาบัตรประชาชนผู้เช่า (ใช้ทำสัญญาเช่าเท่านั้น)",
    "โฉนดที่ดิน / หนังสือกรรมสิทธิ์ห้องชุด",
  ],
  CHECKIN_CONDITION: [
    "เลขมิเตอร์น้ำประปาวันเข้าอยู่",
    "เลขมิเตอร์ไฟฟ้าวันเข้าอยู่",
    "สภาพปกติ ไม่มีรอยขีดข่วน",
    "มีรอยเดิมก่อนเข้าอยู่ (บันทึกไว้เป็นหลักฐาน)",
    "ผนังและพื้นสะอาดเรียบร้อย",
  ],
  INVENTORY: [
    "แอร์เปิดทำความเย็นได้ปกติ พร้อมรีโมท",
    "ตู้เย็น / เครื่องซักผ้าใช้งานได้ปกติ",
    "เตียง ที่นอน และตู้เสื้อผ้าสภาพดี",
    "ส่งมอบกุญแจและคีย์การ์ดครบชุด",
  ],
};

export const DOCUMENT_TYPE_META: Record<
  DocumentType,
  { label: string; shortLabel: string; badgeClass: string }
> = {
  LEASE: {
    label: "สัญญาเช่าฉบับเต็ม",
    shortLabel: "สัญญาเช่า",
    badgeClass: "bg-brand-50 text-brand-800 border-brand-200",
  },
  BOOKING: {
    label: "ใบจองพร้อมโอนเงินจอง",
    shortLabel: "ใบจอง",
    badgeClass: "bg-violet-50 text-violet-800 border-violet-200",
  },
};

export const LANGUAGE_MODE_META: Record<
  LanguageMode,
  { label: string; shortLabel: string; description: string }
> = {
  TH: {
    label: "ภาษาไทย (TH)",
    shortLabel: "TH",
    description: "สัญญาภาษาไทยมาตรฐาน พร้อมสระและวรรณยุกต์ครบถ้วน",
  },
  EN: {
    label: "English (EN)",
    shortLabel: "EN",
    description: "English Residential Lease / Booking Agreement",
  },
  TH_EN: {
    label: "2 ภาษาคู่ขนาน (TH/EN)",
    shortLabel: "TH/EN",
    description:
      "ซ้ายไทย / ขวาอังกฤษ คู่ขนาน 2 คอลัมน์ พร้อมข้อบังคับให้ฉบับภาษาไทยเป็นหลักกรณีขัดแย้ง",
  },
};

export const PAYMENT_PURPOSE_LABELS: Record<PaymentPurpose, string> = {
  BOOKING_FEE: "เงินจองสิทธิ์การเช่า",
  SECURITY_DEPOSIT: "เงินประกันความเสียหาย",
  ADVANCE_RENT: "ค่าเช่าล่วงหน้า",
};

export const PAYMENT_STATUS_META: Record<
  PaymentStatus,
  { label: string; badgeClass: string }
> = {
  PENDING: {
    label: "รอโอนเงิน / แนบสลิป",
    badgeClass: "bg-slate-100 text-slate-700 border-slate-200",
  },
  SLIP_UPLOADED: {
    label: "แนบสลิปแล้ว (รอเจ้าของตรวจสอบ)",
    badgeClass: "bg-amber-50 text-amber-800 border-amber-200",
  },
  VERIFIED: {
    label: "ตรวจรับเงินแล้ว (VERIFIED)",
    badgeClass: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  REJECTED: {
    label: "สลิปไม่ผ่าน (กรุณาแนบใหม่)",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
  },
};

export const AUDIT_EVENT_LABELS: Record<string, string> = {
  CONTRACT_CREATED: "สร้างร่างสัญญาเช่า / ใบจอง",
  CONTRACT_UPDATED: "แก้ไขรายละเอียดเอกสาร",
  PARTY_ADDED: "เพิ่มรายชื่อคู่สัญญา",
  CONTRACT_SUBMITTED: "ส่งเอกสารเข้าสู่ขั้นตอนลงนาม",
  CONTRACT_VOIDED: "ยกเลิกเอกสาร",
  PDPA_CONSENT_RECORDED: "บันทึกความยินยอม PDPA",
  ATTACHMENT_UPLOADED: "อัปโหลดรูปภาพแนบท้าย",
  ATTACHMENTS_REORDERED: "จัดเรียงลำดับรูปภาพแนบ",
  ATTACHMENT_DELETED: "ลบรูปภาพแนบ",
  OTP_REQUESTED: "ขอรหัส OTP ยืนยันการลงนามทางอีเมล",
  OTP_VERIFICATION_FAILED: "กรอกรหัส OTP ไม่ถูกต้อง",
  PARTY_SIGNED: "คู่สัญญาลงนามอิเล็กทรอนิกส์สำเร็จ",
  PDF_GENERATED: "สร้างไฟล์ PDF ฉบับสมบูรณ์สำเร็จ",
  PDF_GENERATION_FAILED: "การสร้างไฟล์ PDF ขัดข้อง",
  PDF_RETRY_REQUESTED: "สั่งสร้างไฟล์ PDF ใหม่",
  PDPA_IDENTITY_PURGED: "ลบเอกสารแสดงตัวตนตามรอบ PDPA อัตโนมัติ",
  GUEST_SIGNER_LINK_ISSUED: "สร้างลิงก์ Guest สำหรับลูกค้า",
  PAYMENT_CREATED: "สร้างรายการเรียกชำระเงิน / PromptPay",
  PAYMENT_SLIP_UPLOADED: "อัปโหลดสลิปโอนเงิน",
  PAYMENT_VERIFIED: "เจ้าของตรวจรับสลิปโอนเงินแล้ว (VERIFIED)",
  PAYMENT_REJECTED: "เจ้าของปฏิเสธสลิปโอนเงิน",
  BOOKING_CONVERTED_TO_LEASE: "แปลงใบจองเป็นสัญญาเช่าฉบับเต็ม",
  LEASE_CREATED_FROM_BOOKING: "สร้างสัญญาเช่าจากใบจองพร้อมหักยอดจองอัตโนมัติ",
};
