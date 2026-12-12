"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  AlertCircle,
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Camera,
  CheckCircle2,
  Droplets,
  ImagePlus,
  Loader2,
  Lock,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import {
  ApiError,
  deleteAttachment,
  fetchAttachmentSignedUrls,
  getContract,
  recordPdpaConsent,
  reorderAttachments,
  uploadAttachment,
} from "@/lib/api";
import {
  CAPTION_QUICK_CHIPS,
  CATEGORY_META,
  ROOM_TAG_LABEL_MAP,
  ROOM_TAG_OPTIONS,
  formatBytes,
} from "@/lib/format";
import { preResizeImageForUpload } from "@/lib/imageResize";
import type {
  AttachmentCategory,
  AttachmentOut,
  ContractDetailOut,
} from "@/lib/types";
import { ContractStepNav } from "@/components/ContractStepNav";
import { SignedAttachmentImage } from "@/components/SignedAttachmentImage";

const MAX_PHOTOS = 50;
const UPLOAD_CONCURRENCY = 2; // Protect Render Free 512 MB RAM

interface PendingUploadJob {
  id: string;
  file: File;
  category: AttachmentCategory;
  room_tag: string | null;
  caption: string | null;
  status: "queued" | "resizing" | "uploading" | "done" | "error";
  detail?: string;
}

const CATEGORIES: AttachmentCategory[] = [
  "IDENTITY_OWNERSHIP",
  "CHECKIN_CONDITION",
  "INVENTORY",
];

