"use client";

import Link from "next/link";
import {
  Camera,
  CheckSquare,
  FileDown,
  FileEdit,
  Globe2,
  Lock,
  PenTool,
  QrCode,
} from "lucide-react";
import type { ContractStatus, DocumentType, LanguageMode } from "@/lib/types";
import {
  CONTRACT_STATUS_META,
  DOCUMENT_TYPE_META,
  LANGUAGE_MODE_META,
} from "@/lib/format";

interface ContractStepNavProps {
  contractId: string;
  contractNo?: string | null;
  status?: ContractStatus;
  documentType?: DocumentType;
  languageMode?: LanguageMode;
  isLocked?: boolean;
  activeStep: "edit" | "attachments" | "payment" | "review" | "sign" | "pdf";
}

export function ContractStepNav({
  contractId,
  contractNo,
  status,
  documentType = "LEASE",
  languageMode = "TH",
  isLocked,
  activeStep,
}: ContractStepNavProps) {
  const isBooking = documentType === "BOOKING";

  const steps = isBooking
    ? [
        {
          key: "edit" as const,
          label: "1. ข้อมูลใบจอง",
          href: `/contracts/${contractId}/edit`,
          icon: FileEdit,
        },
        {
          key: "payment" as const,
          label: "2. PromptPay & สลิป",
          href: `/contracts/${contractId}/payment`,
          icon: QrCode,
        },
        {
          key: "review" as const,
          label: "3. ตรวจสอบ/ส่งจอง",
          href: `/contracts/${contractId}/review`,
          icon: CheckSquare,
        },
        {
          key: "sign" as const,
          label: "4. ลงนาม OTP",
          href: `/contracts/${contractId}/sign`,
          icon: PenTool,
        },
        {
          key: "pdf" as const,
          label: "5. PDF & แปลงสัญญา",
          href: `/contracts/${contractId}/pdf`,
          icon: FileDown,
        },
      ]
    : [
        {
          key: "edit" as const,
          label: "1. ข้อมูลสัญญา",
          href: `/contracts/${contractId}/edit`,
          icon: FileEdit,
        },
        {
          key: "attachments" as const,
          label: "2. รูปแนบท้าย",
          href: `/contracts/${contractId}/attachments`,
          icon: Camera,
        },
        {
          key: "review" as const,
          label: "3. ตรวจสอบ",
          href: `/contracts/${contractId}/review`,
          icon: CheckSquare,
        },
        {
          key: "sign" as const,
          label: "4. ลงนาม OTP",
          href: `/contracts/${contractId}/sign`,
          icon: PenTool,
        },
        {
          key: "pdf" as const,
          label: "5. PDF & บันทึก",
          href: `/contracts/${contractId}/pdf`,
          icon: FileDown,
        },
      ];

  const statusMeta = status ? CONTRACT_STATUS_META[status] : null;
  const docMeta = DOCUMENT_TYPE_META[documentType];
  const langMeta = LANGUAGE_MODE_META[languageMode];

  return (
    <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-3 sm:p-4 mb-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <Link
            href="/"
            className="text-xs font-medium text-slate-500 hover:text-brand-700"
          >
            ← กลับหน้าหลัก
          </Link>
          <span className="text-slate-300">|</span>
          <span className="text-xs sm:text-sm font-bold text-slate-900 truncate">
            {contractNo || `${docMeta.shortLabel} ${contractId.slice(0, 8).toUpperCase()}`}
          </span>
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
          {isLocked && (
            <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 border border-amber-300 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">
              <Lock className="w-3 h-3" />
              ล็อกถาวร
            </span>
          )}
          {statusMeta && (
            <span
              className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${statusMeta.badgeClass}`}
            >
              {statusMeta.label}
            </span>
          )}
        </div>
      </div>

      <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar pb-0.5">
        {steps.map((step) => {
          const Icon = step.icon;
          const isActive = activeStep === step.key;
          return (
            <Link
              key={step.key}
              href={step.href}
              className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl px-3 py-1.5 text-xs font-semibold transition-colors ${
                isActive
                  ? "bg-brand-700 text-white shadow-sm"
                  : "bg-slate-100 text-slate-600 hover:bg-slate-200/80"
              }`}
            >
              <Icon className="w-3.5 h-3.5 shrink-0" />
              <span>{step.label}</span>
            </Link>
          );
        })}
      </div>
    </div>
  );
}
