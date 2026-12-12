export type PropertyType = "CONDO" | "HOUSE" | "TOWNHOME";
export type DocumentType = "BOOKING" | "LEASE";
export type LanguageMode = "TH" | "EN" | "TH_EN";
export type PaymentPurpose = "BOOKING_FEE" | "SECURITY_DEPOSIT" | "ADVANCE_RENT";
export type PaymentStatus = "PENDING" | "SLIP_UPLOADED" | "VERIFIED" | "REJECTED";

export type ContractStatus =
  | "DRAFT"
  | "PENDING_REVIEW"
  | "PENDING_SIGNATURE"
  | "ACTIVE"
  | "ENDED"
  | "VOID"
  | "EXPIRED"
  | "FORFEITED";

export type PartyRole = "LANDLORD" | "TENANT" | "WITNESS" | "AGENT";
export type SignStatus = "PENDING" | "VIEWED" | "SIGNED" | "REJECTED";
export type AttachmentCategory =
  | "IDENTITY_OWNERSHIP"
  | "CHECKIN_CONDITION"
  | "INVENTORY";
export type PdfStatus = "NONE" | "GENERATING" | "COMPLETED" | "FAILED";

export interface HealthResponse {
  status: "ok" | "error";
  database: "connected" | "disconnected";
  storage_provider: string;
}

export interface PropertySpecs {
  // Bilingual optional fields
  project_name_en?: string;
  address_en?: string;
  building_en?: string;
  parking_slot_en?: string;
  // CONDO
  building?: string;
  floor?: string;
  unit_number?: string;
  area_sqm?: number | string;
  parking_slot?: string;
  // HOUSE / TOWNHOME
  house_number?: string;
  title_deed_no?: string;
  area_sqw?: number | string;
  [key: string]: unknown;
}

export interface PropertyCreate {
  property_type: PropertyType;
  project_name?: string | null;
  address_line: string;
  subdistrict?: string | null;
  district?: string | null;
  province?: string | null;
  postal_code?: string | null;
  property_specs: PropertySpecs;
}

export interface PropertyOut {
  id: string;
  owner_id: string;
  property_type: PropertyType;
  project_name: string | null;
  address_line: string;
  subdistrict: string | null;
  district: string | null;
  province: string | null;
  postal_code: string | null;
  property_specs: PropertySpecs;
  created_at: string;
  updated_at: string;
}

export interface PropertyListResponse {
  items: PropertyOut[];
  total: number;
}

export interface UtilityRates {
  water_rate?: string;
  electric_rate?: string;
  initial_water_meter?: string;
  initial_electric_meter?: string;
  [key: string]: unknown;
}

export interface BookingTerms {
  expected_lease_sign_date?: string;
  special_conditions?: string;
  special_conditions_en?: string;
  refund_policy?: string;
  refund_policy_en?: string;
  forfeiture_policy?: string;
  forfeiture_policy_en?: string;
  [key: string]: unknown;
}

export interface BookingCreditSnapshot {
  source_booking_id: string;
  source_booking_code?: string | null;
  source_booking_no?: string | null;
  booking_amount?: string;
  verified_booking_amount: string;
  gross_movein_amount: string;
  net_movein_payable: string;
}

export interface TermsSnapshot {
  special_terms?: string;
  special_terms_en?: string;
  house_rules?: string;
  house_rules_en?: string;
  notes?: string;
  notes_en?: string;
  clauses?: string[];
  tm30_required?: boolean;
  late_fee_per_day?: number | string;
  no_short_term_sublease?: boolean;
  booking_deduction?: BookingCreditSnapshot;
  booking_credit?: BookingCreditSnapshot;
  [key: string]: unknown;
}

