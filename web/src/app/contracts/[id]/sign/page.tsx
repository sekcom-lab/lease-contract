"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  KeyRound,
  Loader2,
  Lock,
  Mail,
  PenTool,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import {
  ApiError,
  decodeAuthPrincipal,
  getContract,
  requestSigningOtp,
  signContract,
} from "@/lib/api";
import {
  PARTY_ROLE_LABELS,
  SIGN_STATUS_META,
  formatBaht,
  formatThaiDate,
  formatThaiDateTime,
} from "@/lib/format";
import type { ContractDetailOut, RequestOtpResponse } from "@/lib/types";
import { ContractStepNav } from "@/components/ContractStepNav";
import { SignaturePad } from "@/components/SignaturePad";

const OTP_COOLDOWN_SECONDS = 60;

export default function SignContractPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const contractId = params.id;

  const [contract, setContract] = useState<ContractDetailOut | null>(null);
  const [selectedPartyId, setSelectedPartyId] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // OTP State
  const [requestingOtp, setRequestingOtp] = useState(false);
  const [otpInfo, setOtpInfo] = useState<RequestOtpResponse | null>(null);
  const [cooldown, setCooldown] = useState(0);
  const [otpCode, setOtpCode] = useState("");
  const [otpLocked, setOtpLocked] = useState(false);

  // Signature + Terms
  const [signaturePng, setSignaturePng] = useState<string | null>(null);
  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [verifyPaymentNow, setVerifyPaymentNow] = useState(false);
  const [signing, setSigning] = useState(false);

  const loadContract = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const detail = await getContract(contractId);
      setContract(detail);

      const principal = decodeAuthPrincipal();
      const sorted = [...detail.parties].sort(
        (a, b) => a.signing_order - b.signing_order
      );

      // Pick best default party for this caller
      let matched = sorted.find((p) => {
        if (p.sign_status === "SIGNED") return false;
        if (principal?.tokenType === "guest_signer") {
          return p.id === principal.partyId;
        }
        const matchUser =
          principal?.userId && p.user_id && p.user_id === principal.userId;
        const matchEmail =
          principal?.email &&
          p.signer_email.toLowerCase() === principal.email.toLowerCase();
        return Boolean(matchUser || matchEmail);
      });
      if (!matched) {
        matched = sorted.find((p) => p.sign_status !== "SIGNED") || sorted[0];
      }
      if (matched) {
        setSelectedPartyId(matched.id);
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดข้อมูลสัญญาเพื่อลงนามได้"
      );
    } finally {
      setLoading(false);
    }
  }, [contractId]);

  useEffect(() => {
    loadContract();
  }, [loadContract]);

  // 60-second OTP resend countdown timer
  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = setInterval(() => {
      setCooldown((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => clearInterval(timer);
  }, [cooldown]);

  const sortedParties = useMemo(
    () =>
      [...(contract?.parties || [])].sort(
        (a, b) => a.signing_order - b.signing_order
      ),
    [contract]
  );

  const signedCount = useMemo(
    () => sortedParties.filter((p) => p.sign_status === "SIGNED").length,
    [sortedParties]
  );

  const isFirstSigner = Boolean(
    contract && !contract.is_locked && signedCount === 0
  );

  const allSigned = Boolean(
    sortedParties.length > 0 && signedCount === sortedParties.length
  );

  const activeParty = useMemo(
    () => sortedParties.find((p) => p.id === selectedPartyId) ?? null,
    [sortedParties, selectedPartyId]
  );

  const isOrderBlocked = useMemo(() => {
    if (!activeParty) return false;
    return sortedParties.some(
      (p) =>
        p.signing_order < activeParty.signing_order &&
        p.sign_status !== "SIGNED"
    );
  }, [sortedParties, activeParty]);

  const handleRequestOtp = async () => {
    if (requestingOtp || cooldown > 0 || !contract) return;
    setRequestingOtp(true);
    setError(null);
    setSuccessMsg(null);
    setOtpLocked(false);

    try {
      const res = await requestSigningOtp(
        contractId,
        selectedPartyId || undefined
      );
      setOtpInfo(res);
      setCooldown(OTP_COOLDOWN_SECONDS);
      setOtpCode("");
      setSuccessMsg(
        `ส่งรหัส OTP 6 หลักไปยังอีเมล ${res.masked_email} เรียบร้อยแล้ว (มีอายุ ${Math.ceil(res.expires_in_seconds / 60)} นาที)`
      );
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถส่งรหัส OTP ได้ในขณะนี้"
      );
    } finally {
      setRequestingOtp(false);
    }
  };

  const handleSignSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!contract || signing) return;

    setError(null);
    setSuccessMsg(null);

    if (!/^\d{6}$/.test(otpCode.trim())) {
      setError("กรุณากรอกรหัส OTP ตัวเลข 6 หลักให้ครบถ้วน");
      return;
    }
    if (!signaturePng) {
      setError("กรุณาวาดลายเซ็นในกรอบด้านล่างก่อนยืนยันการลงนาม");
      return;
    }
    if (!acceptedTerms) {
      setError("กรุณาติ๊กยอมรับข้อตกลงและเงื่อนไขแห่งสัญญาก่อนลงนาม");
      return;
    }

    setSigning(true);
    try {
      const res = await signContract(contractId, {
        otp_code: otpCode.trim(),
        signature_png_base64: signaturePng,
        accepted_terms: acceptedTerms,
        party_id: selectedPartyId || undefined,
        ...(verifyPaymentNow &&
        contract.document_type === "BOOKING" &&
        activeParty?.role === "LANDLORD"
          ? { verify_payment_now: true }
          : {}),
      });

      if (res.all_parties_signed) {
        router.push(`/contracts/${contractId}/pdf`);
        return;
      }

      setSuccessMsg(
        `ลงนามเรียบร้อยแล้วในนาม ${res.party.signer_name}! สัญญาถูกล็อกถาวรและกำลังรอคู่สัญญาลำดับถัดไปลงนาม`
      );
      setOtpCode("");
      setSignaturePng(null);
      setAcceptedTerms(false);
      await loadContract();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 429 || err.errorCode === "OTP_LOCKED") {
          setOtpLocked(true);
          setCooldown(0); // Allow requesting a fresh OTP immediately
        }
        setError(err.message);
      } else {
        setError("ไม่สามารถบันทึกการลงนามได้ กรุณาลองใหม่อีกครั้ง");
      }
    } finally {
      setSigning(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
        <p className="text-sm font-medium">กำลังเตรียมหน้าลงนามอิเล็กทรอนิกส์...</p>
      </div>
    );
  }

  if (!contract) {
    return (
      <div className="rounded-2xl bg-rose-50 border border-rose-200 p-5 text-sm text-rose-800">
        {error || "ไม่พบข้อมูลสัญญาเช่า"}
      </div>
    );
  }

  const canSignNow =
    contract.status === "PENDING_SIGNATURE" &&
    Boolean(activeParty) &&
    activeParty?.sign_status !== "SIGNED" &&
    !isOrderBlocked;

  // BOOKING rule: LANDLORD may only sign after payment VERIFIED, or atomically verify an uploaded slip now
  const isBookingDoc = contract.document_type === "BOOKING";
  const hasVerifiedPayment = contract.payments.some(
    (p) => p.payment_status === "VERIFIED"
  );
  const hasUploadedSlip = contract.payments.some(
    (p) => p.payment_status === "SLIP_UPLOADED" || (p.has_slip && p.payment_status !== "REJECTED")
  );
  const isLandlordSigningBooking =
    isBookingDoc && activeParty?.role === "LANDLORD";
  const showVerifyPaymentNow =
    isLandlordSigningBooking && !hasVerifiedPayment && hasUploadedSlip;
  const landlordPaymentBlocked =
    isLandlordSigningBooking && !hasVerifiedPayment && !(hasUploadedSlip && verifyPaymentNow);

  return (
    <div className="space-y-4">
      <ContractStepNav
        contractId={contractId}
        contractNo={contract.contract_code || contract.contract_no}
        status={contract.status}
        documentType={contract.document_type}
        languageMode={contract.language_mode}
        isLocked={contract.is_locked}
        activeStep="sign"
      />

      {/* Booking Payment Status Banner */}
      {contract.document_type === "BOOKING" && (
        <section className="rounded-2xl bg-violet-50 border border-violet-200 p-4 flex flex-wrap items-center justify-between gap-3 text-xs sm:text-sm text-violet-950">
          <div className="space-y-0.5">
            <p className="font-bold">
              สถานะการโอนเงินจอง:{" "}
              {contract.payments.some((p) => p.payment_status === "VERIFIED")
                ? "ตรวจรับสลิปแล้ว (VERIFIED)"
                : contract.payments.some((p) => p.has_slip)
                  ? "แนบสลิปแล้ว (รอเจ้าของตรวจรับ VERIFIED ก่อนเจ้าของเซ็น)"
                  : "รอสแกน PromptPay QR และแนบสลิปโอนเงินจอง"}
            </p>
            <p className="text-xs text-violet-800">
              ยอดเงินจอง {formatBaht(contract.booking_amount)} •
              เจ้าของจะลงนามรับจองได้หลังกดตรวจรับสลิป (VERIFIED) แล้วเท่านั้น
            </p>
          </div>
          <Link
            href={`/contracts/${contractId}/payment`}
            className="inline-flex items-center gap-1.5 rounded-xl bg-violet-700 hover:bg-violet-800 text-white px-3.5 py-2 text-xs font-bold shrink-0"
          >
            ไปหน้า PromptPay QR &amp; ตรวจสลิป →
          </Link>
        </section>
      )}

      {/* Signing Stepper (ordered by signing_order) */}
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 className="text-base sm:text-lg font-bold text-slate-900 flex items-center gap-2">
              <PenTool className="w-5 h-5 text-brand-700" />
              ลำดับการลงนามอิเล็กทรอนิกส์ (Signing Stepper)
            </h1>
            <p className="text-xs text-slate-500 mt-0.5">
              {isBookingDoc ? (
                <>
                  ใบจอง • เงินจอง {formatBaht(contract.booking_amount)} • หมดอายุ{" "}
                  {formatThaiDate(contract.booking_expires_at)}
                </>
              ) : (
                <>
                  ค่าเช่า {formatBaht(contract.monthly_rent)}/เดือน •{" "}
                  {formatThaiDate(contract.start_date)} –{" "}
                  {formatThaiDate(contract.end_date)}
                </>
              )}
            </p>
          </div>
          <span className="rounded-full bg-brand-50 border border-brand-200 px-3 py-1 text-xs font-bold text-brand-800">
            ลงนามแล้ว {signedCount} / {sortedParties.length} ฝ่าย
          </span>
        </div>

        <ol className="space-y-2.5">
          {sortedParties.map((party) => {
            const isSigned = party.sign_status === "SIGNED";
            const isSelected = party.id === selectedPartyId;
            const sm = SIGN_STATUS_META[party.sign_status];
            return (
              <li
                key={party.id}
                onClick={() => setSelectedPartyId(party.id)}
                className={`cursor-pointer rounded-xl border p-3 transition-all flex flex-wrap items-center justify-between gap-2 ${
                  isSigned
                    ? "bg-emerald-50/60 border-emerald-200"
                    : isSelected
                      ? "bg-brand-50/70 border-brand-500 ring-1 ring-brand-500/30"
                      : "bg-slate-50 border-slate-200 hover:bg-slate-100"
                }`}
              >
                <div className="flex items-center gap-3 min-w-0">
                  <div
                    className={`w-8 h-8 rounded-full flex items-center justify-center text-xs font-bold shrink-0 ${
                      isSigned
                        ? "bg-emerald-600 text-white"
                        : isSelected
                          ? "bg-brand-700 text-white"
                          : "bg-slate-300 text-slate-700"
                    }`}
                  >
                    {isSigned ? (
                      <CheckCircle2 className="w-4 h-4" />
                    ) : (
                      party.signing_order
                    )}
                  </div>
                  <div className="min-w-0">
                    <p className="text-xs sm:text-sm font-bold text-slate-900 truncate">
                      ลำดับที่ {party.signing_order}: {party.signer_name}{" "}
                      <span className="font-medium text-slate-500">
                        ({PARTY_ROLE_LABELS[party.role]})
                      </span>
                    </p>
                    <p className="text-[11px] text-slate-500 truncate">
                      {party.signer_email}
                      {isSigned && party.signed_at
                        ? ` • เซ็นเมื่อ ${formatThaiDateTime(party.signed_at)}`
                        : ""}
                    </p>
                  </div>
                </div>
                <span
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold shrink-0 ${sm.badgeClass}`}
                >
                  {sm.label}
                </span>
              </li>
            );
          })}
        </ol>
      </section>

      {/* State Banners */}
      {contract.status === "DRAFT" && (
        <div className="rounded-2xl bg-amber-50 border border-amber-200 p-4 text-xs sm:text-sm text-amber-900 flex flex-wrap items-center justify-between gap-3">
          <span>
            สัญญายังอยู่ในสถานะ <strong>แบบร่าง (DRAFT)</strong>{" "}
            กรุณาตรวจสอบและกดส่งลงนามในหน้า S4 ก่อนเริ่มเซ็น
          </span>
          <Link
            href={`/contracts/${contractId}/review`}
            className="rounded-xl bg-amber-600 text-white px-3.5 py-2 text-xs font-bold hover:bg-amber-700"
          >
            ไปหน้าตรวจสอบ (S4) →
          </Link>
        </div>
      )}

      {allSigned && (
        <div className="rounded-2xl bg-emerald-50 border border-emerald-200 p-4 text-xs sm:text-sm text-emerald-950 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 font-bold">
            <CheckCircle2 className="w-5 h-5 text-emerald-600 shrink-0" />
            <span>
              คู่สัญญาทุกฝ่ายลงนามครบถ้วนแล้ว! ระบบกำลังจัดทำหรือสร้างไฟล์ PDF
              เสร็จสมบูรณ์แล้ว
            </span>
          </div>
          <Link
            href={`/contracts/${contractId}/pdf`}
            className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white px-4 py-2 text-xs font-bold"
          >
            <span>ไปหน้าเอกสาร PDF (S6)</span>
            <ArrowRight className="w-4 h-4" />
          </Link>
        </div>
      )}

      {/* First Signer Immutability Warning Box */}
      {isFirstSigner && contract.status === "PENDING_SIGNATURE" && (
        <div className="rounded-2xl bg-amber-50 border-2 border-amber-300 p-4 flex items-start gap-3 text-amber-950">
          <ShieldAlert className="w-6 h-6 text-amber-600 shrink-0 mt-0.5" />
          <div className="text-xs sm:text-sm space-y-1">
            <p className="font-bold">
              คำเตือนสำคัญสำหรับผู้ลงนามคนแรก (Immutability Lock)
            </p>
            <p className="leading-relaxed">
              ทันทีที่ท่านยืนยันการลงนามเป็นฝ่ายแรก ระบบจะ{" "}
              <strong>ล็อกเนื้อหาสัญญาและรูปภาพแนบท้ายทั้งหมดอย่างถาวร</strong>{" "}
              (ทั้งระดับ API และฐานข้อมูล) เพื่อป้องกันการแก้ไขภายหลัง
              หากต้องการแก้ไขข้อมูลหรือเพิ่มรูปภาพ กรุณาดำเนินการให้เสร็จก่อนลงนาม
            </p>
          </div>
        </div>
      )}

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

      {/* OTP Locked Alert (429 OTP_LOCKED) */}
      {otpLocked && (
        <div className="rounded-2xl bg-rose-50 border-2 border-rose-300 p-4 flex items-start gap-3 text-rose-950">
          <AlertTriangle className="w-5 h-5 text-rose-600 shrink-0 mt-0.5" />
          <div className="text-xs sm:text-sm space-y-1">
            <p className="font-bold">รหัส OTP ถูกล็อกชั่วคราว (429 OTP_LOCKED)</p>
            <p>
              กรอกรหัส OTP ผิดครบ 5 ครั้งแล้ว กรุณากดปุ่ม{" "}
              <strong>“ขอรหัส OTP ใหม่”</strong> ด้านล่างเพื่อรับรหัส 6 หลักชุดใหม่ทางอีเมล
            </p>
          </div>
        </div>
      )}

      {/* Main Signing Form */}
      {contract.status === "PENDING_SIGNATURE" && !allSigned && activeParty && (
        <form onSubmit={handleSignSubmit} className="space-y-4">
          {isOrderBlocked && (
            <div className="rounded-xl bg-slate-100 border border-slate-300 p-3.5 text-xs sm:text-sm text-slate-700 flex items-center gap-2">
              <Clock className="w-4 h-4 text-slate-500 shrink-0" />
              <span>
                ยังไม่ถึงลำดับการลงนามของ <strong>{activeParty.signer_name}</strong>{" "}
                (ลำดับที่ {activeParty.signing_order}) กรุณารอให้ลำดับก่อนหน้าลงนามให้เสร็จสิ้นก่อน
              </span>
            </div>
          )}

          {/* Step 1: OTP Verification Box */}
          <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm sm:text-base font-bold text-slate-900 flex items-center gap-2">
                  <KeyRound className="w-5 h-5 text-brand-700" />
                  ขั้นที่ 1: ยืนยันตัวตนด้วยรหัส OTP 6 หลักทางอีเมล
                </h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  ผู้ลงนาม: <strong>{activeParty.signer_name}</strong> (
                  {activeParty.signer_email})
                </p>
              </div>

              <button
                type="button"
                disabled={!canSignNow || requestingOtp || cooldown > 0}
                onClick={handleRequestOtp}
                className="inline-flex items-center gap-1.5 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-4 py-2.5 text-xs font-bold shadow-sm disabled:opacity-50"
              >
                {requestingOtp ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Mail className="w-4 h-4" />
                )}
                <span>
                  {cooldown > 0
                    ? `ขอรหัสใหม่ได้ใน ${cooldown} วินาที`
                    : otpInfo
                      ? "ขอรหัส OTP ใหม่"
                      : "ส่งรหัส OTP ทางอีเมล"}
                </span>
              </button>
            </div>

            {otpInfo && (
              <div className="rounded-xl bg-blue-50 border border-blue-200 p-3 text-xs text-brand-900 space-y-1">
                <p>
                  ส่งรหัสไปที่อีเมล <strong>{otpInfo.masked_email}</strong> แล้ว
                  (รหัสมีอายุ {Math.ceil(otpInfo.expires_in_seconds / 60)} นาที)
                </p>
                {otpInfo.debug_otp && (
                  <p className="font-mono text-emerald-800 bg-emerald-100 rounded-lg px-2 py-1 inline-block">
                    [DEV MODE OTP]: <strong>{otpInfo.debug_otp}</strong>
                  </p>
                )}
              </div>
            )}

            <div>
              <label
                htmlFor="otp-code-input"
                className="block text-xs font-bold text-slate-700 mb-1.5"
              >
                กรอกรหัส OTP 6 หลักที่ได้รับทางอีเมล
              </label>
              <input
                id="otp-code-input"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                disabled={!canSignNow}
                value={otpCode}
                onChange={(e) =>
                  setOtpCode(e.target.value.replace(/\D/g, "").slice(0, 6))
                }
                placeholder="● ● ● ● ● ●"
                className="w-full sm:w-64 rounded-xl border border-slate-300 bg-white px-4 py-3 text-center text-xl font-mono font-bold tracking-[0.45em] focus:border-brand-600 focus:outline-none focus:ring-2 focus:ring-brand-500/20 disabled:bg-slate-100"
              />
            </div>
          </section>

          {/* Step 2: HTML5 Canvas Signature Pad */}
          <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
            <h2 className="text-sm sm:text-base font-bold text-slate-900">
              ขั้นที่ 2: วาดลายมือชื่ออิเล็กทรอนิกส์
            </h2>
            <SignaturePad
              value={signaturePng}
              onChange={setSignaturePng}
              disabled={!canSignNow}
            />
          </section>

          {/* Step 3: Accept Terms & Confirm Sign */}
          <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
            <label className="flex items-start gap-3 cursor-pointer">
              <input
                type="checkbox"
                disabled={!canSignNow}
                checked={acceptedTerms}
                onChange={(e) => setAcceptedTerms(e.target.checked)}
                className="mt-1 h-4 w-4 rounded border-slate-300 text-brand-700 focus:ring-brand-600"
              />
              <span className="text-xs sm:text-sm text-slate-800 leading-relaxed">
                <strong>ข้าพเจ้ายอมรับข้อตกลงและเงื่อนไขแห่งสัญญาเช่าฉบับนี้</strong>{" "}
                รวมถึงภาคผนวก ก และภาคผนวก ข ทั้งหมด และตกลงให้การยืนยันด้วยรหัส OTP
                พร้อมลายมือชื่ออิเล็กทรอนิกส์นี้มีผลผูกพันตามกฎหมาย
              </span>
            </label>

            {showVerifyPaymentNow && (
              <label className="flex items-start gap-3 cursor-pointer rounded-xl bg-emerald-50 border border-emerald-200 p-3">
                <input
                  type="checkbox"
                  disabled={!canSignNow}
                  checked={verifyPaymentNow}
                  onChange={(e) => setVerifyPaymentNow(e.target.checked)}
                  className="mt-1 h-4 w-4 rounded border-slate-300 text-emerald-700"
                />
                <span className="text-xs sm:text-sm text-emerald-950 leading-relaxed">
                  <strong>ยืนยันรับเงินจอง (VERIFIED) พร้อมลงนามรับจองในขั้นตอนเดียว</strong>{" "}
                  — ข้าพเจ้าตรวจสอบแล้วว่ายอด {formatBaht(contract.booking_amount)} เข้าบัญชีถูกต้องตามสลิปที่แนบ
                  (verify_payment_now)
                </span>
              </label>
            )}

            {landlordPaymentBlocked && (
              <div className="rounded-xl bg-amber-50 border border-amber-200 p-3 text-xs sm:text-sm text-amber-900 flex flex-wrap items-center justify-between gap-2">
                <span>
                  ผู้ให้เช่าต้องยืนยันรับเงินจอง (VERIFIED) ก่อนลงนามรับจอง /
                  Landlord must verify the booking payment before signing.
                </span>
                <Link
                  href={`/contracts/${contractId}/payment`}
                  className="rounded-lg bg-amber-600 hover:bg-amber-700 text-white px-3 py-1.5 text-xs font-bold"
                >
                  ไปตรวจสลิป →
                </Link>
              </div>
            )}

            <button
              type="submit"
              disabled={
                !canSignNow ||
                signing ||
                landlordPaymentBlocked ||
                otpCode.length !== 6 ||
                !signaturePng ||
                !acceptedTerms
              }
              className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white px-5 py-3.5 text-sm font-bold shadow-sm disabled:opacity-50 transition-colors"
            >
              {signing ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : isFirstSigner ? (
                <Lock className="w-4 h-4" />
              ) : (
                <ShieldCheck className="w-4 h-4" />
              )}
              <span>
                {signing
                  ? "กำลังยืนยัน OTP และบันทึกลายเซ็น..."
                  : isFirstSigner
                    ? "ยืนยันการลงนามและล็อกสัญญาถาวร"
                    : "ยืนยันการลงนามอิเล็กทรอนิกส์"}
              </span>
            </button>
          </section>
        </form>
      )}
    </div>
  );
}