export default function AttachmentsPage() {
  const params = useParams<{ id: string }>();
  const contractId = params.id;

  const [contract, setContract] = useState<ContractDetailOut | null>(null);
  const [attachments, setAttachments] = useState<AttachmentOut[]>([]);
  const [signedUrlMap, setSignedUrlMap] = useState<Record<string, string | null>>(
    {}
  );
  const [activeCategory, setActiveCategory] =
    useState<AttachmentCategory>("CHECKIN_CONDITION");

  const [roomTag, setRoomTag] = useState<string>("LIVING_ROOM");
  const [caption, setCaption] = useState<string>("");

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);
  const [reordering, setReordering] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  // Upload queue (max 2 concurrent)
  const [uploadJobs, setUploadJobs] = useState<PendingUploadJob[]>([]);
  const [isUploadingBatch, setIsUploadingBatch] = useState(false);

  // PDPA Consent state + modal (supports pre-upload confirmation & auto-retry on PDPA_CONSENT_REQUIRED)
  const [pdpaConsentedSession, setPdpaConsentedSession] = useState(false);
  const [pdpaModalOpen, setPdpaModalOpen] = useState(false);
  const [pdpaSubmitting, setPdpaSubmitting] = useState(false);
  const [pdpaChecked, setPdpaChecked] = useState(false);
  const pendingConsentJobsRef = useRef<PendingUploadJob[] | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const waterMeterInputRef = useRef<HTMLInputElement | null>(null);
  const electricMeterInputRef = useRef<HTMLInputElement | null>(null);

  const isLocked = Boolean(
    contract?.is_locked ||
      contract?.status === "VOID" ||
      contract?.status === "ENDED"
  );

  const refreshSignedUrls = useCallback(
    async (items: AttachmentOut[], force = false) => {
      if (items.length === 0) return;
      try {
        const res = await fetchAttachmentSignedUrls(
          contractId,
          items.map((a) => a.id),
          force
        );
        setSignedUrlMap((prev) => {
          const next = { ...prev };
          for (const item of res.items) {
            next[item.attachment_id] = item.is_purged ? null : item.url;
          }
          return next;
        });
      } catch {
        // SignedAttachmentImage handles fallback gracefully
      }
    },
    [contractId]
  );

  const loadContractAndUrls = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const detail = await getContract(contractId);
      setContract(detail);
      setAttachments(detail.attachments);
      if (detail.attachments.some((a) => a.category === "IDENTITY_OWNERSHIP")) {
        setPdpaConsentedSession(true);
      }
      await refreshSignedUrls(detail.attachments, false);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดรายการรูปภาพแนบได้"
      );
    } finally {
      setLoading(false);
    }
  }, [contractId, refreshSignedUrls]);

  useEffect(() => {
    loadContractAndUrls();
  }, [loadContractAndUrls]);

  // Keep room_tag synced when changing category tab
  useEffect(() => {
    const opts = ROOM_TAG_OPTIONS[activeCategory];
    if (opts.length > 0) {
      // For CHECKIN_CONDITION, default general uploader to LIVING_ROOM because meters have dedicated pinned slots above
      setRoomTag(
        activeCategory === "CHECKIN_CONDITION" ? "LIVING_ROOM" : opts[0].value
      );
    }
  }, [activeCategory]);

  const totalCount = attachments.length;
  const remainingQuota = Math.max(0, MAX_PHOTOS - totalCount);
  const quotaPercent = Math.min(100, Math.round((totalCount / MAX_PHOTOS) * 100));

  const categoryAttachments = useMemo(() => {
    return attachments
      .filter((a) => a.category === activeCategory)
      .sort((a, b) => a.sort_order - b.sort_order);
  }, [attachments, activeCategory]);

  const countsByCategory = useMemo(() => {
    const map: Record<AttachmentCategory, number> = {
      IDENTITY_OWNERSHIP: 0,
      CHECKIN_CONDITION: 0,
      INVENTORY: 0,
    };
    for (const a of attachments) {
      map[a.category] += 1;
    }
    return map;
  }, [attachments]);

  const waterMeterPhoto = useMemo(
    () =>
      attachments.find(
        (a) =>
          a.category === "CHECKIN_CONDITION" &&
          (a.room_tag || "").toUpperCase() === "METER_WATER"
      ) ?? null,
    [attachments]
  );

  const electricMeterPhoto = useMemo(
    () =>
      attachments.find(
        (a) =>
          a.category === "CHECKIN_CONDITION" &&
          (a.room_tag || "").toUpperCase() === "METER_ELECTRIC"
      ) ?? null,
    [attachments]
  );

  // Execute upload jobs with strictly <= 2 concurrent requests (Render Free 512 MB RAM protection)
  const executeUploadQueue = useCallback(
    async (jobs: PendingUploadJob[]) => {
      if (jobs.length === 0) return;

      setIsUploadingBatch(true);
      setError(null);
      setInfoMsg(null);
      setUploadJobs(jobs);

      const uploadedResults: AttachmentOut[] = [];
      const needsPdpaRetryJobs: PendingUploadJob[] = [];
      let cursor = 0;

      const updateJob = (
        id: string,
        patch: Partial<PendingUploadJob>
      ) => {
        setUploadJobs((prev) =>
          prev.map((j) => (j.id === id ? { ...j, ...patch } : j))
        );
      };

      const worker = async () => {
        while (cursor < jobs.length) {
          const idx = cursor;
          cursor += 1;
          const job = jobs[idx];

          try {
            updateJob(job.id, {
              status: "resizing",
              detail: "กำลังย่อรูปบนอุปกรณ์ (≤1,600px / ≤2MB)...",
            });
            const resized = await preResizeImageForUpload(job.file);

            updateJob(job.id, {
              status: "uploading",
              detail: resized.wasCompressed
                ? `กำลังอัปโหลดและประทับลายน้ำ (${formatBytes(resized.originalSize)} → ${formatBytes(resized.compressedSize)})...`
                : `กำลังอัปโหลดและประทับลายน้ำ (${formatBytes(resized.compressedSize)})...`,
            });

            const created = await uploadAttachment(contractId, {
              file: resized.file,
              category: job.category,
              room_tag: job.room_tag,
              caption: job.caption,
            });

            uploadedResults.push(created);
            updateJob(job.id, {
              status: "done",
              detail: "อัปโหลดและประทับลายน้ำสำเร็จ",
            });
          } catch (err) {
            if (err instanceof ApiError) {
              if (err.errorCode === "PDPA_CONSENT_REQUIRED") {
                // Queue for automatic retry immediately after user confirms PDPA consent
                needsPdpaRetryJobs.push({
                  ...job,
                  status: "queued",
                  detail: "รอยืนยันความยินยอม PDPA...",
                });
                updateJob(job.id, {
                  status: "queued",
                  detail: "รอยืนยันความยินยอม PDPA...",
                });
                continue;
              }
              if (err.errorCode === "CONTRACT_LOCKED") {
                setContract((prev) =>
                  prev ? { ...prev, is_locked: true } : prev
                );
              }
              updateJob(job.id, { status: "error", detail: err.message });
              setError(err.message);
            } else {
              const msg =
                err instanceof Error
                  ? err.message
                  : "ไม่สามารถอัปโหลดรูปภาพได้";
              updateJob(job.id, { status: "error", detail: msg });
              setError(msg);
            }
          }
        }
      };

      const workerCount = Math.min(UPLOAD_CONCURRENCY, jobs.length);
      await Promise.all(Array.from({ length: workerCount }, () => worker()));

      if (uploadedResults.length > 0) {
        setAttachments((prev) => {
          const existingIds = new Set(prev.map((a) => a.id));
          const merged = [
            ...prev,
            ...uploadedResults.filter((u) => !existingIds.has(u.id)),
          ];
          return merged;
        });
        await refreshSignedUrls(uploadedResults, true);
        setInfoMsg(
          `อัปโหลดและประทับลายน้ำสำเร็จ ${uploadedResults.length} รูป`
        );
        setCaption("");
      }

      setIsUploadingBatch(false);

      // If backend returned PDPA_CONSENT_REQUIRED, open modal and auto-retry once confirmed
      if (needsPdpaRetryJobs.length > 0) {
        setPdpaConsentedSession(false);
        pendingConsentJobsRef.current = needsPdpaRetryJobs;
        setPdpaChecked(false);
        setPdpaModalOpen(true);
      }
    },
    [contractId, refreshSignedUrls]
  );

  const enqueueFiles = (
    fileList: FileList | null,
    overrideCategory?: AttachmentCategory,
    overrideRoomTag?: string,
    overrideCaption?: string
  ) => {
    if (!fileList || fileList.length === 0 || isLocked) return;

    const category = overrideCategory ?? activeCategory;
    const files = Array.from(fileList);

    if (files.length > remainingQuota) {
      setError(
        `เลือกมา ${files.length} รูป แต่เหลือโควตาอีก ${remainingQuota} รูป (สูงสุด ${MAX_PHOTOS} รูปต่อสัญญา)`
      );
      return;
    }

    const jobs: PendingUploadJob[] = files.map((file, i) => ({
      id: `${Date.now()}-${i}-${file.name}`,
      file,
      category,
      room_tag: overrideRoomTag ?? roomTag ?? null,
      caption: (overrideCaption ?? caption).trim().slice(0, 100) || null,
      status: "queued",
      detail: "รอคิวอัปโหลด...",
    }));

    // Mandatory PDPA Consent Modal before uploading to IDENTITY_OWNERSHIP
    if (category === "IDENTITY_OWNERSHIP" && !pdpaConsentedSession) {
      pendingConsentJobsRef.current = jobs;
      setPdpaChecked(false);
      setPdpaModalOpen(true);
      return;
    }

    executeUploadQueue(jobs);
  };

  const handleConfirmPdpaConsent = async () => {
    if (!pdpaChecked) return;
    setPdpaSubmitting(true);
    setError(null);
    try {
      await recordPdpaConsent(contractId, {
        purpose: "IDENTITY_DOCUMENT_PROCESSING",
        consent_version: "v1.0",
        consented: true,
      });
      setPdpaConsentedSession(true);
      setPdpaModalOpen(false);
      const pendingJobs = pendingConsentJobsRef.current;
      pendingConsentJobsRef.current = null;
      if (pendingJobs && pendingJobs.length > 0) {
        await executeUploadQueue(pendingJobs);
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถบันทึกความยินยอม PDPA ได้ กรุณาลองใหม่"
      );
    } finally {
      setPdpaSubmitting(false);
    }
  };

  const handleMoveOrder = async (index: number, direction: -1 | 1) => {
    if (isLocked || reordering) return;
    const targetIdx = index + direction;
    if (targetIdx < 0 || targetIdx >= categoryAttachments.length) return;

    const reorderedCat = [...categoryAttachments];
    const [moved] = reorderedCat.splice(index, 1);
    reorderedCat.splice(targetIdx, 0, moved);

    const payload = reorderedCat.map((item, idx) => ({
      attachment_id: item.id,
      sort_order: idx,
    }));

    setReordering(true);
    setError(null);
    try {
      const res = await reorderAttachments(contractId, payload);
      setAttachments(res.items);
      setInfoMsg("บันทึกลำดับรูปภาพเรียบร้อยแล้ว");
    } catch (err) {
      if (err instanceof ApiError && err.errorCode === "CONTRACT_LOCKED") {
        setContract((prev) => (prev ? { ...prev, is_locked: true } : prev));
      }
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถเปลี่ยนลำดับรูปภาพได้"
      );
    } finally {
      setReordering(false);
    }
  };

  const handleDeleteAttachment = async (att: AttachmentOut) => {
    if (isLocked || deletingId) return;
    const confirmed = window.confirm(
      "ต้องการลบรูปภาพนี้ออกจากสัญญาเช่าใช่หรือไม่?"
    );
    if (!confirmed) return;

    setDeletingId(att.id);
    setError(null);
    setInfoMsg(null);
    try {
      await deleteAttachment(contractId, att.id);
      setAttachments((prev) => prev.filter((item) => item.id !== att.id));
      setInfoMsg("ลบรูปภาพเรียบร้อยแล้ว");
    } catch (err) {
      if (err instanceof ApiError && err.errorCode === "CONTRACT_LOCKED") {
        setContract((prev) => (prev ? { ...prev, is_locked: true } : prev));
      }
      setError(
        err instanceof ApiError ? err.message : "ไม่สามารถลบรูปภาพได้"
      );
    } finally {
      setDeletingId(null);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
        <p className="text-sm font-medium">กำลังโหลดรูปภาพแนบท้ายสัญญา...</p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <ContractStepNav
        contractId={contractId}
        contractNo={contract?.contract_code || contract?.contract_no}
        status={contract?.status}
        documentType={contract?.document_type}
        languageMode={contract?.language_mode}
        isLocked={contract?.is_locked}
        activeStep="attachments"
      />

      {/* BOOKING documents use the PromptPay + slip screen instead of the 50-photo annex */}
      {contract?.document_type === "BOOKING" && (
        <div className="rounded-2xl bg-sky-50 border border-sky-200 p-4 flex flex-wrap items-center justify-between gap-3 text-sky-950">
          <div className="text-xs sm:text-sm space-y-0.5">
            <p className="font-bold">เอกสารนี้เป็นใบจอง (Booking) / This is a booking document</p>
            <p>ใบจองใช้หน้าชำระเงินจองด้วย PromptPay QR และแนบสลิปโอนเงินแทนภาคผนวกรูปภาพ</p>
          </div>
          <Link
            href={`/contracts/${contractId}/payment`}
            className="inline-flex items-center gap-1.5 rounded-xl bg-sky-700 hover:bg-sky-800 text-white px-4 py-2 text-xs font-bold"
          >
            ไปหน้าชำระเงินจอง / Payment
          </Link>
        </div>
      )}

      {/* Locked Read-Only Banner (403 CONTRACT_LOCKED) */}
      {isLocked && (
        <div className="rounded-2xl bg-amber-50 border border-amber-300 p-4 flex items-start gap-3 text-amber-950">
          <Lock className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
          <div className="text-xs sm:text-sm space-y-0.5">
            <p className="font-bold">โหมดอ่านอย่างเดียว — สัญญาถูกล็อกถาวรแล้ว</p>
            <p>
              หลังจากฝ่ายแรกเซ็นชื่อแล้ว ระบบไม่อนุญาตให้เพิ่ม เรียงลำดับ
              หรือลบรูปภาพแนบเพื่อรักษาความสมบูรณ์ของหลักฐานทางกฎหมาย
            </p>
          </div>
        </div>
      )}

      {/* Quota Progress Bar (X / 50 รูป) */}
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 space-y-2">
        <div className="flex items-center justify-between gap-2 text-xs sm:text-sm">
          <span className="font-bold text-slate-900 flex items-center gap-1.5">
            <Camera className="w-4 h-4 text-brand-700" />
            โควตารูปภาพแนบท้ายสัญญา
          </span>
          <span
            className={`font-mono font-bold ${
              totalCount >= MAX_PHOTOS ? "text-rose-600" : "text-brand-800"
            }`}
          >
            {totalCount} / {MAX_PHOTOS} รูป
          </span>
        </div>
        <div className="h-2.5 w-full rounded-full bg-slate-100 overflow-hidden">
          <div
            className={`h-full rounded-full transition-all duration-300 ${
              totalCount >= MAX_PHOTOS
                ? "bg-rose-600"
                : totalCount >= 40
                  ? "bg-amber-500"
                  : "bg-brand-600"
            }`}
            style={{ width: `${quotaPercent}%` }}
          />
        </div>
        <p className="text-[11px] text-slate-500">
          ระบบย่อรูปบนมือถือก่อนส่ง (≤1,600 px / ≤2 MB), ล้าง EXIF/GPS
          ทั้งหมด และอัปโหลดทีละไม่เกิน 2 ไฟล์พร้อมกันเพื่อความเสถียร
        </p>
      </section>

      {error && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-200 p-3.5 text-xs sm:text-sm text-rose-800 flex items-start gap-2.5"
        >
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {infoMsg && (
        <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3.5 text-xs sm:text-sm text-emerald-800 flex items-start gap-2.5">
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
          <span>{infoMsg}</span>
        </div>
      )}

      {/* 3 Category Tabs */}
      <div className="grid grid-cols-3 gap-2">
        {CATEGORIES.map((cat) => {
          const active = activeCategory === cat;
          const meta = CATEGORY_META[cat];
          return (
            <button
              key={cat}
              type="button"
              onClick={() => setActiveCategory(cat)}
              className={`rounded-2xl border p-3 text-left transition-all ${
                active
                  ? "bg-brand-700 text-white border-brand-700 shadow-sm"
                  : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
              }`}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="text-xs sm:text-sm font-bold truncate">
                  {meta.shortTitle}
                </span>
                <span
                  className={`rounded-full px-1.5 py-0.5 text-[10px] font-bold shrink-0 ${
                    active
                      ? "bg-white/20 text-white"
                      : "bg-slate-100 text-slate-600"
                  }`}
                >
                  {countsByCategory[cat]}
                </span>
              </div>
              <p
                className={`text-[10px] mt-1 truncate ${
                  active ? "text-blue-100" : "text-slate-500"
                }`}
              >
                {meta.annex}
              </p>
            </button>
          );
        })}
      </div>

      {/* Active Category Info Card */}
      <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 space-y-4">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm sm:text-base font-bold text-slate-900">
              {CATEGORY_META[activeCategory].title}
            </h2>
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-semibold text-slate-600">
              {CATEGORY_META[activeCategory].annex}
            </span>
          </div>
          <p className="text-xs text-slate-600 leading-relaxed">
            {CATEGORY_META[activeCategory].description}
          </p>
        </div>

        {/* Pinned Top Slots for CHECKIN_CONDITION: METER_WATER & METER_ELECTRIC */}
        {activeCategory === "CHECKIN_CONDITION" && (
          <div className="rounded-2xl bg-blue-50/70 border border-blue-200 p-3.5 space-y-3">
            <div className="flex items-center gap-1.5 text-xs font-bold text-brand-900">
              <Sparkles className="w-4 h-4 text-brand-700" />
              <span>
                ช่องปักหมุดสำคัญ: ภาพถ่ายมิเตอร์น้ำ–ไฟ (จัดเรียงขึ้นหน้าแรกภาคผนวก ข เสมอ)
              </span>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {/* Pinned METER_WATER */}
              <div className="rounded-xl bg-white border border-blue-200 p-3 flex flex-col justify-between gap-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-bold text-sky-900">
                    <Droplets className="w-4 h-4 text-sky-600" />
                    มิเตอร์น้ำประปา (METER_WATER)
                  </span>
                  {waterMeterPhoto ? (
                    <span className="rounded-full bg-emerald-100 text-emerald-800 px-2 py-0.5 text-[10px] font-bold">
                      แนบแล้ว
                    </span>
                  ) : (
                    <span className="rounded-full bg-amber-100 text-amber-800 px-2 py-0.5 text-[10px] font-bold">
                      แนะนำให้แนบ
                    </span>
                  )}
                </div>

                {waterMeterPhoto && (
                  <div className="rounded-lg overflow-hidden border border-slate-200">
                    <SignedAttachmentImage
                      contractId={contractId}
                      attachmentId={waterMeterPhoto.id}
                      isPurged={waterMeterPhoto.is_purged}
                      purgedAt={waterMeterPhoto.purged_at}
                      initialUrl={signedUrlMap[waterMeterPhoto.id]}
                      alt="ภาพถ่ายมิเตอร์น้ำประปา"
                      className="w-full h-36 object-contain bg-slate-100"
                    />
                  </div>
                )}

                {!isLocked && (
                  <div>
                    <input
                      ref={waterMeterInputRef}
                      type="file"
                      accept="image/*,.heic,.heif"
                      className="hidden"
                      onChange={(e) => {
                        enqueueFiles(
                          e.target.files,
                          "CHECKIN_CONDITION",
                          "METER_WATER",
                          caption.trim() || "เลขมิเตอร์น้ำประปาวันเข้าอยู่"
                        );
                        e.target.value = "";
                      }}
                    />
                    <button
                      type="button"
                      disabled={isUploadingBatch || remainingQuota <= 0}
                      onClick={() => waterMeterInputRef.current?.click()}
                      className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl bg-sky-600 hover:bg-sky-700 text-white px-3 py-2 text-xs font-bold disabled:opacity-50"
                    >
                      <Camera className="w-4 h-4" />
                      {waterMeterPhoto
                        ? "ถ่าย/อัปโหลดภาพมิเตอร์น้ำเพิ่ม"
                        : "ถ่าย/อัปโหลดภาพมิเตอร์น้ำประปา"}
                    </button>
                  </div>
                )}
              </div>

              {/* Pinned METER_ELECTRIC */}
              <div className="rounded-xl bg-white border border-blue-200 p-3 flex flex-col justify-between gap-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-bold text-amber-900">
                    <Zap className="w-4 h-4 text-amber-500" />
                    มิเตอร์ไฟฟ้า (METER_ELECTRIC)
                  </span>
                  {electricMeterPhoto ? (
                    <span className="rounded-full bg-emerald-100 text-emerald-800 px-2 py-0.5 text-[10px] font-bold">
                      แนบแล้ว
                    </span>
                  ) : (
                    <span className="rounded-full bg-amber-100 text-amber-800 px-2 py-0.5 text-[10px] font-bold">
                      แนะนำให้แนบ
                    </span>
                  )}
                </div>

                {electricMeterPhoto && (
                  <div className="rounded-lg overflow-hidden border border-slate-200">
                    <SignedAttachmentImage
                      contractId={contractId}
                      attachmentId={electricMeterPhoto.id}
                      isPurged={electricMeterPhoto.is_purged}
                      purgedAt={electricMeterPhoto.purged_at}
                      initialUrl={signedUrlMap[electricMeterPhoto.id]}
                      alt="ภาพถ่ายมิเตอร์ไฟฟ้า"
                      className="w-full h-36 object-contain bg-slate-100"
                    />
                  </div>
                )}

                {!isLocked && (
                  <div>
                    <input
                      ref={electricMeterInputRef}
                      type="file"
                      accept="image/*,.heic,.heif"
                      className="hidden"
                      onChange={(e) => {
                        enqueueFiles(
                          e.target.files,
                          "CHECKIN_CONDITION",
                          "METER_ELECTRIC",
                          caption.trim() || "เลขมิเตอร์ไฟฟ้าวันเข้าอยู่"
                        );
                        e.target.value = "";
                      }}
                    />
                    <button
                      type="button"
                      disabled={isUploadingBatch || remainingQuota <= 0}
                      onClick={() => electricMeterInputRef.current?.click()}
                      className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl bg-amber-600 hover:bg-amber-700 text-white px-3 py-2 text-xs font-bold disabled:opacity-50"
                    >
                      <Camera className="w-4 h-4" />
                      {electricMeterPhoto
                        ? "ถ่าย/อัปโหลดภาพมิเตอร์ไฟเพิ่ม"
                        : "ถ่าย/อัปโหลดภาพมิเตอร์ไฟฟ้า"}
                    </button>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* General Upload Form (Disabled when locked or quota full) */}
        {!isLocked && (
          <div className="rounded-2xl bg-slate-50 border border-slate-200 p-3.5 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  ระบุจุด / ประเภทภาพ (room_tag)
                </label>
                <select
                  value={roomTag}
                  onChange={(e) => setRoomTag(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs sm:text-sm"
                >
                  {ROOM_TAG_OPTIONS[activeCategory].map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="text-xs font-semibold text-slate-700">
                    คำอธิบายภาพ (caption)
                  </label>
                  <span
                    className={`text-[11px] font-mono ${
                      caption.length >= 100
                        ? "text-rose-600 font-bold"
                        : "text-slate-400"
                    }`}
                  >
                    {caption.length}/100
                  </span>
                </div>
                <input
                  type="text"
                  maxLength={100}
                  value={caption}
                  onChange={(e) => setCaption(e.target.value.slice(0, 100))}
                  placeholder="ระบุคำอธิบายสั้นๆ ไม่เกิน 100 ตัวอักษร"
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs sm:text-sm"
                />
              </div>
            </div>

            {/* Quick Caption Chips */}
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-medium text-slate-500 mr-1">
                คำสำเร็จรูป:
              </span>
              {CAPTION_QUICK_CHIPS[activeCategory].map((chip) => (
                <button
                  key={chip}
                  type="button"
                  onClick={() => setCaption(chip.slice(0, 100))}
                  className="rounded-full bg-white border border-slate-200 hover:border-brand-400 hover:bg-brand-50 px-2.5 py-1 text-[11px] font-medium text-slate-700 transition-colors"
                >
                  + {chip}
                </button>
              ))}
            </div>

            <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-2 pt-1">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*,.heic,.heif"
                multiple
                className="hidden"
                onChange={(e) => {
                  enqueueFiles(e.target.files);
                  e.target.value = "";
                }}
              />

              <button
                type="button"
                disabled={isUploadingBatch || remainingQuota <= 0}
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex items-center justify-center gap-2 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-4 py-2.5 text-xs sm:text-sm font-bold shadow-sm disabled:opacity-50"
              >
                {isUploadingBatch ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <ImagePlus className="w-4 h-4" />
                )}
                <span>
                  {remainingQuota <= 0
                    ? "ครบโควตา 50 รูปแล้ว"
                    : activeCategory === "IDENTITY_OWNERSHIP" &&
                        !pdpaConsentedSession
                      ? "ยืนยัน PDPA และเลือกรูปเอกสาร"
                      : "เลือกรูปภาพ / ถ่ายภาพอัปโหลด"}
                </span>
              </button>

              {activeCategory === "IDENTITY_OWNERSHIP" && (
                <span className="inline-flex items-center gap-1 text-[11px] text-slate-600">
                  <ShieldCheck className="w-4 h-4 text-emerald-600 shrink-0" />
                  ประทับลายน้ำเอียง 35° อัตโนมัติ &amp; ลบหลังจบสัญญา 90 วัน
                </span>
              )}
            </div>
          </div>
        )}

        {/* Active Upload Queue Progress */}
        {uploadJobs.length > 0 && (
          <div className="rounded-xl border border-slate-200 bg-white p-3 space-y-2">
            <div className="flex items-center justify-between text-xs font-bold text-slate-700">
              <span>ความคืบหน้าการอัปโหลด (จำกัดพร้อมกันสูงสุด 2 ไฟล์)</span>
              {!isUploadingBatch && (
                <button
                  type="button"
                  onClick={() => setUploadJobs([])}
                  className="text-slate-400 hover:text-slate-600 text-[11px]"
                >
                  ซ่อนแถบนี้
                </button>
              )}
            </div>
            <div className="space-y-1.5">
              {uploadJobs.map((job) => (
                <div
                  key={job.id}
                  className="flex items-center justify-between gap-2 text-xs rounded-lg bg-slate-50 px-2.5 py-1.5"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    {job.status === "resizing" || job.status === "uploading" ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin text-brand-700 shrink-0" />
                    ) : job.status === "done" ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                    ) : job.status === "error" ? (
                      <AlertCircle className="w-3.5 h-3.5 text-rose-600 shrink-0" />
                    ) : (
                      <span className="w-2 h-2 rounded-full bg-slate-300 shrink-0" />
                    )}
                    <span className="truncate font-medium text-slate-800">
                      {job.file.name}
                    </span>
                  </div>
                  <span
                    className={`text-[11px] shrink-0 ${
                      job.status === "error"
                        ? "text-rose-600 font-semibold"
                        : job.status === "done"
                          ? "text-emerald-700"
                          : "text-slate-500"
                    }`}
                  >
                    {job.detail}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Uploaded Images Gallery for Active Category */}
        <div className="space-y-2.5">
          <h3 className="text-xs font-bold text-slate-600 uppercase tracking-wide">
            รูปภาพในหมวดนี้ ({categoryAttachments.length} รูป)
          </h3>

          {categoryAttachments.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 p-8 text-center text-xs text-slate-500">
              ยังไม่มีรูปภาพในหมวด {CATEGORY_META[activeCategory].shortTitle}
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {categoryAttachments.map((att, idx) => {
                const roomLabel = att.room_tag
                  ? ROOM_TAG_LABEL_MAP[att.room_tag.toUpperCase()] ||
                    att.room_tag
                  : "ทั่วไป";
                return (
                  <div
                    key={att.id}
                    className="rounded-2xl border border-slate-200 bg-white overflow-hidden shadow-sm flex flex-col"
                  >
                    <SignedAttachmentImage
                      contractId={contractId}
                      attachmentId={att.id}
                      isPurged={att.is_purged}
                      purgedAt={att.purged_at}
                      initialUrl={signedUrlMap[att.id]}
                      alt={att.caption || roomLabel}
                      className="w-full h-48 object-contain bg-slate-100"
                    />

                    <div className="p-3 space-y-2 flex-1 flex flex-col justify-between">
                      <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="inline-flex items-center rounded-md bg-brand-50 text-brand-800 px-2 py-0.5 text-[11px] font-bold">
                            #{idx + 1} • {roomLabel}
                          </span>
                          <span className="text-[10px] text-slate-400">
                            {formatBytes(att.file_size_bytes)}
                            {att.has_watermark ? " • มีลายน้ำแล้ว" : ""}
                          </span>
                        </div>
                        <p className="text-xs text-slate-700 leading-snug">
                          {att.caption || (
                            <span className="text-slate-400 italic">
                              ไม่มีคำอธิบายภาพ
                            </span>
                          )}
                        </p>
                      </div>

                      {!isLocked && (
                        <div className="flex items-center justify-between gap-2 pt-2 border-t border-slate-100">
                          <div className="flex items-center gap-1">
                            <button
                              type="button"
                              disabled={idx === 0 || reordering}
                              onClick={() => handleMoveOrder(idx, -1)}
                              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2 py-1 text-[11px] font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-35"
                              title="เลื่อนขึ้น"
                            >
                              <ArrowUp className="w-3.5 h-3.5" />
                              ขึ้น
                            </button>
                            <button
                              type="button"
                              disabled={
                                idx === categoryAttachments.length - 1 ||
                                reordering
                              }
                              onClick={() => handleMoveOrder(idx, 1)}
                              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2 py-1 text-[11px] font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-35"
                              title="เลื่อนลง"
                            >
                              <ArrowDown className="w-3.5 h-3.5" />
                              ลง
                            </button>
                          </div>

                          <button
                            type="button"
                            disabled={deletingId === att.id}
                            onClick={() => handleDeleteAttachment(att)}
                            className="inline-flex items-center gap-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 px-2.5 py-1 text-[11px] font-bold disabled:opacity-50"
                          >
                            {deletingId === att.id ? (
                              <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            ) : (
                              <Trash2 className="w-3.5 h-3.5" />
                            )}
                            ลบ
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </section>

      {/* Bottom Navigation to S4 Review */}
      <div className="flex items-center justify-between gap-2">
        <Link
          href={`/contracts/${contractId}/edit`}
          className="rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-xs sm:text-sm font-bold text-slate-700 hover:bg-slate-50"
        >
          ← แก้ไขข้อมูลสัญญา
        </Link>
        <Link
          href={`/contracts/${contractId}/review`}
          className="inline-flex items-center gap-1.5 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-5 py-2.5 text-xs sm:text-sm font-bold shadow-sm"
        >
          <span>ถัดไป: ตรวจสอบและส่งลงนาม (S4)</span>
          <ArrowRight className="w-4 h-4" />
        </Link>
      </div>

      {/* PDPA Consent Modal for IDENTITY_OWNERSHIP */}
      {pdpaModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-slate-900/60 p-0 sm:p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="pdpa-modal-title"
        >
          <div className="w-full sm:max-w-lg rounded-t-2xl sm:rounded-2xl bg-white shadow-xl border border-slate-200 p-5 space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <div className="w-10 h-10 rounded-xl bg-amber-100 text-amber-700 flex items-center justify-center shrink-0">
                  <ShieldAlert className="w-5 h-5" />
                </div>
                <div>
                  <h2
                    id="pdpa-modal-title"
                    className="text-base font-bold text-slate-900"
                  >
                    คำยินยอมตามกฎหมาย PDPA
                  </h2>
                  <p className="text-xs text-slate-500">
                    สำหรับเอกสารแสดงตัวตนและหลักฐานกรรมสิทธิ์ (ภาคผนวก ก)
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  setPdpaModalOpen(false);
                  pendingConsentJobsRef.current = null;
                }}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-100"
                aria-label="ปิดหน้าต่าง"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            <div className="rounded-xl bg-slate-50 border border-slate-200 p-3.5 text-xs text-slate-700 space-y-2 leading-relaxed">
              <p>
                1. ระบบจะล้างข้อมูลพิกัด GPS/EXIF และประทับ{" "}
                <strong>ลายน้ำเอียง 35°</strong> ระบุข้อความว่าใช้ประกอบสัญญาเช่าฉบับนี้เท่านั้น
              </p>
              <p>
                2. ไฟล์ทั้งหมดจัดเก็บใน <strong>Private Storage</strong> แบบปิด
                เข้าถึงได้เฉพาะคู่สัญญาผ่านลิงก์ชั่วคราวอายุ 10 นาที
              </p>
              <p>
                3. เอกสารหมวด <code>IDENTITY_OWNERSHIP</code>{" "}
                จะถูกทำลายอัตโนมัติหลังสิ้นสุดสัญญา <strong>90 วัน</strong>{" "}
                (หรือ 7 วันกรณีสัญญาถูกยกเลิก) ตาม พ.ร.บ. คุ้มครองข้อมูลส่วนบุคคล (PDPA)
              </p>
            </div>

            <label className="flex items-start gap-2.5 text-xs sm:text-sm text-slate-800 cursor-pointer">
              <input
                type="checkbox"
                checked={pdpaChecked}
                onChange={(e) => setPdpaChecked(e.target.checked)}
                className="mt-0.5 h-4 w-4 rounded border-slate-300 text-brand-700"
              />
              <span>
                ข้าพเจ้ารับทราบและยินยอมให้จัดเก็บ ประทับลายน้ำ
                และแนบเอกสารแสดงตัวตน/กรรมสิทธิ์เพื่อจัดทำสัญญาเช่าฉบับนี้ตามนโยบาย
                PDPA (เวอร์ชัน v1.0)
              </span>
            </label>

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => {
                  setPdpaModalOpen(false);
                  pendingConsentJobsRef.current = null;
                }}
                className="rounded-xl border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                ยกเลิก
              </button>
              <button
                type="button"
                disabled={!pdpaChecked || pdpaSubmitting}
                onClick={handleConfirmPdpaConsent}
                className="inline-flex items-center gap-1.5 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-4 py-2 text-xs font-bold disabled:opacity-50"
              >
                {pdpaSubmitting ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <ShieldCheck className="w-4 h-4" />
                )}
                ยืนยันความยินยอมและอัปโหลดต่อ
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