export interface ContractCreate {
  property_id: string;
  parent_contract_id?: string | null;
  document_type?: DocumentType;
  language_mode?: LanguageMode;
  source_booking_id?: string | null;
  booking_amount?: number | null;
  booking_expires_at?: string | null;
  booking_terms?: BookingTerms;
  is_business_operator: boolean;
  start_date?: string | null; // YYYY-MM-DD (required for LEASE, optional for BOOKING)
  end_date?: string | null; // YYYY-MM-DD (required for LEASE, optional for BOOKING)
  monthly_rent: number;
  security_deposit: number;
  advance_rent: number;
  payment_due_day: number;
  utility_rates: UtilityRates;
  terms_snapshot: TermsSnapshot;
}

export interface ContractUpdate {
  language_mode?: LanguageMode;
  booking_amount?: number | null;
  booking_expires_at?: string | null;
  booking_terms?: BookingTerms;
  is_business_operator?: boolean;
  start_date?: string | null;
  end_date?: string | null;
  monthly_rent?: number;
  security_deposit?: number;
  advance_rent?: number;
  payment_due_day?: number;
  utility_rates?: UtilityRates;
  terms_snapshot?: TermsSnapshot;
}

export interface ContractPartyCreate {
  user_id?: string | null;
  role: PartyRole;
  signing_order: number;
  signer_name: string;
  signer_name_en?: string | null;
  signer_email: string;
  signer_phone?: string | null;
}

export interface ContractPartyOut {
  id: string;
  contract_id: string;
  user_id: string | null;
  role: PartyRole;
  signing_order: number;
  signer_name: string;
  signer_name_en?: string | null;
  signer_email: string;
  signer_phone: string | null;
  sign_status: SignStatus;
  signed_at: string | null;
  verification_method: string | null;
  created_at: string;
  updated_at: string;
}

