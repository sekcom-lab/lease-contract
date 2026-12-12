"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowRight,
  Calendar,
  Camera,
  CheckCircle2,
  FileDown,
  FileEdit,
  FilePlus2,
  FileText,
  Globe2,
  KeyRound,
  Loader2,
  Lock,
  PenTool,
  QrCode,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import {
  ApiError,
  decodeAuthPrincipal,
  getAuthToken,
  getContract,
  listContracts,
  subscribeAuthChange,
} from "@/lib/api";
import {
  CONTRACT_STATUS_META,
  DOCUMENT_TYPE_META,
  LANGUAGE_MODE_META,
  PDF_STATUS_META,
  formatBaht,
  formatThaiDate,
} from "@/lib/format";
import type {
  ContractDetailOut,
  ContractOut,
  ContractStatus,
  DocumentType,
} from "@/lib/types";

type TabFilter = "ALL" | "DRAFT" | "PENDING_SIGNATURE" | "ACTIVE" | "ENDED";
type DocTypeFilter = "ALL" | DocumentType;

const STATUS_TABS: Array<{ key: TabFilter; label: string }> = [
  { key: "ALL", label: "ทั้งหมด" },
  { key: "DRAFT", label: "แบบร่าง" },
  { key: "PENDING_SIGNATURE", label: "รอลงนาม" },
  { key: "ACTIVE", label: "มีผลบังคับ" },
  { key: "ENDED", label: "สิ้นสุดแล้ว" },
];

