"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  AlertCircle,
  ArrowRightLeft,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Download,
  ExternalLink,
  FileDown,
  History,
  Loader2,
  RefreshCw,
  Share2,
  ShieldCheck,
} from "lucide-react";
import {
  ApiError,
  convertBookingToLease,
  decodeAuthPrincipal,
  getContract,
  getPdfSignedUrl,
  getPdfStatus,
  listAuditLogs,
  retryPdfGeneration,
} from "@/lib/api";
import {
  AUDIT_EVENT_LABELS,
  LANGUAGE_MODE_META,
  formatBaht,
  formatThaiDateTime,
} from "@/lib/format";
import type {
  AuditLogOut,
  ContractDetailOut,
  LanguageMode,
  PdfSignedUrlResponse,
  PdfStatusResponse,
} from "@/lib/types";
import { ContractStepNav } from "@/components/ContractStepNav";

const PDF_POLL_INTERVAL_MS = 2000;

export default function ContractPdfPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const contractId = params.id;

  const [activeTab, setActiveTab] = useState<"pdf" | "audit">("pdf");
  const [contract, setContract] = useState<ContractDetailOut | null>(null);
  const [pdfStatus, setPdfStatus] = useState<PdfStatusResponse | null>(null);
  const [pdfLink, setPdfLink] = useState<PdfSignedUrlResponse | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogOut[]>([]);
  const [auditTotal, setAuditTotal] = useState(0);

  // Convert Booking to Lease state
  const [convertStartDate, setConvertStartDate] = useState(() =>
    new Date().toISOString().slice(0, 10)
  );
  const [convertEndDate, setConvertEndDate] = useState(() => {
    const d = new Date();
    d.setFullYear(d.getFullYear() + 1);
    return d.toISOString().slice(0, 10);
  });
  const [convertLang, setConvertLang] = useState<LanguageMode>("TH");
  const [converting, setConverting] = useState(false);

  const [loading, setLoading] = useState(true);
  const [loadingLink, setLoadingLink] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [copiedSha, setCopiedSha] = useState(false);
  const [showViewer, setShowViewer] = useState(false);
  const [shareFeedback, setShareFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const fetchSignedPdfLink = useCallback(
    async (force = false) => {
      setLoadingLink(true);
      try {
        const res = await getPdfSignedUrl(contractId, force);
        setPdfLink(res);
        return res;
      } catch (err) {
        setError(
          err instanceof ApiError
            ? err.message
            : "ไม่สามารถสร้างลิงก์ดาวน์โหลด PDF ชั่วคราวได้"
        );
        return null;
      } finally {
        setLoadingLink(false);
      }
    },
    [contractId]
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [detail, statusRes, auditRes] = await Promise.all([
        getContract(contractId),
        getPdfStatus(contractId),
        listAuditLogs(contractId, 100, 0),
      ]);
      setContract(detail);
      setPdfStatus(statusRes);
      setAuditLogs(auditRes.items);
      setAuditTotal(auditRes.total);
      setConvertLang(detail.language_mode || "TH");
      if (detail.start_date) setConvertStartDate(detail.start_date);
      if (detail.end_date) setConvertEndDate(detail.end_date);

      if (statusRes.pdf_status === "COMPLETED") {
        await fetchSignedPdfLink(false);
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดสถานะเอกสาร PDF ได้"
      );
    } finally {
      setLoading(false);
    }
  }, [contractId, fetchSignedPdfLink]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  // Poll GET /api/v1/contracts/{id}/pdf/status every 2 seconds while GENERATING
  useEffect(() => {
    if (pdfStatus?.pdf_status !== "GENERATING") return;

    const interval = setInterval(async () => {
      try {
        const latest = await getPdfStatus(contractId);
        setPdfStatus(latest);
        if (latest.pdf_status === "COMPLETED") {
          await fetchSignedPdfLink(true);
          const logs = await listAuditLogs(contractId, 100, 0);
          setAuditLogs(logs.items);
          setAuditTotal(logs.total);
        }
      } catch {
        // Keep polling gently on transient network hiccups
      }
    }, PDF_POLL_INTERVAL_MS);

    return () => clearInterval(interval);
  }, [contractId, pdfStatus?.pdf_status, fetchSignedPdfLink]);

  const handleRetryPdf = async () => {
    if (retrying) return;
    setRetrying(true);
    setError(null);
    try {
      const res = await retryPdfGeneration(contractId);
      setPdfStatus(res);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถสั่งสร้างไฟล์ PDF ใหม่ได้"
      );
    } finally {
      setRetrying(false);
    }
  };

  const handleOpenOrDownload = async (mode: "open" | "download") => {
    const link = (await fetchSignedPdfLink(false)) || pdfLink;
    if (!link?.url) return;

    if (mode === "open") {
      window.open(link.url, "_blank", "noopener,noreferrer");
      return;
    }

    const anchor = document.createElement("a");
    anchor.href = link.url;
    anchor.download = link.filename || "lease-contract.pdf";
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
  };

  const handleCopySha256 = async () => {
    const hash = pdfStatus?.final_pdf_sha256 || pdfLink?.sha256;
    if (!hash) return;
    try {
      await navigator.clipboard.writeText(hash);
      setCopiedSha(true);
      setTimeout(() => setCopiedSha(false), 2500);
    } catch {
      setError("เบราว์เซอร์ไม่อนุญาตให้คัดลอกอัตโนมัติ กรุณาคัดลอกข้อความด้วยตนเอง");
    }
  };

  const handleWebShare = async () => {
    setShareFeedback(null);
    const link = (await fetchSignedPdfLink(false)) || pdfLink;
    if (!link?.url) return;

    const title = `สัญญาเช่า ${contract?.contract_no || contractId.slice(0, 8).toUpperCase()}`;
    const text = `${title}\nจำนวน ${pdfStatus?.total_pdf_pages ?? "-"} หน้า\nSHA-256: ${pdfStatus?.final_pdf_sha256 ?? "-"}\n(ลิงก์ดาวน์โหลดชั่วคราวมีอายุ 10 นาที)`;

    if (typeof navigator !== "undefined" && typeof navigator.share === "function") {
      try {
        await navigator.share({
          title,
          text,
          url: link.url,
        });
        setShareFeedback("แชร์เอกสารเรียบร้อยแล้ว");
        return;
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return; // User closed share sheet
        }
      }
    }

    // Fallback for desktop browsers without Web Share API
    try {
      await navigator.clipboard.writeText(`${text}\n${link.url}`);
      setShareFeedback(
        "คัดลอกลิงก์ชั่วคราว (อายุ 10 นาที) และค่า SHA-256 แล้ว สามารถวางส่งต่อทาง LINE/Email ได้ทันที"
      );
    } catch {
      setShareFeedback("กรุณากดดาวน์โหลด PDF แล้วส่งต่อผ่านแอป LINE หรือ Email");
    }
  };

  const handleConvertToLease = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!contract || converting) return;
    if (!convertStartDate || !convertEndDate || convertEndDate <= convertStartDate) {
      setError("วันสิ้นสุดสัญญาเช่าต้องมากกว่าวันเริ่มต้นสัญญา");
      return;
    }

    setConverting(true);
    setError(null);
    try {
      const res = await convertBookingToLease(contractId, {
        start_date: convertStartDate,
        end_date: convertEndDate,
        language_mode: convertLang,
      });
      router.push(`/contracts/${res.lease.id}/edit`);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถแปลงใบจองเป็นสัญญาเช่าได้"
      );
      setConverting(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
        <p className="text-sm font-medium">กำลังตรวจสอบสถานะไฟล์ PDF...</p>
      </div>
    );
  }

  const currentStatus = pdfStatus?.pdf_status || contract?.pdf_status || "NONE";
  const sha256 = pdfStatus?.final_pdf_sha256 || pdfLink?.sha256;
  const totalPages = pdfStatus?.total_pdf_pages ?? pdfLink?.total_pages;
  const principal = decodeAuthPrincipal();
  const isCreator = Boolean(
    principal?.tokenType === "user" &&
      contract &&
      principal.userId === contract.created_by
  );
  const isLandlordOrAgent = Boolean(
    principal?.tokenType === "user" &&
      contract?.parties.some(
        (p) =>
          (p.role === "LANDLORD" || p.role === "AGENT") &&
          ((p.user_id && p.user_id === principal.userId) ||
            (principal.email &&
              p.signer_email.toLowerCase() === principal.email.toLowerCase()))
      )
  );
  const isOwner = isCreator || isLandlordOrAgent;
  const verifiedBookingSum = (contract?.payments || [])
    .filter((p) => p.purpose === "BOOKING_FEE" && p.payment_status === "VERIFIED")
    .reduce((acc, p) => acc + Number(p.amount || 0), 0);
  const grossMoveIn =
    Number(contract?.security_deposit || 0) + Number(contract?.advance_rent || 0);
  const netMoveInPreview = Math.max(0, grossMoveIn - verifiedBookingSum);
  const canConvertBooking = Boolean(
    isOwner &&
      contract?.document_type === "BOOKING" &&
      (pdfStatus?.contract_status || contract?.status) === "ACTIVE" &&
      verifiedBookingSum > 0
  );

  return (
    <div className="space-y-4">
      <ContractStepNav
        contractId={contractId}
        contractNo={contract?.contract_code || contract?.contract_no}
        status={pdfStatus?.contract_status || contract?.status}
        documentType={contract?.document_type}
        languageMode={contract?.language_mode}
        isLocked={contract?.is_locked}
        activeStep="pdf"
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

      {/* Tabs: PDF vs Audit Logs */}
      <div className="inline-flex rounded-xl bg-white border border-slate-200 p-1 shadow-sm">
        <button
          type="button"
          onClick={() => setActiveTab("pdf")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-4 py-2 text-xs sm:text-sm font-bold transition-colors ${
            activeTab === "pdf"
              ? "bg-brand-700 text-white"
              : "text-slate-600 hover:bg-slate-50"
          }`}
        >
          <FileDown className="w-4 h-4" />
          ไฟล์ PDF ฉบับสมบูรณ์
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("audit")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-4 py-2 text-xs sm:text-sm font-bold transition-colors ${
            activeTab === "audit"
              ? "bg-brand-700 text-white"
              : "text-slate-600 hover:bg-slate-50"
          }`}
        >
          <History className="w-4 h-4" />
          ประวัติการใช้งาน ({auditTotal})
        </button>
      </div>

      {/* TAB 1: PDF Status, Polling, Viewer/Download, SHA-256 & Web Share */}
      {activeTab === "pdf" && (
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-5 space-y-5">
          {currentStatus === "NONE" && (
            <div className="text-center py-6 space-y-3">
              <div className="w-12 h-12 rounded-2xl bg-slate-100 text-slate-500 mx-auto flex items-center justify-center">
                <Clock className="w-6 h-6" />
              </div>
              <div className="space-y-1">
                <h1 className="text-base font-bold text-slate-900">
                  ยังไม่เริ่มสร้างไฟล์ PDF
                </h1>
                <p className="text-xs sm:text-sm text-slate-600 max-w-md mx-auto">
                  ไฟล์ PDF ฉบับสมบูรณ์ (พร้อมลายเซ็นและภาคผนวก ก–ข)
                  จะถูกสร้างอัตโนมัติทันทีที่คู่สัญญาทุกฝ่ายลงนามครบถ้วน
                </p>
              </div>
              <Link
                href={`/contracts/${contractId}/sign`}
                className="inline-flex items-center gap-1.5 rounded-xl bg-brand-700 text-white px-4 py-2.5 text-xs font-bold hover:bg-brand-800"
              >
                ไปตรวจสอบสถานะการลงนาม (S5)
              </Link>
            </div>
          )}

          {currentStatus === "GENERATING" && (
            <div className="text-center py-8 space-y-3">
              <Loader2 className="w-10 h-10 animate-spin text-brand-700 mx-auto" />
              <div className="space-y-1">
                <h1 className="text-base sm:text-lg font-bold text-slate-900">
                  กำลังสร้างไฟล์ PDF ภาษาไทยและภาคผนวก ก–ข...
                </h1>
                <p className="text-xs sm:text-sm text-slate-600 max-w-md mx-auto">
                  ระบบกำลังตรวจสอบความคืบหน้าอัตโนมัติทุก 2 วินาที
                  (จัดเรียงมิเตอร์น้ำ–ไฟขึ้นหน้าแรก ควบคุมขนาด ≤18 MB และคำนวณ
                  SHA-256)
                </p>
              </div>
            </div>
          )}

          {currentStatus === "FAILED" && (
            <div className="rounded-2xl bg-rose-50 border border-rose-200 p-5 space-y-3">
              <div className="flex items-start gap-3">
                <AlertCircle className="w-6 h-6 text-rose-600 shrink-0 mt-0.5" />
                <div className="space-y-1">
                  <h1 className="text-base font-bold text-rose-950">
                    การสร้างไฟล์ PDF ขัดข้อง (FAILED)
                  </h1>
                  <p className="text-xs sm:text-sm text-rose-800">
                    {pdfStatus?.pdf_error_message ||
                      "เกิดข้อผิดพลาดระหว่างจัดทำเอกสาร PDF กรุณากดลองใหม่อีกครั้ง"}
                  </p>
                </div>
              </div>
              <button
                type="button"
                disabled={retrying}
                onClick={handleRetryPdf}
                className="inline-flex items-center gap-2 rounded-xl bg-rose-600 hover:bg-rose-700 text-white px-4 py-2.5 text-xs sm:text-sm font-bold disabled:opacity-50"
              >
                {retrying ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <RefreshCw className="w-4 h-4" />
                )}
                ลองสร้างไฟล์ PDF ใหม่อีกครั้ง (Retry)
              </button>
            </div>
          )}

          {currentStatus === "COMPLETED" && (
            <div className="space-y-5">
              {/* Success Banner */}
              <div className="rounded-2xl bg-emerald-50 border border-emerald-200 p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded-xl bg-emerald-600 text-white flex items-center justify-center shrink-0">
                    <CheckCircle2 className="w-6 h-6" />
                  </div>
                  <div>
                    <h1 className="text-sm sm:text-base font-bold text-emerald-950">
                      สัญญาเช่า PDF ฉบับสมบูรณ์พร้อมใช้งานแล้ว (Write-Once)
                    </h1>
                    <p className="text-xs text-emerald-800">
                      เข้าถึงผ่าน Private Signed URL อายุ 10 นาที •{" "}
                      <code>Cache-Control: no-store, private</code>
                    </p>
                  </div>
                </div>
                {totalPages !== null && totalPages !== undefined && (
                  <span className="rounded-xl bg-white border border-emerald-200 px-3 py-1.5 text-xs font-bold text-emerald-900">
                    จำนวนทั้งหมด {totalPages} หน้า
                  </span>
                )}
              </div>

              {/* Action Buttons: View, Download, Web Share API */}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                <button
                  type="button"
                  disabled={loadingLink}
                  onClick={() => handleOpenOrDownload("open")}
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-4 py-3 text-sm font-bold shadow-sm disabled:opacity-50"
                >
                  {loadingLink ? (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  ) : (
                    <ExternalLink className="w-4 h-4" />
                  )}
                  เปิดอ่าน PDF
                </button>

                <button
                  type="button"
                  disabled={loadingLink}
                  onClick={() => handleOpenOrDownload("download")}
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white px-4 py-3 text-sm font-bold shadow-sm disabled:opacity-50"
                >
                  <Download className="w-4 h-4" />
                  ดาวน์โหลด PDF
                </button>

                <button
                  type="button"
                  disabled={loadingLink}
                  onClick={handleWebShare}
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white px-4 py-3 text-sm font-bold shadow-sm disabled:opacity-50"
                >
                  <Share2 className="w-4 h-4" />
                  แชร์ต่อ (LINE / Email)
                </button>
              </div>

              {shareFeedback && (
                <p className="text-xs text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-xl px-3 py-2">
                  {shareFeedback}
                </p>
              )}

              {/* Inline PDF Viewer (Signed URL kept in memory only) */}
              <div className="rounded-2xl border border-slate-200 overflow-hidden">
                <div className="flex items-center justify-between gap-2 bg-slate-50 px-3 py-2 border-b border-slate-200">
                  <span className="text-xs font-bold text-slate-700">
                    ตัวอย่างเอกสาร / Preview
                  </span>
                  <button
                    type="button"
                    disabled={loadingLink}
                    onClick={async () => {
                      if (!showViewer) {
                        // Memory cache returns a still-valid URL or silently refreshes an expired one
                        await fetchSignedPdfLink(false);
                      }
                      setShowViewer((v) => !v);
                    }}
                    className="rounded-lg bg-white border border-slate-300 hover:bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700 disabled:opacity-50"
                  >
                    {showViewer ? "ซ่อนตัวอย่าง" : "แสดงตัวอย่างในหน้านี้"}
                  </button>
                </div>
                {showViewer && pdfLink?.url && (
                  <iframe
                    key={pdfLink.url}
                    src={pdfLink.url}
                    title="Signed contract PDF preview"
                    className="w-full h-[70vh] bg-slate-100"
                  />
                )}
              </div>

              {/* SHA-256 Integrity Box */}
              <div className="rounded-2xl bg-slate-50 border border-slate-200 p-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-bold text-slate-700 flex items-center gap-1.5">
                    <ShieldCheck className="w-4 h-4 text-brand-700" />
                    ลายนิ้วมือดิจิทัลยืนยันความถูกต้องของไฟล์ (SHA-256)
                  </span>
                  <button
                    type="button"
                    disabled={!sha256}
                    onClick={handleCopySha256}
                    className="inline-flex items-center gap-1 rounded-lg bg-white border border-slate-300 hover:bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700 disabled:opacity-40"
                  >
                    {copiedSha ? (
                      <>
                        <Check className="w-3.5 h-3.5 text-emerald-600" />
                        คัดลอกแล้ว
                      </>
                    ) : (
                      <>
                        <Copy className="w-3.5 h-3.5" />
                        คัดลอก SHA-256
                      </>
                    )}
                  </button>
                </div>
                <p className="font-mono text-[11px] sm:text-xs text-slate-800 break-all bg-white rounded-xl border border-slate-200 px-3 py-2">
                  {sha256 || "-"}
                </p>
                {contract?.identity_purge_after && (
                  <p className="text-[11px] text-slate-500">
                    กำหนดลบเอกสารแสดงตัวตนตาม PDPA อัตโนมัติ:{" "}
                    <strong>
                      {formatThaiDateTime(contract.identity_purge_after)}
                    </strong>
                  </p>
                )}
              </div>

              {/* Convert ACTIVE Booking to Full Lease Agreement */}
              {canConvertBooking && (
                <form
                  onSubmit={handleConvertToLease}
                  className="rounded-2xl bg-violet-50 border-2 border-violet-200 p-4 sm:p-5 space-y-4"
                >
                  <div className="space-y-1">
                    <h2 className="text-sm sm:text-base font-bold text-violet-950 flex items-center gap-2">
                      <ArrowRightLeft className="w-5 h-5 text-violet-700" />
                      แปลงใบจองเป็นสัญญาเช่าฉบับเต็ม (Convert to Lease)
                    </h2>
                    <p className="text-xs text-violet-800">
                      ระบบจะคัดลอกข้อมูลห้อง คู่สัญญา และนำยอดเงินจองที่ตรวจรับแล้วมาหักจากยอดชำระวันทำสัญญาให้อัตโนมัติ
                    </p>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 rounded-xl bg-white border border-violet-200 p-3 text-xs">
                    <div>
                      <p className="text-slate-500">ยอดรวมวันทำสัญญา (ประกัน+ล่วงหน้า)</p>
                      <p className="font-bold text-slate-900 mt-0.5">
                        {formatBaht(grossMoveIn)}
                      </p>
                    </div>
                    <div>
                      <p className="text-emerald-700">หักเงินจองที่ตรวจรับแล้ว</p>
                      <p className="font-bold text-emerald-700 mt-0.5">
                        -{formatBaht(verifiedBookingSum)}
                      </p>
                    </div>
                    <div>
                      <p className="text-violet-800">ยอดสุทธิชำระวันทำสัญญา</p>
                      <p className="font-extrabold text-violet-950 text-sm mt-0.5">
                        {formatBaht(netMoveInPreview)}
                      </p>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 mb-1">
                        วันเริ่มสัญญาเช่า *
                      </label>
                      <input
                        type="date"
                        required
                        value={convertStartDate}
                        onChange={(e) => setConvertStartDate(e.target.value)}
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 mb-1">
                        วันสิ้นสุดสัญญาเช่า *
                      </label>
                      <input
                        type="date"
                        required
                        value={convertEndDate}
                        onChange={(e) => setConvertEndDate(e.target.value)}
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 mb-1">
                        โหมดภาษาสัญญาเช่า
                      </label>
                      <select
                        value={convertLang}
                        onChange={(e) =>
                          setConvertLang(e.target.value as LanguageMode)
                        }
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                      >
                        {(["TH", "EN", "TH_EN"] as LanguageMode[]).map((lm) => (
                          <option key={lm} value={lm}>
                            {LANGUAGE_MODE_META[lm].label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <button
                    type="submit"
                    disabled={converting}
                    className="inline-flex items-center justify-center gap-2 rounded-xl bg-violet-700 hover:bg-violet-800 text-white px-5 py-3 text-sm font-bold shadow-sm disabled:opacity-50"
                  >
                    {converting ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <ArrowRightLeft className="w-4 h-4" />
                    )}
                    สร้างสัญญาเช่าฉบับเต็มพร้อมหักยอดเงินจองทันที
                  </button>
                </form>
              )}
            </div>
          )}
        </section>
      )}

      {/* TAB 2: Audit Logs */}
      {activeTab === "audit" && (
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm sm:text-base font-bold text-slate-900">
              บันทึกเหตุการณ์ทั้งหมด (Audit Trail)
            </h2>
            <button
              type="button"
              onClick={loadAll}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-semibold text-slate-600 hover:bg-slate-50"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              รีเฟรช
            </button>
          </div>

          {auditLogs.length === 0 ? (
            <p className="text-xs text-slate-500 py-6 text-center">
              ยังไม่มีบันทึกประวัติการใช้งาน
            </p>
          ) : (
            <ol className="divide-y divide-slate-100">
              {auditLogs.map((log) => (
                <li key={log.id} className="py-3 space-y-1">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs sm:text-sm font-bold text-slate-900">
                      {AUDIT_EVENT_LABELS[log.event_type] || log.event_type}
                    </span>
                    <span className="text-[11px] text-slate-500">
                      {formatThaiDateTime(log.created_at)}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                    <span className="font-mono bg-slate-100 px-1.5 py-0.5 rounded">
                      {log.event_type}
                    </span>
                    {log.ip_address && <span>IP: {log.ip_address}</span>}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </section>
      )}
    </div>
  );
}