export interface AttachmentOut {
  id: string;
  contract_id: string;
  uploaded_by: string;
  category: AttachmentCategory;
  room_tag: string | null;
  caption: string | null;
  sort_order: number;
  mime_type: string;
  file_size_bytes: number;
  has_watermark: boolean;
  captured_at: string | null;
  is_purged: boolean;
  purged_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface BankAccountInfo {
  bank_name?: string;
  account_name?: string;
  account_no?: string;
  [key: string]: unknown;
}

export interface ContractPaymentCreate {
  purpose?: PaymentPurpose;
  amount: number;
  promptpay_target?: string | null;
  bank_account_info?: BankAccountInfo;
}

export interface ContractPaymentOut {
  id: string;
  contract_id: string;
  purpose: PaymentPurpose;
  amount: string | number;
  promptpay_target: string | null;
  bank_account_info: BankAccountInfo;
  has_slip: boolean;
  slip_uploaded_at: string | null;
  transfer_ref_no: string | null;
  payment_status: PaymentStatus;
  verified_by: string | null;
  verified_at: string | null;
  rejection_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface ContractPaymentListResponse {
  items: ContractPaymentOut[];
  total: number;
}

export interface PromptPayQrResponse {
  payment_id: string;
  contract_id: string;
  purpose: PaymentPurpose;
  amount: string | number;
  promptpay_target: string;
  promptpay_target_masked: string;
  bank_account_info: BankAccountInfo;
  payload?: string;
  qr_image_base64?: string;
  emvco_payload: string;
  qr_png_base64: string;
}

export interface PaymentSlipSignedUrlResponse {
  payment_id: string;
  url: string;
  expires_in: number;
}

export interface GuestSignerLinkResponse {
  party_id: string;
  contract_id: string;
  role: PartyRole;
  signer_name: string;
  signer_email: string;
  token: string;
  expires_in_minutes: number;
  guest_url: string;
}

export interface ConvertBookingToLeaseRequest {
  start_date: string;
  end_date: string;
  monthly_rent?: number;
  security_deposit?: number;
  advance_rent?: number;
  payment_due_day?: number;
  is_business_operator?: boolean;
  language_mode?: LanguageMode;
  utility_rates?: UtilityRates;
  terms_snapshot?: TermsSnapshot;
}

export interface ConvertBookingToLeaseResponse {
  lease: ContractDetailOut;
  source_booking_id: string;
  source_booking_status: ContractStatus;
  verified_booking_amount: string | number;
  gross_movein_amount: string | number;
  net_movein_payable: string | number;
}

export interface ContractOut {
  id: string;
  contract_code?: string | null;
  contract_no: string | null;
  property_id: string;
  created_by: string;
  parent_contract_id: string | null;
  document_type: DocumentType;
  language_mode: LanguageMode;
  source_booking_id: string | null;
  booking_amount: string | number | null;
  booking_expires_at: string | null;
  booking_terms: BookingTerms;
  status: ContractStatus;
  is_business_operator: boolean;
  start_date: string | null;
  end_date: string | null;
  monthly_rent: string | number;
  security_deposit: string | number;
  advance_rent: string | number;
  payment_due_day: number;
  utility_rates: UtilityRates;
  terms_snapshot: TermsSnapshot;
  is_locked: boolean;
  locked_at: string | null;
  pdf_status: PdfStatus;
  pdf_error_message: string | null;
  final_pdf_sha256: string | null;
  total_pdf_pages: number | null;
  identity_purge_after: string | null;
  created_at: string;
  updated_at: string;
}

export interface ContractDetailOut extends ContractOut {
  property: PropertyOut | null;
  parties: ContractPartyOut[];
  attachments: AttachmentOut[];
  payments: ContractPaymentOut[];
}

export interface ContractListResponse {
  items: ContractOut[];
  total: number;
}

export interface ConsentCreate {
  purpose?: string;
  consent_version?: string;
  consented?: boolean;
}

export interface ConsentOut {
  id: string;
  user_id: string;
  contract_id: string | null;
  purpose: string;
  consent_version: string;
  consented: boolean;
  consented_at: string;
  revoked_at: string | null;
  created_at: string;
}

export interface AttachmentReorderItem {
  attachment_id: string;
  sort_order: number;
}

export interface AttachmentReorderResponse {
  items: AttachmentOut[];
}

export interface AttachmentDeleteResponse {
  deleted: boolean;
  attachment_id: string;
}

export interface SignedUrlItem {
  attachment_id: string;
  category: AttachmentCategory;
  is_purged: boolean;
  url: string | null;
  expires_in: number;
}

export interface SignedUrlBatchResponse {
  items: SignedUrlItem[];
  expires_in: number;
}

export interface AuditLogOut {
  id: number;
  contract_id: string | null;
  actor_user_id: string | null;
  actor_party_id: string | null;
  event_type: string;
  ip_address: string | null;
  user_agent: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface AuditLogListResponse {
  items: AuditLogOut[];
  total: number;
}

export interface RequestOtpResponse {
  sent: boolean;
  party_id: string;
  masked_email: string;
  expires_at: string;
  expires_in_seconds: number;
  dev_skipped: boolean;
  debug_otp: string | null;
}

export interface SignContractRequest {
  otp_code: string;
  signature_png_base64: string;
  accepted_terms: boolean;
  party_id?: string | null;
  verify_payment_now?: boolean;
}

export interface SignContractResponse {
  party: ContractPartyOut;
  contract_id: string;
  contract_status: ContractStatus;
  is_locked: boolean;
  all_parties_signed: boolean;
  pdf_status: PdfStatus;
}

export interface PdfStatusResponse {
  contract_id: string;
  contract_status: ContractStatus;
  pdf_status: PdfStatus;
  pdf_error_message: string | null;
  final_pdf_sha256: string | null;
  total_pdf_pages: number | null;
}

export interface PdfSignedUrlResponse {
  contract_id: string;
  url: string;
  expires_in: number;
  sha256: string | null;
  total_pages: number | null;
  filename: string;
}

export interface DecodedJwtPrincipal {
  tokenType: "user" | "guest_signer";
  userId?: string;
  email?: string;
  partyId?: string;
  contractId?: string;
  exp?: number;
}