export default function DashboardPage() {
  const [activeTab, setActiveTab] = useState<TabFilter>("ALL");
  const [docTypeFilter, setDocTypeFilter] = useState<DocTypeFilter>("ALL");
  const [contracts, setContracts] = useState<ContractOut[]>([]);
  const [pendingDetails, setPendingDetails] = useState<
    Record<string, ContractDetailOut>
  >({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [hasToken, setHasToken] = useState(false);

  const loadContracts = useCallback(async () => {
    const token = getAuthToken();
    setHasToken(Boolean(token));
    if (!token) {
      setContracts([]);
      setPendingDetails({});
      setLoading(false);
      setError(null);
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const res = await listContracts();
      setContracts(res.items);

      // Hydrate up to 8 active/pending contracts to identify "รอฉันเซ็น / รอตรวจสลิป" accurately
      const actionCandidates = res.items
        .filter(
          (c) =>
            c.status === "PENDING_SIGNATURE" ||
            (c.document_type === "BOOKING" && c.status === "DRAFT")
        )
        .slice(0, 8);
      if (actionCandidates.length > 0) {
        const settled = await Promise.allSettled(
          actionCandidates.map((c) => getContract(c.id))
        );
        const map: Record<string, ContractDetailOut> = {};
        for (const item of settled) {
          if (item.status === "fulfilled") {
            map[item.value.id] = item.value;
          }
        }
        setPendingDetails(map);
      } else {
        setPendingDetails({});
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดรายการสัญญาได้ในขณะนี้"
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadContracts();
    const unsub = subscribeAuthChange(() => {
      loadContracts();
    });
    return unsub;
  }, [loadContracts]);

  const principal = useMemo(() => {
    if (!hasToken) return null;
    return decodeAuthPrincipal();
  }, [hasToken]);

  const pendingMySignature = useMemo(() => {
    return contracts.filter((c) => {
      if (c.status !== "PENDING_SIGNATURE") return false;
      const detail = pendingDetails[c.id];
      if (!detail || !principal) return true;

      const myPendingParty = detail.parties.find((p) => {
        if (p.sign_status === "SIGNED") return false;
        if (principal.tokenType === "guest_signer") {
          return p.id === principal.partyId;
        }
        const matchUser =
          principal.userId && p.user_id && p.user_id === principal.userId;
        const matchEmail =
          principal.email &&
          p.signer_email.toLowerCase() === principal.email.toLowerCase();
        return Boolean(matchUser || matchEmail);
      });
      return Boolean(myPendingParty);
    });
  }, [contracts, pendingDetails, principal]);

  const pendingSlipReview = useMemo(() => {
    return contracts.filter((c) => {
      if ((c.document_type || "LEASE") !== "BOOKING") return false;
      const detail = pendingDetails[c.id];
      if (!detail) return false;
      return detail.payments.some((p) => p.payment_status === "SLIP_UPLOADED");
    });
  }, [contracts, pendingDetails]);

  const docTypeCounts = useMemo(() => {
    let bookings = 0;
    let leases = 0;
    for (const c of contracts) {
      if ((c.document_type || "LEASE") === "BOOKING") bookings += 1;
      else leases += 1;
    }
    return { ALL: contracts.length, BOOKING: bookings, LEASE: leases };
  }, [contracts]);

  const filteredContracts = useMemo(() => {
    return contracts.filter((c) => {
      if (docTypeFilter !== "ALL" && (c.document_type || "LEASE") !== docTypeFilter) {
        return false;
      }
      if (activeTab !== "ALL" && c.status !== activeTab) {
        return false;
      }
      return true;
    });
  }, [contracts, activeTab, docTypeFilter]);

  const countsByStatus = useMemo(() => {
    const counts: Record<string, number> = {
      ALL: 0,
      DRAFT: 0,
      PENDING_SIGNATURE: 0,
      ACTIVE: 0,
      ENDED: 0,
    };
    for (const c of contracts) {
      if (docTypeFilter !== "ALL" && (c.document_type || "LEASE") !== docTypeFilter) {
        continue;
      }
      counts.ALL += 1;
      if (counts[c.status] !== undefined) {
        counts[c.status] += 1;
      }
    }
    return counts;
  }, [contracts, docTypeFilter]);

  function getPrimaryAction(contract: ContractOut): {
    href: string;
    label: string;
  } {
    const isBooking = contract.document_type === "BOOKING";
    if (contract.status === "DRAFT" || contract.status === "PENDING_REVIEW") {
      return isBooking
        ? {
            href: `/contracts/${contract.id}/payment`,
            label: "PromptPay QR / ดำเนินการต่อ",
          }
        : {
            href: `/contracts/${contract.id}/attachments`,
            label: "แนบรูป / ดำเนินการต่อ",
          };
    }
    if (contract.status === "PENDING_SIGNATURE") {
      return {
        href: `/contracts/${contract.id}/sign`,
        label: isBooking ? "ลงนามรับรองใบจอง" : "ไปหน้าลงนาม OTP",
      };
    }
    return {
      href: `/contracts/${contract.id}/pdf`,
      label: isBooking ? "PDF & แปลงเป็นสัญญาเช่า" : "ดูไฟล์ PDF & บันทึก",
    };
  }

  return (
    <div className="space-y-5">
      {/* Hero Header & Create CTA */}
      <section className="rounded-2xl bg-gradient-to-br from-[#1e3a5f] to-brand-700 text-white p-5 shadow-sm">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="space-y-1">
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight">
              จัดการสัญญาเช่าอสังหาริมทรัพย์
            </h1>
            <p className="text-xs sm:text-sm text-blue-100 leading-relaxed">
              สัญญาเช่า 2 ภาษา (TH / EN / TH-EN) • ใบจองพร้อม PromptPay QR ล็อกยอด •
              ตรวจเพดาน สคบ. • ลงนาม OTP &amp; PDF
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <Link
              href="/contracts/new?type=BOOKING"
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-violet-500 hover:bg-violet-400 text-white px-4 py-3 text-sm font-bold shadow-sm transition-colors"
            >
              <QrCode className="w-4 h-4" />
              สร้างใบจองห้อง
            </Link>
            <Link
              href="/contracts/new"
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-white text-brand-900 hover:bg-blue-50 px-4 py-3 text-sm font-bold shadow-sm transition-colors"
            >
              <FilePlus2 className="w-4 h-4" />
              สร้างสัญญาเช่าใหม่
            </Link>
          </div>
        </div>
      </section>

      {/* No Token Setup Guidance */}
      {!hasToken && !loading && (
        <section className="rounded-2xl bg-white border border-amber-200 p-5 shadow-sm space-y-3">
          <div className="flex items-start gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-100 text-amber-700 flex items-center justify-center shrink-0">
              <KeyRound className="w-5 h-5" />
            </div>
            <div className="space-y-1">
              <h2 className="text-sm sm:text-base font-bold text-slate-900">
                เริ่มต้นใช้งานด้วยการตั้งค่าโทเค็นยืนยันตัวตน
              </h2>
              <p className="text-xs sm:text-sm text-slate-600 leading-relaxed">
                กดปุ่ม <strong>“ใส่โทเค็นเข้าใช้งาน”</strong> ที่มุมขวาบน เพื่อวาง User
                JWT หรือเปิดลิงก์ที่มี <code>?signer_token=...</code> สำหรับผู้ลงนาม
                (สามารถติดตั้งเว็บนี้ลงหน้าจอมือถือผ่านเมนู Add to Home Screen ได้ทันที)
              </p>
            </div>
          </div>
        </section>
      )}

      {/* Shortcut Card: "รอฉันเซ็น / รอตรวจสลิป" */}
      {hasToken &&
        (pendingMySignature.length > 0 || pendingSlipReview.length > 0) && (
          <section className="rounded-2xl bg-amber-50 border border-amber-200 p-4 shadow-sm space-y-3">
            <div className="flex items-center gap-2">
              <span className="w-8 h-8 rounded-xl bg-amber-500 text-white flex items-center justify-center">
                <PenTool className="w-4 h-4" />
              </span>
              <div>
                <h2 className="text-sm font-bold text-amber-950">
                  รอฉันเซ็น / รอตรวจสลิป (
                  {pendingMySignature.length + pendingSlipReview.length} รายการ)
                </h2>
                <p className="text-xs text-amber-800">
                  เอกสารที่รอการตรวจรับสลิปเงินจอง (VERIFIED) หรือรอยืนยัน OTP ลงนาม
                </p>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              {pendingSlipReview.map((contract) => (
                <Link
                  key={`slip-${contract.id}`}
                  href={`/contracts/${contract.id}/payment`}
                  className="flex items-center justify-between gap-3 rounded-xl bg-white border border-violet-200 hover:border-violet-400 p-3 transition-all shadow-sm"
                >
                  <div className="min-w-0">
                    <p className="text-sm font-bold text-slate-900 truncate">
                      {contract.contract_code ||
                        contract.contract_no ||
                        contract.id.slice(0, 8).toUpperCase()}
                    </p>
                    <p className="text-xs text-violet-700 mt-0.5">
                      แนบสลิปเงินจองแล้ว {formatBaht(contract.booking_amount)} •
                      รอตรวจรับ
                    </p>
                  </div>
                  <span className="inline-flex items-center gap-1 rounded-lg bg-violet-600 text-white px-3 py-1.5 text-xs font-bold shrink-0">
                    ตรวจสลิป
                    <ArrowRight className="w-3.5 h-3.5" />
                  </span>
                </Link>
              ))}
              {pendingMySignature.map((contract) => (
                <Link
                  key={contract.id}
                  href={`/contracts/${contract.id}/sign`}
                  className="flex items-center justify-between gap-3 rounded-xl bg-white border border-amber-200 hover:border-amber-400 p-3 transition-all shadow-sm"
                >
                  <div className="min-w-0">
                    <p className="text-sm font-bold text-slate-900 truncate">
                      {contract.contract_code ||
                        contract.contract_no ||
                        contract.id.slice(0, 8).toUpperCase()}
                    </p>
                    <p className="text-xs text-slate-500 mt-0.5">
                      {contract.document_type === "BOOKING"
                        ? `ใบจอง ${formatBaht(contract.booking_amount)}`
                        : `ค่าเช่า ${formatBaht(contract.monthly_rent)}/เดือน`}{" "}
                      • {formatThaiDate(contract.start_date)}
                    </p>
                  </div>
                  <span className="inline-flex items-center gap-1 rounded-lg bg-amber-600 text-white px-3 py-1.5 text-xs font-bold shrink-0">
                    เซ็นเลย
                    <ArrowRight className="w-3.5 h-3.5" />
                  </span>
                </Link>
              ))}
            </div>
          </section>
        )}

      {/* Primary Tabs: ใบจอง (Bookings) vs สัญญาเช่า (Leases) + Status Filter */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {(
            [
              { key: "ALL", label: "ทั้งหมด" },
              { key: "BOOKING", label: "ใบจอง (Bookings)" },
              { key: "LEASE", label: "สัญญาเช่า (Leases)" },
            ] as Array<{ key: DocTypeFilter; label: string }>
          ).map((f) => {
            const active = docTypeFilter === f.key;
            return (
              <button
                key={f.key}
                type="button"
                onClick={() => setDocTypeFilter(f.key)}
                className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-bold transition-colors ${
                  active
                    ? "bg-slate-900 text-white shadow-sm"
                    : "bg-white text-slate-600 border border-slate-200 hover:bg-slate-50"
                }`}
              >
                <span>{f.label}</span>
                <span
                  className={`rounded-full px-1.5 py-0.5 text-[10px] ${
                    active
                      ? "bg-white/20 text-white"
                      : "bg-slate-100 text-slate-600"
                  }`}
                >
                  {docTypeCounts[f.key]}
                </span>
              </button>
            );
          })}
        </div>

        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar pb-1">
            {STATUS_TABS.map((tab) => {
              const active = activeTab === tab.key;
              return (
                <button
                  key={tab.key}
                  type="button"
                  onClick={() => setActiveTab(tab.key)}
                  className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl px-3.5 py-2 text-xs font-semibold transition-colors ${
                    active
                      ? "bg-brand-700 text-white shadow-sm"
                      : "bg-white text-slate-600 border border-slate-200 hover:bg-slate-100"
                  }`}
                >
                  <span>{tab.label}</span>
                  <span
                    className={`rounded-full px-1.5 py-0.5 text-[10px] ${
                      active
                        ? "bg-white/20 text-white"
                        : "bg-slate-100 text-slate-600"
                    }`}
                  >
                    {countsByStatus[tab.key] ?? 0}
                  </span>
                </button>
              );
            })}
          </div>

          {hasToken && (
            <button
              type="button"
              onClick={loadContracts}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-xl bg-white border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50 shrink-0"
              aria-label="รีเฟรชรายการสัญญา"
            >
              <RefreshCw
                className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`}
              />
              <span className="hidden sm:inline">รีเฟรช</span>
            </button>
          )}
        </div>

        {/* Error Alert */}
        {error && (
          <div
            role="alert"
            className="rounded-xl bg-rose-50 border border-rose-200 p-3.5 text-xs sm:text-sm text-rose-800 flex items-start gap-2.5"
          >
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
            <div className="space-y-1">
              <p className="font-semibold">ไม่สามารถโหลดข้อมูลได้</p>
              <p>{error}</p>
            </div>
          </div>
        )}

        {/* Loading State */}
        {loading && (
          <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
            <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
            <p className="text-sm font-medium">กำลังโหลดรายการสัญญาเช่า...</p>
          </div>
        )}

        {/* Empty State */}
        {!loading && hasToken && !error && filteredContracts.length === 0 && (
          <div className="rounded-2xl bg-white border border-dashed border-slate-300 p-10 text-center space-y-3">
            <div className="w-12 h-12 rounded-2xl bg-slate-100 text-slate-400 mx-auto flex items-center justify-center">
              <FileText className="w-6 h-6" />
            </div>
            <div className="space-y-1">
              <p className="text-sm font-bold text-slate-800">
                ยังไม่มีสัญญาเช่าในหมวดนี้
              </p>
              <p className="text-xs text-slate-500">
                เริ่มต้นสร้างสัญญาเช่าฉบับใหม่พร้อมแนบรูปภาพและระบบลงนาม OTP
              </p>
            </div>
            <Link
              href="/contracts/new"
              className="inline-flex items-center gap-1.5 rounded-xl bg-brand-700 text-white px-4 py-2.5 text-xs font-bold hover:bg-brand-800"
            >
              <FilePlus2 className="w-4 h-4" />
              สร้างสัญญาฉบับแรก
            </Link>
          </div>
        )}

        {/* Contract Cards Grid */}
        {!loading && filteredContracts.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
            {filteredContracts.map((contract) => {
              const statusMeta =
                CONTRACT_STATUS_META[contract.status as ContractStatus] ??
                CONTRACT_STATUS_META.DRAFT;
              const docType = contract.document_type || "LEASE";
              const langMode = contract.language_mode || "TH";
              const docMeta = DOCUMENT_TYPE_META[docType];
              const langMeta = LANGUAGE_MODE_META[langMode];
              const pdfMeta = PDF_STATUS_META[contract.pdf_status];
              const primaryAction = getPrimaryAction(contract);
              const isBooking = docType === "BOOKING";

              return (
                <article
                  key={contract.id}
                  className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 flex flex-col justify-between gap-3.5 hover:border-brand-300 transition-colors"
                >
                  <div className="space-y-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="text-sm sm:text-base font-bold text-slate-900 truncate">
                          {contract.contract_no ||
                            `${docMeta.shortLabel} ${contract.id.slice(0, 8).toUpperCase()}`}
                        </p>
                        <div className="flex items-center gap-1.5 text-xs text-slate-500 mt-0.5">
                          <Calendar className="w-3.5 h-3.5 shrink-0" />
                          <span>
                            {isBooking
                              ? contract.start_date
                                ? `คาดเข้าอยู่ ${formatThaiDate(contract.start_date)}`
                                : "ใบจองสิทธิ์การเช่า"
                              : `${formatThaiDate(contract.start_date)} – ${formatThaiDate(contract.end_date)}`}
                          </span>
                        </div>
                      </div>
                      <span
                        className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold shrink-0 ${statusMeta.badgeClass}`}
                      >
                        {statusMeta.label}
                      </span>
                    </div>

                    <div className="grid grid-cols-2 gap-2 rounded-xl bg-slate-50 border border-slate-100 p-2.5 text-xs">
                      <div>
                        <p className="text-[11px] text-slate-500">
                          {isBooking ? "ยอดเงินจอง" : "ค่าเช่ารายเดือน"}
                        </p>
                        <p className="font-bold text-slate-900">
                          {isBooking
                            ? formatBaht(contract.booking_amount)
                            : formatBaht(contract.monthly_rent)}
                        </p>
                      </div>
                      <div>
                        <p className="text-[11px] text-slate-500">
                          {isBooking ? "ค่าเช่ารายเดือน" : "ประกัน + ล่วงหน้า"}
                        </p>
                        <p className="font-bold text-slate-900">
                          {isBooking
                            ? formatBaht(contract.monthly_rent)
                            : formatBaht(
                                Number(contract.security_deposit) +
                                  Number(contract.advance_rent)
                              )}
                        </p>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-semibold ${docMeta.badgeClass}`}
                      >
                        {docMeta.shortLabel}
                      </span>
                      <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 border border-slate-200 px-2 py-0.5 text-[11px] font-semibold text-slate-700">
                        <Globe2 className="w-3 h-3" />
                        {langMeta.shortLabel}
                      </span>
                      {contract.is_business_operator && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 border border-indigo-200 px-2 py-0.5 text-[11px] font-semibold text-indigo-800">
                          <ShieldCheck className="w-3 h-3" />
                          โหมด สคบ.
                        </span>
                      )}
                      {contract.is_locked && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 border border-amber-200 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                          <Lock className="w-3 h-3" />
                          ล็อกถาวร
                        </span>
                      )}
                      {contract.pdf_status !== "NONE" && (
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${pdfMeta.badgeClass}`}
                        >
                          {contract.pdf_status === "COMPLETED" && (
                            <CheckCircle2 className="w-3 h-3" />
                          )}
                          {pdfMeta.label}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Action Footer */}
                  <div className="flex items-center justify-between gap-2 pt-2 border-t border-slate-100">
                    <div className="flex items-center gap-1">
                      <Link
                        href={`/contracts/${contract.id}/edit`}
                        className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                        title="ดู/แก้ไขข้อมูล"
                      >
                        <FileEdit className="w-4 h-4" />
                      </Link>
                      {isBooking ? (
                        <Link
                          href={`/contracts/${contract.id}/payment`}
                          className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 hover:text-violet-700"
                          title="PromptPay QR & สลิปโอนเงินจอง"
                        >
                          <QrCode className="w-4 h-4" />
                        </Link>
                      ) : (
                        <Link
                          href={`/contracts/${contract.id}/attachments`}
                          className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                          title="จัดการรูปภาพแนบท้าย"
                        >
                          <Camera className="w-4 h-4" />
                        </Link>
                      )}
                      <Link
                        href={`/contracts/${contract.id}/pdf`}
                        className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                        title="ดาวน์โหลด PDF & Audit Logs"
                      >
                        <FileDown className="w-4 h-4" />
                      </Link>
                    </div>

                    <Link
                      href={primaryAction.href}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-3.5 py-2 text-xs font-bold transition-colors"
                    >
                      <span>{primaryAction.label}</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </Link>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
