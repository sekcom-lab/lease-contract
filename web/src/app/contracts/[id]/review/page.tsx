"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Ban,
  CheckCircle2,
  FileCheck2,
  Loader2,
  Send,
  ShieldCheck,
  Users,
} from "lucide-react";
import {
  ApiError,
  fetchAttachmentSignedUrls,
  getContract,
  submitContract,
  voidContract,
} from "@/lib/api";
import {
  PARTY_ROLE_LABELS,
  PROPERTY_TYPE_LABELS,
  SIGN_STATUS_META,
  formatBaht,
  formatThaiDate,
} from "@/lib/format";
import type { ContractDetailOut } from "@/lib/types";
import { ContractStepNav } from "@/components/ContractStepNav";
import { SignedAttachmentImage } from "@/components/SignedAttachmentImage";

export default function ContractReviewPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const contractId = params.id;

  const [contract, setContract] = useState<ContractDetailOut | null>(null);
  const [signedUrlMap, setSignedUrlMap] = useState<
    Record<string, string | null>
  >({});
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [voiding, setVoiding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const detail = await getContract(contractId);
      setContract(detail);
      if (detail.attachments.length > 0) {
        try {
          const urls = await fetchAttachmentSignedUrls(
            contractId,
            detail.attachments.map((a) => a.id)
          );
          const map: Record<string, string | null> = {};
          for (const item of urls.items) {
            map[item.attachment_id] = item.is_purged ? null : item.url;
          }
          setSignedUrlMap(map);
        } catch {
          // Ignore thumbnail error
        }
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดข้อมูลสัญญาเพื่อตรวจสอบได้"
      );
    } finally {
      setLoading(false);
    }
  }, [contractId]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const annexA = useMemo(
    () =>
      (contract?.attachments || []).filter(
        (a) => a.category === "IDENTITY_OWNERSHIP"
      ),
    [contract]
  );

  const annexBCheckin = useMemo(
    () =>
      (contract?.attachments || []).filter(
        (a) => a.category === "CHECKIN_CONDITION"
      ),
    [contract]
  );

  const annexBInventory = useMemo(
    () =>
      (contract?.attachments || []).filter((a) => a.category === "INVENTORY"),
    [contract]
  );

  const isBooking = contract?.document_type === "BOOKING";

  const checklist = useMemo(() => {
    if (!contract) return [];
    const roles = new Set(contract.parties.map((p) => p.role));
    const hasRequiredParties =
      roles.has("TENANT") && (roles.has("LANDLORD") || roles.has("AGENT"));

    if (contract.document_type === "BOOKING") {
      const bookingAmount = Number(contract.booking_amount) || 0;
      const payments = contract.payments || [];
      const bookingPayment =
        payments.find((p) => p.purpose === "BOOKING_FEE") || payments[0];
      const slipUploaded = payments.some(
        (p) => p.has_slip || p.payment_status === "SLIP_UPLOADED" || p.payment_status === "VERIFIED"
      );
      const verified = payments.some((p) => p.payment_status === "VERIFIED");
      return [
        {
          label: "ข้อมูลทรัพย์สินและยอดเงินจองครบถ้วน / Property & booking amount",
          passed: Boolean(contract.property && bookingAmount > 0),
          required: true,
          hint: contract.property
            ? `${PROPERTY_TYPE_LABELS[contract.property.property_type]} — ${contract.property.address_line} • เงินจอง ${formatBaht(bookingAmount)}`
            : "ไม่พบข้อมูลทรัพย์สิน",
          href: undefined as string | undefined,
        },
        {
          label: "มีรายชื่อผู้จอง (TENANT) และผู้ให้เช่า/ตัวแทน (LANDLORD/AGENT)",
          passed: hasRequiredParties,
          required: true,
          hint: hasRequiredParties
            ? `คู่สัญญาทั้งหมด ${contract.parties.length} ราย`
            : "กรุณากลับไปหน้า S2 เพื่อเพิ่มผู้จองและผู้ให้เช่าก่อนส่งลงนาม",
          href: hasRequiredParties ? undefined : `/contracts/${contractId}/edit`,
        },
        {
          label: "ตั้งค่ารายการเงินจองพร้อม PromptPay QR ล็อกยอด",
          passed: Boolean(bookingPayment),
          required: true,
          hint: bookingPayment
            ? `ยอด ${formatBaht(bookingPayment.amount)} • สถานะ ${bookingPayment.payment_status}`
            : "ยังไม่ได้สร้างรายการเงินจอง (BOOKING_PAYMENT_REQUIRED)",
          href: `/contracts/${contractId}/payment`,
        },
        {
          label: "สลิปโอนเงินจองและการยืนยันรับเงิน (VERIFIED)",
          passed: verified,
          required: false,
          hint: verified
            ? "ยืนยันรับเงินแล้ว — ผู้ให้เช่าลงนามรับจองได้ทันที"
            : slipUploaded
              ? "แนบสลิปแล้ว รอผู้ให้เช่ายืนยันรับเงิน (หรือติ๊กยืนยันพร้อมลงนามในหน้า S5)"
              : "ยังไม่แนบสลิป — ผู้ให้เช่าจะลงนามรับจองได้หลังรับเงินแล้วเท่านั้น",
          href: `/contracts/${contractId}/payment`,
        },
      ];
    }

    const rent = Number(contract.monthly_rent) || 0;
    const upfront =
      (Number(contract.security_deposit) || 0) +
      (Number(contract.advance_rent) || 0);
    const ocpbOk = !contract.is_business_operator || upfront <= rent * 3;
    const hasWaterMeter = contract.attachments.some(
      (a) => (a.room_tag || "").toUpperCase() === "METER_WATER"
    );
    const hasElectricMeter = contract.attachments.some(
      (a) => (a.room_tag || "").toUpperCase() === "METER_ELECTRIC"
    );

    return [
      {
        label: "ข้อมูลทรัพย์สิน ระยะเวลาเช่า และอัตราค่าเช่าครบถ้วน",
        passed: Boolean(contract.property && rent > 0),
        required: true,
        hint: contract.property
          ? `${PROPERTY_TYPE_LABELS[contract.property.property_type]} — ${contract.property.address_line}`
          : "ไม่พบข้อมูลทรัพย์สิน",
        href: undefined as string | undefined,
      },
      {
        label: "ผ่านเกณฑ์เพดานเงินประกันตามประกาศ สคบ.",
        passed: ocpbOk,
        required: true,
        hint: contract.is_business_operator
          ? `ยอดรวม ${formatBaht(upfront)} / เพดาน 3 เดือน ${formatBaht(rent * 3)}`
          : "โหมดผู้ให้เช่าบุคคลธรรมดา",
        href: undefined,
      },
      {
        label: "มีรายชื่อคู่สัญญาอย่างน้อย ผู้ให้เช่า (LANDLORD) และ ผู้เช่า (TENANT)",
        passed: hasRequiredParties,
        required: true,
        hint: hasRequiredParties
          ? `คู่สัญญาทั้งหมด ${contract.parties.length} ราย`
          : "กรุณากลับไปหน้า S2 เพื่อเพิ่มผู้ให้เช่าและผู้เช่าก่อนส่งลงนาม",
        href: hasRequiredParties ? undefined : `/contracts/${contractId}/edit`,
      },
      {
        label: "ภาคผนวก ก: เอกสารแสดงตัวตน / กรรมสิทธิ์",
        passed: annexA.length > 0,
        required: false,
        hint:
          annexA.length > 0
            ? `แนบแล้ว ${annexA.length} รูป (2 รูป/หน้า, ลายน้ำเอียง 35°)`
            : "ยังไม่ได้แนบ (แนะนำให้แนบสำเนาบัตรหรือโฉนด)",
        href: `/contracts/${contractId}/attachments`,
      },
      {
        label: "ภาคผนวก ข: ภาพถ่ายมิเตอร์น้ำประปาและมิเตอร์ไฟฟ้า",
        passed: hasWaterMeter && hasElectricMeter,
        required: false,
        hint: `มิเตอร์น้ำ: ${hasWaterMeter ? "แนบแล้ว" : "ยังไม่แนบ"} • มิเตอร์ไฟ: ${hasElectricMeter ? "แนบแล้ว" : "ยังไม่แนบ"}`,
        href: `/contracts/${contractId}/attachments`,
      },
    ];
  }, [contract, contractId, annexA.length]);

  const canSubmit = useMemo(() => {
    if (!contract) return false;
    if (contract.is_locked) return false;
    if (contract.status !== "DRAFT" && contract.status !== "PENDING_REVIEW") {
      return false;
    }
    return checklist.filter((c) => c.required).every((c) => c.passed);
  }, [contract, checklist]);

  const handleSubmitForSignature = async () => {
    if (!contract || !canSubmit || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await submitContract(contractId);
      router.push(`/contracts/${contractId}/sign`);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถส่งสัญญาเข้าสู่ขั้นตอนลงนามได้"
      );
      setSubmitting(false);
    }
  };

  const handleVoid = async () => {
    if (!contract || voiding) return;
    const reason = window.prompt(
      "ระบุเหตุผลในการยกเลิกสัญญา (หากยกเลิก เอกสารตัวตนจะถูกตั้งเวลาลบใน 7 วัน):",
      "ยกเลิกการทำสัญญาโดยผู้ให้เช่า"
    );
    if (reason === null) return;

    setVoiding(true);
    setError(null);
    try {
      const updated = await voidContract(contractId, reason.trim() || undefined);
      setContract((prev) => (prev ? { ...prev, ...updated } : prev));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "ไม่สามารถยกเลิกสัญญาได้"
      );
    } finally {
      setVoiding(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
        <p className="text-sm font-medium">กำลังเตรียมสรุปสัญญาเพื่อตรวจสอบ...</p>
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

  return (
    <div className="space-y-4">
      <ContractStepNav
        contractId={contractId}
        contractNo={contract.contract_code || contract.contract_no}
        status={contract.status}
        documentType={contract.document_type}
        languageMode={contract.language_mode}
        isLocked={contract.is_locked}
        activeStep="review"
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

      {/* Checklist Card */}
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-3">
        <h1 className="text-base sm:text-lg font-bold text-slate-900 flex items-center gap-2">
          <FileCheck2 className="w-5 h-5 text-brand-700" />
          Checklist ความครบถ้วนก่อนส่งลงนาม
        </h1>

        <div className="space-y-2">
          {checklist.map((item) => (
            <div
              key={item.label}
              className={`rounded-xl border p-3 flex items-start gap-2.5 text-xs sm:text-sm ${
                item.passed
                  ? "bg-emerald-50/60 border-emerald-200 text-emerald-950"
                  : item.required
                    ? "bg-rose-50/70 border-rose-200 text-rose-950"
                    : "bg-amber-50/60 border-amber-200 text-amber-950"
              }`}
            >
              {item.passed ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
              ) : (
                <AlertTriangle
                  className={`w-4 h-4 shrink-0 mt-0.5 ${
                    item.required ? "text-rose-600" : "text-amber-600"
                  }`}
                />
              )}
              <div className="space-y-0.5">
                <p className="font-bold">
                  {item.label}{" "}
                  {item.required && !item.passed && (
                    <span className="text-rose-600">(จำเป็น)</span>
                  )}
                </p>
                <p className="text-xs opacity-85">{item.hint}</p>
                {item.href && !item.passed && (
                  <Link
                    href={item.href}
                    className="inline-flex items-center gap-1 text-xs font-bold text-brand-700 hover:underline"
                  >
                    ไปแก้ไข / Go to step
                    <ArrowRight className="w-3 h-3" />
                  </Link>
                )}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Contract Financial & Property Summary */}
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-3">
        <h2 className="text-sm sm:text-base font-bold text-slate-900 flex items-center gap-2">
          <ShieldCheck className="w-5 h-5 text-brand-700" />
          สรุปสาระสำคัญของ{isBooking ? "ใบจอง (Booking)" : "สัญญาเช่า (Lease)"}
        </h2>

        {isBooking ? (
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs sm:text-sm">
            <div className="rounded-xl bg-slate-50 p-3">
              <dt className="text-slate-500 text-xs">เลขที่ใบจอง / Booking No.</dt>
              <dd className="font-bold text-slate-900 mt-0.5">
                {contract.contract_code || contract.contract_no || contract.id}
              </dd>
            </div>
            <div className="rounded-xl bg-slate-50 p-3">
              <dt className="text-slate-500 text-xs">ยอดเงินจอง / Booking Amount</dt>
              <dd className="font-bold text-slate-900 mt-0.5">
                {formatBaht(contract.booking_amount)}
              </dd>
            </div>
            <div className="rounded-xl bg-slate-50 p-3">
              <dt className="text-slate-500 text-xs">วันกำหนดทำสัญญา / เข้าอยู่</dt>
              <dd className="font-bold text-slate-900 mt-0.5">
                {formatThaiDate(contract.booking_terms?.expected_lease_sign_date || contract.start_date)}
              </dd>
            </div>
            <div className="rounded-xl bg-slate-50 p-3">
              <dt className="text-slate-500 text-xs">ใบจองหมดอายุ / Expires</dt>
              <dd className="font-bold text-slate-900 mt-0.5">
                {formatThaiDate(contract.booking_expires_at)}
              </dd>
            </div>
            <div className="rounded-xl bg-slate-50 p-3 sm:col-span-2">
              <dt className="text-slate-500 text-xs">สถานะการชำระเงินจอง</dt>
              <dd className="font-bold text-slate-900 mt-0.5">
                {(contract.payments || []).length === 0
                  ? "ยังไม่ได้สร้างรายการเงินจอง"
                  : (contract.payments || [])
                      .map(
                        (p) =>
                          `${formatBaht(p.amount)} — ${p.payment_status}${p.transfer_ref_no ? ` (Ref ${p.transfer_ref_no})` : ""}`
                      )
                      .join(" • ")}
              </dd>
            </div>
          </dl>
        ) : (
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs sm:text-sm">
          <div className="rounded-xl bg-slate-50 p-3">
            <dt className="text-slate-500 text-xs">เลขที่สัญญา</dt>
            <dd className="font-bold text-slate-900 mt-0.5">
              {contract.contract_no || contract.id}
            </dd>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <dt className="text-slate-500 text-xs">ระยะเวลาการเช่า</dt>
            <dd className="font-bold text-slate-900 mt-0.5">
              {formatThaiDate(contract.start_date)} –{" "}
              {formatThaiDate(contract.end_date)}
            </dd>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <dt className="text-slate-500 text-xs">ค่าเช่ารายเดือน</dt>
            <dd className="font-bold text-slate-900 mt-0.5">
              {formatBaht(contract.monthly_rent)} (ชำระภายในวันที่{" "}
              {contract.payment_due_day})
            </dd>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <dt className="text-slate-500 text-xs">
              เงินประกัน + ค่าเช่าล่วงหน้า
            </dt>
            <dd className="font-bold text-slate-900 mt-0.5">
              {formatBaht(contract.security_deposit)} +{" "}
              {formatBaht(contract.advance_rent)} ={" "}
              {formatBaht(
                Number(contract.security_deposit) +
                  Number(contract.advance_rent)
              )}
            </dd>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <dt className="text-slate-500 text-xs">เลขมิเตอร์น้ำประปาตั้งต้น</dt>
            <dd className="font-bold text-slate-900 mt-0.5">
              {String(
                contract.utility_rates?.initial_water_meter ||
                  "ตามภาพถ่ายภาคผนวก ข"
              )}
            </dd>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <dt className="text-slate-500 text-xs">เลขมิเตอร์ไฟฟ้าตั้งต้น</dt>
            <dd className="font-bold text-slate-900 mt-0.5">
              {String(
                contract.utility_rates?.initial_electric_meter ||
                  "ตามภาพถ่ายภาคผนวก ข"
              )}
            </dd>
          </div>
        </dl>
        )}
      </section>

      {/* Parties List */}
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm sm:text-base font-bold text-slate-900 flex items-center gap-2">
            <Users className="w-5 h-5 text-brand-700" />
            ลำดับคู่สัญญาผู้ลงนาม ({contract.parties.length} ราย)
          </h2>
          {!contract.is_locked && (
            <Link
              href={`/contracts/${contractId}/edit`}
              className="text-xs font-bold text-brand-700 hover:underline"
            >
              แก้ไข / เพิ่มคู่สัญญา
            </Link>
          )}
        </div>
        <div className="space-y-2">
          {contract.parties.map((p) => {
            const sm = SIGN_STATUS_META[p.sign_status];
            return (
              <div
                key={p.id}
                className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs sm:text-sm"
              >
                <div className="flex items-center gap-2.5 min-w-0">
                  <span className="w-6 h-6 rounded-full bg-brand-700 text-white text-xs font-bold flex items-center justify-center shrink-0">
                    {p.signing_order}
                  </span>
                  <div className="min-w-0">
                    <p className="font-bold text-slate-900 truncate">
                      {p.signer_name} ({PARTY_ROLE_LABELS[p.role]})
                    </p>
                    <p className="text-[11px] text-slate-500 truncate">
                      {p.signer_email}
                    </p>
                  </div>
                </div>
                <span
                  className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold shrink-0 ${sm.badgeClass}`}
                >
                  {sm.label}
                </span>
              </div>
            );
          })}
        </div>
      </section>

      {/* Annex A & Annex B Summary (LEASE only) */}
      {!isBooking && (
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm sm:text-base font-bold text-slate-900">
            สรุปภาคผนวก ก และ ภาคผนวก ข ({contract.attachments.length} / 50 รูป)
          </h2>
          {!contract.is_locked && (
            <Link
              href={`/contracts/${contractId}/attachments`}
              className="text-xs font-bold text-brand-700 hover:underline"
            >
              จัดการรูปภาพ
            </Link>
          )}
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
          <div className="rounded-xl border border-slate-200 p-3.5 space-y-2">
            <div className="flex items-center justify-between font-bold text-slate-900">
              <span>ภาคผนวก ก: เอกสารแสดงตัวตน/กรรมสิทธิ์</span>
              <span className="rounded-full bg-slate-100 px-2 py-0.5">
                {annexA.length} รูป
              </span>
            </div>
            <p className="text-slate-500">
              จัดวาง 2 รูปต่อหน้า (1×2) • ประทับลายน้ำเอียง 35° • ลบอัตโนมัติใน 90
              วันหลังจบสัญญา
            </p>
            {annexA.length > 0 && (
              <div className="grid grid-cols-3 gap-1.5 pt-1">
                {annexA.slice(0, 3).map((att) => (
                  <div
                    key={att.id}
                    className="rounded-lg overflow-hidden border border-slate-200"
                  >
                    <SignedAttachmentImage
                      contractId={contractId}
                      attachmentId={att.id}
                      isPurged={att.is_purged}
                      purgedAt={att.purged_at}
                      initialUrl={signedUrlMap[att.id]}
                      alt={att.caption || "ภาคผนวก ก"}
                      className="w-full h-16 object-cover bg-slate-100"
                    />
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="rounded-xl border border-slate-200 p-3.5 space-y-2">
            <div className="flex items-center justify-between font-bold text-slate-900">
              <span>ภาคผนวก ข: สภาพห้อง มิเตอร์ &amp; อุปกรณ์</span>
              <span className="rounded-full bg-slate-100 px-2 py-0.5">
                {annexBCheckin.length + annexBInventory.length} รูป
              </span>
            </div>
            <p className="text-slate-500">
              จัดวาง 4 รูปต่อหน้า (2×2) • สภาพห้อง/มิเตอร์ {annexBCheckin.length}{" "}
              รูป + รายการทรัพย์สิน {annexBInventory.length} รูป
            </p>
            {annexBCheckin.length + annexBInventory.length > 0 && (
              <div className="grid grid-cols-3 gap-1.5 pt-1">
                {[...annexBCheckin, ...annexBInventory].slice(0, 3).map((att) => (
                  <div
                    key={att.id}
                    className="rounded-lg overflow-hidden border border-slate-200"
                  >
                    <SignedAttachmentImage
                      contractId={contractId}
                      attachmentId={att.id}
                      isPurged={att.is_purged}
                      purgedAt={att.purged_at}
                      initialUrl={signedUrlMap[att.id]}
                      alt={att.caption || "ภาคผนวก ข"}
                      className="w-full h-16 object-cover bg-slate-100"
                    />
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </section>
      )}

      {/* Action Footer */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-2.5 pt-1">
        {contract.status !== "VOID" && contract.status !== "ENDED" ? (
          <button
            type="button"
            disabled={voiding}
            onClick={handleVoid}
            className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 hover:bg-rose-100 px-4 py-2.5 text-xs font-bold text-rose-700 disabled:opacity-50"
          >
            {voiding ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Ban className="w-4 h-4" />
            )}
            ยกเลิกสัญญา (Void)
          </button>
        ) : (
          <span />
        )}

        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
          {contract.status === "DRAFT" ||
          contract.status === "PENDING_REVIEW" ? (
            <button
              type="button"
              disabled={!canSubmit || submitting}
              onClick={handleSubmitForSignature}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-5 py-3 text-sm font-bold shadow-sm disabled:opacity-50"
            >
              {submitting ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Send className="w-4 h-4" />
              )}
              ส่งสัญญาเข้าสู่ขั้นตอนลงนาม (Submit)
            </button>
          ) : contract.status === "PENDING_SIGNATURE" ? (
            <Link
              href={`/contracts/${contractId}/sign`}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-amber-600 hover:bg-amber-700 text-white px-5 py-3 text-sm font-bold shadow-sm"
            >
              <span>ไปหน้าลงนาม OTP (S5)</span>
              <ArrowRight className="w-4 h-4" />
            </Link>
          ) : (
            <Link
              href={`/contracts/${contractId}/pdf`}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white px-5 py-3 text-sm font-bold shadow-sm"
            >
              <span>ไปหน้าเอกสาร PDF (S6)</span>
              <ArrowRight className="w-4 h-4" />
            </Link>
          )}
        </div>
      </div>
    </div>
  );
}
