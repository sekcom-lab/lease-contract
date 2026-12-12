"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  Check,
  CheckCircle2,
  Copy,
  Link2,
  Loader2,
  Plus,
  QrCode,
  RefreshCw,
  Share2,
  ShieldCheck,
  UploadCloud,
  XCircle,
} from "lucide-react";
import {
  ApiError,
  createContractPayment,
  decodeAuthPrincipal,
  getContract,
  getPaymentPromptPayQr,
  getPaymentSlipSignedUrl,
  issueGuestSignerLink,
  uploadPaymentSlip,
  verifyOrRejectPayment,
} from "@/lib/api";
import {
  PARTY_ROLE_LABELS,
  PAYMENT_PURPOSE_LABELS,
  PAYMENT_STATUS_META,
  formatBaht,
  formatThaiDateTime,
} from "@/lib/format";
import { preResizeImageForUpload } from "@/lib/imageResize";
import type {
  ContractDetailOut,
  ContractPaymentOut,
  GuestSignerLinkResponse,
  PromptPayQrResponse,
} from "@/lib/types";
import { ContractStepNav } from "@/components/ContractStepNav";

export default function ContractPaymentPage() {
  const params = useParams<{ id: string }>();
  const contractId = params.id;

  const [contract, setContract] = useState<ContractDetailOut | null>(null);
  const [qrMap, setQrMap] = useState<Record<string, PromptPayQrResponse>>({});
  const [slipUrlMap, setSlipUrlMap] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Create payment form (owner)
  const [amountInput, setAmountInput] = useState("");
  const [promptpayInput, setPromptpayInput] = useState("");
  const [bankName, setBankName] = useState("");
  const [accountName, setAccountName] = useState("");
  const [accountNo, setAccountNo] = useState("");
  const [creatingPayment, setCreatingPayment] = useState(false);

  // Slip upload state
  const [transferRefMap, setTransferRefMap] = useState<Record<string, string>>({});
  const [uploadingPaymentId, setUploadingPaymentId] = useState<string | null>(null);

  // Verification state (owner)
  const [verifyingPaymentId, setVerifyingPaymentId] = useState<string | null>(null);
  const [rejectReasonMap, setRejectReasonMap] = useState<Record<string, string>>({});

  // Guest link generator (owner)
  const [issuingLinkFor, setIssuingLinkFor] = useState<string | null>(null);
  const [guestLinks, setGuestLinks] = useState<Record<string, GuestSignerLinkResponse>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const principal = useMemo(() => decodeAuthPrincipal(), []);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const detail = await getContract(contractId);
      setContract(detail);
      if (detail.booking_amount && !amountInput) {
        setAmountInput(String(detail.booking_amount));
      }

      const nextQr: Record<string, PromptPayQrResponse> = {};
      const nextSlips: Record<string, string> = {};

      await Promise.allSettled(
        detail.payments.map(async (pay) => {
          if (pay.promptpay_target) {
            try {
              const qr = await getPaymentPromptPayQr(contractId, pay.id);
              nextQr[pay.id] = qr;
            } catch {
              // Ignore QR load error
            }
          }
          if (pay.has_slip) {
            try {
              const signed = await getPaymentSlipSignedUrl(contractId, pay.id);
              nextSlips[pay.id] = signed.url;
            } catch {
              // Ignore slip signed URL error
            }
          }
        })
      );

      setQrMap(nextQr);
      setSlipUrlMap(nextSlips);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดข้อมูลการชำระเงินจองได้"
      );
    } finally {
      setLoading(false);
    }
  }, [contractId, amountInput]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  // Owner = creator OR registered LANDLORD/AGENT party (matches backend _require_landlord_or_agent_access)
  const isOwner = Boolean(
    principal?.tokenType === "user" &&
      contract &&
      (principal.userId === contract.created_by ||
        contract.parties.some(
          (p) =>
            (p.role === "LANDLORD" || p.role === "AGENT") &&
            ((p.user_id && p.user_id === principal.userId) ||
              (principal.email &&
                p.signer_email.toLowerCase() === principal.email.toLowerCase()))
        ))
  );

  // Silent refresh: when a memory-cached slip Signed URL expires (img onError), re-fetch once per payment
  const [slipRefreshed, setSlipRefreshed] = useState<Record<string, boolean>>({});
  const handleSlipImageError = async (paymentId: string) => {
    if (slipRefreshed[paymentId]) return;
    setSlipRefreshed((prev) => ({ ...prev, [paymentId]: true }));
    try {
      const fresh = await getPaymentSlipSignedUrl(contractId, paymentId, true);
      setSlipUrlMap((prev) => ({ ...prev, [paymentId]: fresh.url }));
    } catch {
      // Keep existing placeholder
    }
  };

  const handleShareGuestLink = async (key: string, url: string) => {
    const text = `ลิงก์ชำระเงินจองและลงนามเอกสาร ${contract?.contract_code || contract?.contract_no || ""} / Booking payment & e-signature link`;
    if (typeof navigator !== "undefined" && typeof navigator.share === "function") {
      try {
        await navigator.share({ title: "Lease Contract", text, url });
        return;
      } catch {
        // user cancelled -> fall back to LINE
      }
    }
    window.open(
      `https://line.me/R/share?text=${encodeURIComponent(`${text}\n${url}`)}`,
      "_blank",
      "noopener,noreferrer"
    );
    setCopiedId(`share-${key}`);
    setTimeout(() => setCopiedId(null), 2200);
  };

  const handleCreatePayment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!contract || creatingPayment) return;
    const amt = Number(amountInput);
    if (!amt || amt <= 0) {
      setError("กรุณาระบุจำนวนเงินจองมากกว่า 0 บาท");
      return;
    }

    setCreatingPayment(true);
    setError(null);
    setSuccessMsg(null);
    try {
      await createContractPayment(contractId, {
        purpose: "BOOKING_FEE",
        amount: amt,
        promptpay_target: promptpayInput.trim() || null,
        bank_account_info: {
          ...(bankName.trim() ? { bank_name: bankName.trim() } : {}),
          ...(accountName.trim() ? { account_name: accountName.trim() } : {}),
          ...(accountNo.trim() ? { account_no: accountNo.trim() } : {}),
        },
      });
      setSuccessMsg("สร้างรายการชำระเงินจองพร้อม PromptPay QR ล็อกยอดเรียบร้อยแล้ว");
      await loadData();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "ไม่สามารถสร้างรายการชำระเงินได้"
      );
    } finally {
      setCreatingPayment(false);
    }
  };

  const handleUploadSlip = async (payment: ContractPaymentOut, file: File) => {
    setUploadingPaymentId(payment.id);
    setError(null);
    setSuccessMsg(null);
    try {
      const prepared = await preResizeImageForUpload(file);
      await uploadPaymentSlip(contractId, payment.id, {
        file: prepared.file,
        transfer_ref_no: transferRefMap[payment.id] || null,
      });
      setSuccessMsg(
        "อัปโหลดสลิปโอนเงินเรียบร้อยแล้ว! ขั้นตอนถัดไปสามารถกดไปหน้าลงนาม OTP เพื่อรับรองการจองได้ทันที"
      );
      await loadData();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถอัปโหลดสลิปโอนเงินได้ กรุณาลองใหม่อีกครั้ง"
      );
    } finally {
      setUploadingPaymentId(null);
    }
  };

  const handleVerifyPayment = async (
    paymentId: string,
    action: "VERIFY" | "REJECT"
  ) => {
    if (verifyingPaymentId) return;
    const reason = (rejectReasonMap[paymentId] || "").trim();
    if (action === "REJECT" && !reason) {
      setError("กรุณาระบุเหตุผลก่อนกดปฏิเสธสลิปโอนเงิน");
      return;
    }

    setVerifyingPaymentId(paymentId);
    setError(null);
    setSuccessMsg(null);
    try {
      await verifyOrRejectPayment(contractId, paymentId, {
        action,
        rejection_reason: action === "REJECT" ? reason : null,
      });
      setSuccessMsg(
        action === "VERIFY"
          ? "ยืนยันรับเงินจอง (VERIFIED) เรียบร้อยแล้ว! เจ้าของสามารถลงนามรับจองในหน้า S5 ได้ทันที"
          : "บันทึกการปฏิเสธสลิปแล้ว ลูกค้าสามารถแนบสลิปใหม่ได้ทันที"
      );
      await loadData();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "ไม่สามารถอัปเดตสถานะการตรวจรับเงินได้"
      );
    } finally {
      setVerifyingPaymentId(null);
    }
  };

  const handleIssueGuestLink = async (partyId: string) => {
    setIssuingLinkFor(partyId);
    setError(null);
    try {
      const link = await issueGuestSignerLink(contractId, partyId, {
        expires_minutes: 1440,
        target_path: "payment",
      });
      setGuestLinks((prev) => ({ ...prev, [partyId]: link }));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "ไม่สามารถสร้างลิงก์ Guest ได้"
      );
    } finally {
      setIssuingLinkFor(null);
    }
  };

  const handleCopyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(key);
      setTimeout(() => setCopiedId(null), 2200);
    } catch {
      setError("ไม่สามารถคัดลอกข้อความอัตโนมัติได้ กรุณาคัดลอกด้วยตนเอง");
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
        <p className="text-sm font-medium">กำลังโหลดข้อมูล PromptPay QR และสลิปโอนเงิน...</p>
      </div>
    );
  }

  if (!contract) {
    return (
      <div className="rounded-2xl bg-rose-50 border border-rose-200 p-5 text-sm text-rose-800">
        {error || "ไม่พบข้อมูลเอกสาร"}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <ContractStepNav
        contractId={contractId}
        contractNo={contract.contract_code || contract.contract_no}
        status={contract.status}
        documentType={contract.document_type}
        languageMode={contract.language_mode}
        isLocked={contract.is_locked}
        activeStep="payment"
      />

      {error && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-200 p-3.5 text-xs sm:text-sm text-rose-800 flex items-start gap-2.5"
        >
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {successMsg && (
        <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3.5 text-xs sm:text-sm text-emerald-800 flex items-start gap-2.5">
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
          <span>{successMsg}</span>
        </div>
      )}

      {/* Owner Section: Share Guest Link for On-Site Customer */}
      {isOwner && contract.parties.length > 0 && (
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm sm:text-base font-bold text-slate-900 flex items-center gap-2">
                <Link2 className="w-5 h-5 text-violet-700" />
                ส่งลิงก์ Guest ให้ลูกค้าสแกนจ่าย แนบสลิป และเซ็นรับรอง
              </h2>
              <p className="text-xs text-slate-500 mt-0.5">
                ลิงก์แบบ Scoped Token จำกัดสิทธิ์เฉพาะเอกสารฉบับนี้เท่านั้น (อายุ 24 ชั่วโมง)
              </p>
            </div>
          </div>

          <div className="space-y-2">
            {contract.parties
              .filter((p) => p.role === "TENANT" || p.role === "WITNESS")
              .map((party) => {
                const issued = guestLinks[party.id];
                return (
                  <div
                    key={party.id}
                    className="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="text-xs">
                        <p className="font-bold text-slate-900">
                          {party.signer_name} ({PARTY_ROLE_LABELS[party.role]})
                        </p>
                        <p className="text-slate-500">{party.signer_email}</p>
                      </div>
                      <button
                        type="button"
                        disabled={issuingLinkFor === party.id}
                        onClick={() => handleIssueGuestLink(party.id)}
                        className="inline-flex items-center gap-1.5 rounded-xl bg-violet-700 hover:bg-violet-800 text-white px-3.5 py-2 text-xs font-bold disabled:opacity-50"
                      >
                        {issuingLinkFor === party.id ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Link2 className="w-3.5 h-3.5" />
                        )}
                        สร้างลิงก์ให้ลูกค้า
                      </button>
                    </div>

                    {issued && (
                      <div className="flex items-center gap-2 bg-white border border-violet-200 rounded-lg p-2">
                        <input
                          type="text"
                          readOnly
                          value={issued.guest_url}
                          className="flex-1 text-[11px] font-mono text-slate-700 bg-transparent focus:outline-none"
                        />
                        <button
                          type="button"
                          onClick={() => handleCopyText(`guest-${party.id}`, issued.guest_url)}
                          className="inline-flex items-center gap-1 rounded-lg bg-violet-50 border border-violet-200 px-2.5 py-1 text-xs font-bold text-violet-800 hover:bg-violet-100 shrink-0"
                        >
                          {copiedId === `guest-${party.id}` ? (
                            <>
                              <Check className="w-3.5 h-3.5 text-emerald-600" />
                              คัดลอกแล้ว
                            </>
                          ) : (
                            <>
                              <Copy className="w-3.5 h-3.5" />
                              คัดลอกลิงก์
                            </>
                          )}
                        </button>
                        <button
                          type="button"
                          onClick={() => handleShareGuestLink(party.id, issued.guest_url)}
                          className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 px-2.5 py-1 text-xs font-bold text-white shrink-0"
                        >
                          <Share2 className="w-3.5 h-3.5" />
                          แชร์ LINE
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
          </div>
        </section>
      )}

      {/* Owner Section: Create Payment Request if none exists */}
      {isOwner && contract.payments.length === 0 && contract.status !== "VOID" && contract.status !== "ENDED" && (
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
          <h2 className="text-sm sm:text-base font-bold text-slate-900 flex items-center gap-2">
            <QrCode className="w-5 h-5 text-brand-700" />
            ตั้งค่า PromptPay QR ล็อกยอดเงินจอง (ฟรี 0 บาท ไม่ใช้ Payment Gateway)
          </h2>

          <form onSubmit={handleCreatePayment} className="space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  ยอดเงินจองที่ล็อกใน QR (บาท) *
                </label>
                <input
                  type="number"
                  min="1"
                  step="0.01"
                  required
                  value={amountInput}
                  onChange={(e) => setAmountInput(e.target.value)}
                  placeholder="เช่น 5000"
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  หมายเลขพร้อมเพย์ (เบอร์มือถือ 10 หลัก / เลขประชาชน 13 หลัก) *
                </label>
                <input
                  type="text"
                  required
                  value={promptpayInput}
                  onChange={(e) => setPromptpayInput(e.target.value)}
                  placeholder="เช่น 0812345678"
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  ชื่อธนาคาร (แสดงประกอบ)
                </label>
                <input
                  type="text"
                  value={bankName}
                  onChange={(e) => setBankName(e.target.value)}
                  placeholder="เช่น ธนาคารกสิกรไทย (KBANK)"
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  ชื่อบัญชีผู้รับเงิน
                </label>
                <input
                  type="text"
                  value={accountName}
                  onChange={(e) => setAccountName(e.target.value)}
                  placeholder="เช่น นายสมชาย ใจดี"
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
              <div className="sm:col-span-2">
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  เลขที่บัญชี (สำรองกรณีไม่สแกน QR)
                </label>
                <input
                  type="text"
                  value={accountNo}
                  onChange={(e) => setAccountNo(e.target.value)}
                  placeholder="เช่น 123-4-56789-0"
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
            </div>

            <button
              type="submit"
              disabled={creatingPayment}
              className="inline-flex items-center gap-2 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-5 py-2.5 text-sm font-bold disabled:opacity-50"
            >
              {creatingPayment ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Plus className="w-4 h-4" />
              )}
              สร้าง PromptPay QR ล็อกยอดเงินจอง
            </button>
          </form>
        </section>
      )}

      {/* Payment Cards: Server-Locked EMVCo PromptPay QR + Slip Upload + Verification */}
      {contract.payments.map((payment) => {
        const statusMeta = PAYMENT_STATUS_META[payment.payment_status];
        const qr = qrMap[payment.id];
        const slipUrl = slipUrlMap[payment.id];
        const isVerified = payment.payment_status === "VERIFIED";

        return (
          <section
            key={payment.id}
            className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-slate-100">
              <div>
                <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
                  <QrCode className="w-5 h-5 text-brand-700" />
                  {PAYMENT_PURPOSE_LABELS[payment.purpose]}
                </h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  ยอดชำระที่ล็อกฝั่ง Server:{" "}
                  <strong className="text-slate-900">
                    {formatBaht(payment.amount)}
                  </strong>
                </p>
              </div>
              <div className="flex items-center gap-2">
                <span
                  className={`inline-flex items-center rounded-full border px-3 py-1 text-xs font-bold ${statusMeta.badgeClass}`}
                >
                  {statusMeta.label}
                </span>
                <button
                  type="button"
                  onClick={loadData}
                  className="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-50"
                  title="รีเฟรชสถานะ"
                >
                  <RefreshCw className="w-4 h-4" />
                </button>
              </div>
            </div>

            {payment.payment_status === "REJECTED" && payment.rejection_reason && (
              <div className="rounded-xl bg-rose-50 border border-rose-200 p-3 text-xs text-rose-800 flex items-start gap-2">
                <XCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                <div>
                  <p className="font-bold">สลิปก่อนหน้าถูกปฏิเสธ:</p>
                  <p>{payment.rejection_reason}</p>
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {/* Left: Server-Locked EMVCo PromptPay QR */}
              <div className="rounded-2xl bg-slate-50 border border-slate-200 p-4 flex flex-col items-center text-center space-y-3">
                <div className="inline-flex items-center gap-1.5 rounded-full bg-blue-900 text-white px-3 py-1 text-[11px] font-bold">
                  Thai QR Payment • PromptPay (EMVCo)
                </div>

                {qr ? (
                  <>
                    <div className="bg-white p-3 rounded-2xl border border-slate-200 shadow-sm">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={qr.qr_image_base64 || qr.qr_png_base64}
                        alt="PromptPay EMVCo QR Code"
                        className="w-52 h-52 object-contain"
                      />
                    </div>
                    <div className="space-y-1 text-xs">
                      <p className="text-lg font-extrabold text-brand-800">
                        {formatBaht(qr.amount)}
                      </p>
                      <p className="text-slate-600">
                        พร้อมเพย์: <strong>{qr.promptpay_target_masked}</strong>
                      </p>
                      {payment.bank_account_info?.account_name && (
                        <p className="text-slate-600">
                          ชื่อบัญชี:{" "}
                          <strong>{String(payment.bank_account_info.account_name)}</strong>
                        </p>
                      )}
                      {payment.bank_account_info?.bank_name && (
                        <p className="text-slate-500">
                          {String(payment.bank_account_info.bank_name)}
                          {payment.bank_account_info.account_no
                            ? ` • ${String(payment.bank_account_info.account_no)}`
                            : ""}
                        </p>
                      )}
                      <button
                        type="button"
                        onClick={() => handleCopyText(`pp-${payment.id}`, qr.promptpay_target)}
                        className="mt-1 inline-flex items-center gap-1 rounded-lg bg-white border border-slate-300 px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-100"
                      >
                        {copiedId === `pp-${payment.id}` ? (
                          <>
                            <Check className="w-3 h-3 text-emerald-600" />
                            คัดลอกเบอร์พร้อมเพย์แล้ว
                          </>
                        ) : (
                          <>
                            <Copy className="w-3 h-3" />
                            คัดลอกหมายเลขพร้อมเพย์
                          </>
                        )}
                      </button>
                    </div>
                  </>
                ) : (
                  <p className="text-xs text-slate-500 py-8">
                    ยังไม่ได้ระบุหมายเลขพร้อมเพย์สำหรับรายการนี้
                  </p>
                )}
              </div>

              {/* Right: Slip Upload (Guest/Tenant) & Verification (Owner) */}
              <div className="space-y-3 flex flex-col justify-between">
                <div className="space-y-3">
                  <h3 className="text-sm font-bold text-slate-900">
                    หลักฐานสลิปโอนเงิน (Private Storage)
                  </h3>

                  {slipUrl ? (
                    <div className="rounded-xl border border-slate-200 bg-slate-50 p-2.5 space-y-2">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={slipUrl}
                        onError={() => handleSlipImageError(payment.id)}
                        alt="สลิปโอนเงินจอง"
                        className="w-full max-h-64 object-contain rounded-lg bg-white border border-slate-100"
                      />
                      <div className="text-[11px] text-slate-600 flex flex-wrap justify-between gap-1">
                        <span>
                          แนบเมื่อ: {formatThaiDateTime(payment.slip_uploaded_at)}
                        </span>
                        {payment.transfer_ref_no && (
                          <span className="font-mono">
                            Ref: {payment.transfer_ref_no}
                          </span>
                        )}
                      </div>
                      {isVerified && (
                        <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-2.5 py-1.5 text-xs font-bold text-emerald-800 flex items-center gap-1.5">
                          <ShieldCheck className="w-4 h-4 text-emerald-600" />
                          ตรวจรับยอดถูกต้องแล้วเมื่อ {formatThaiDateTime(payment.verified_at)} (ล็อกถาวร)
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-6 text-center text-xs text-slate-500">
                      ยังไม่มีการแนบสลิปโอนเงิน
                    </div>
                  )}

                  {/* Upload Slip Controls (available until VERIFIED) */}
                  {!isVerified && contract.status !== "VOID" && contract.status !== "ENDED" && (
                    <div className="rounded-xl bg-blue-50/60 border border-blue-200 p-3 space-y-2.5">
                      <label className="block text-xs font-bold text-brand-900">
                        {payment.has_slip ? "แนบสลิปโอนเงินใหม่" : "แนบสลิปโอนเงินจอง"}
                      </label>
                      <input
                        type="text"
                        value={transferRefMap[payment.id] ?? payment.transfer_ref_no ?? ""}
                        onChange={(e) =>
                          setTransferRefMap((prev) => ({
                            ...prev,
                            [payment.id]: e.target.value,
                          }))
                        }
                        placeholder="เลขที่อ้างอิงสลิป (ไม่บังคับ)"
                        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs"
                      />
                      <label className="inline-flex w-full cursor-pointer items-center justify-center gap-2 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-4 py-2.5 text-xs font-bold shadow-sm">
                        {uploadingPaymentId === payment.id ? (
                          <Loader2 className="w-4 h-4 animate-spin" />
                        ) : (
                          <UploadCloud className="w-4 h-4" />
                        )}
                        <span>
                          {uploadingPaymentId === payment.id
                            ? "กำลังประมวลผลและอัปโหลดสลิป..."
                            : "เลือกรูปสลิปโอนเงิน (JPEG/PNG/HEIC)"}
                        </span>
                        <input
                          type="file"
                          accept="image/*,.heic,.heif"
                          disabled={uploadingPaymentId === payment.id}
                          className="hidden"
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            if (f) handleUploadSlip(payment, f);
                            e.target.value = "";
                          }}
                        />
                      </label>
                    </div>
                  )}

                  {/* Owner Verification Controls */}
                  {isOwner && !isVerified && payment.has_slip && (
                    <div className="rounded-xl bg-emerald-50/70 border border-emerald-200 p-3 space-y-2.5">
                      <p className="text-xs font-bold text-emerald-950">
                        สำหรับเจ้าของทรัพย์: ตรวจสอบยอดเงินเข้าบัญชีแล้วกดยืนยัน
                      </p>
                      <input
                        type="text"
                        value={rejectReasonMap[payment.id] ?? ""}
                        onChange={(e) =>
                          setRejectReasonMap((prev) => ({
                            ...prev,
                            [payment.id]: e.target.value,
                          }))
                        }
                        placeholder="เหตุผลหากต้องการปฏิเสธสลิป (เช่น ยอดไม่ครบ / สลิปไม่ชัด)"
                        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs"
                      />
                      <div className="grid grid-cols-2 gap-2">
                        <button
                          type="button"
                          disabled={verifyingPaymentId === payment.id}
                          onClick={() => handleVerifyPayment(payment.id, "VERIFY")}
                          className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white px-3 py-2 text-xs font-bold disabled:opacity-50"
                        >
                          {verifyingPaymentId === payment.id ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <CheckCircle2 className="w-3.5 h-3.5" />
                          )}
                          ยืนยันรับเงิน (VERIFIED)
                        </button>
                        <button
                          type="button"
                          disabled={verifyingPaymentId === payment.id}
                          onClick={() => handleVerifyPayment(payment.id, "REJECT")}
                          className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white px-3 py-2 text-xs font-bold disabled:opacity-50"
                        >
                          <XCircle className="w-3.5 h-3.5" />
                          ปฏิเสธสลิป
                        </button>
                      </div>
                    </div>
                  )}
                </div>

                {/* Next Step CTA */}
                <div className="pt-2 flex justify-end">
                  <Link
                    href={
                      contract.status === "DRAFT"
                        ? `/contracts/${contractId}/review`
                        : `/contracts/${contractId}/sign`
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white px-4 py-2.5 text-xs font-bold"
                  >
                    <span>
                      {contract.status === "DRAFT"
                        ? "ไปหน้าตรวจสอบและส่งใบจอง"
                        : "ไปหน้าลงนาม OTP รับรองการจอง"}
                    </span>
                    <ArrowRight className="w-4 h-4" />
                  </Link>
                </div>
              </div>
            </div>
          </section>
        );
      })}
    </div>
  );
}
