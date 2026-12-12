"use client";

import React, { useEffect, useState } from "react";
import { ImageOff, Loader2, ShieldAlert } from "lucide-react";
import {
  getCachedAttachmentSignedUrl,
  refreshExpiredSignedUrlOnce,
  resetSignedUrlRetry,
} from "@/lib/api";
import { formatThaiDateTime } from "@/lib/format";

interface SignedAttachmentImageProps {
  contractId: string;
  attachmentId: string;
  isPurged: boolean;
  purgedAt?: string | null;
  initialUrl?: string | null;
  alt: string;
  className?: string;
}

/**
 * Renders a private storage attachment via Memory-Only Signed URL.
 * - If `isPurged === true`: shows a clear PDPA purged compliance notice card.
 * - If `<img onError>` fires (e.g., 10-minute signed URL expired): automatically refreshes
 *   from backend ONCE via `refreshExpiredSignedUrlOnce` (never stores URL in localStorage).
 */
export function SignedAttachmentImage({
  contractId,
  attachmentId,
  isPurged,
  purgedAt,
  initialUrl,
  alt,
  className = "w-full h-44 object-contain bg-slate-100",
}: SignedAttachmentImageProps) {
  const cached = getCachedAttachmentSignedUrl(contractId, attachmentId);
  const [src, setSrc] = useState<string | null>(
    initialUrl ?? cached?.url ?? null
  );
  const [retrying, setRetrying] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const nextUrl =
      initialUrl ?? getCachedAttachmentSignedUrl(contractId, attachmentId)?.url ?? null;
    setSrc(nextUrl);
    setFailed(false);
  }, [contractId, attachmentId, initialUrl]);

  if (isPurged) {
    return (
      <div className="w-full h-44 rounded-xl bg-amber-50 border border-amber-200 p-4 flex flex-col items-center justify-center text-center gap-1.5">
        <ShieldAlert className="w-7 h-7 text-amber-600" />
        <p className="text-xs font-bold text-amber-900">
          ลบไฟล์เอกสารแล้วตามนโยบาย PDPA
        </p>
        <p className="text-[11px] text-amber-800 leading-relaxed max-w-[240px]">
          เอกสารแสดงตัวตนถูกทำลายอัตโนมัติหลังครบกำหนดเก็บรักษาเพื่อคุ้มครองข้อมูลส่วนบุคคล
        </p>
        {purgedAt && (
          <p className="text-[10px] text-amber-700 font-medium">
            ลบเมื่อ {formatThaiDateTime(purgedAt)}
          </p>
        )}
      </div>
    );
  }

  const handleImageError = async () => {
    if (retrying || failed) return;
    setRetrying(true);
    try {
      const refreshed = await refreshExpiredSignedUrlOnce(
        contractId,
        attachmentId
      );
      if (refreshed) {
        setSrc(refreshed);
      } else {
        setFailed(true);
      }
    } catch {
      setFailed(true);
    } finally {
      setRetrying(false);
    }
  };

  if (retrying) {
    return (
      <div className="w-full h-44 rounded-xl bg-slate-100 flex flex-col items-center justify-center gap-1.5 text-slate-500">
        <Loader2 className="w-5 h-5 animate-spin" />
        <span className="text-[11px]">กำลังรีเฟรชลิงก์รูปภาพ...</span>
      </div>
    );
  }

  if (!src || failed) {
    return (
      <div className="w-full h-44 rounded-xl bg-slate-100 border border-dashed border-slate-300 flex flex-col items-center justify-center gap-1.5 text-slate-500 px-3 text-center">
        <ImageOff className="w-6 h-6 text-slate-400" />
        <span className="text-[11px]">
          {failed ? "ไม่สามารถโหลดรูปภาพได้ (ลิงก์อาจหมดอายุ)" : "กำลังเตรียมรูปภาพ..."}
        </span>
      </div>
    );
  }

  return (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      referrerPolicy="no-referrer"
      onLoad={() => resetSignedUrlRetry(contractId, attachmentId)}
      onError={handleImageError}
      className={className}
    />
  );
}
