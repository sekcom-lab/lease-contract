"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import {
  AlertCircle,
  AlertTriangle,
  Building2,
  CheckCircle2,
  Globe2,
  Home,
  Loader2,
  Lock,
  Plus,
  QrCode,
  Save,
  ShieldCheck,
  Trash2,
  UserPlus,
  Users,
} from "lucide-react";
import {
  ApiError,
  addContractParty,
  createContract,
  createContractPayment,
  createProperty,
  getContract,
  listProperties,
  updateContract,
} from "@/lib/api";
import {
  LANGUAGE_MODE_META,
  PARTY_ROLE_LABELS,
  PROPERTY_TYPE_LABELS,
  SIGN_STATUS_META,
  formatBaht,
} from "@/lib/format";
import type {
  ContractDetailOut,
  ContractPartyOut,
  DocumentType,
  LanguageMode,
  PartyRole,
  PropertyOut,
  PropertyType,
} from "@/lib/types";
import { ContractStepNav } from "./ContractStepNav";

interface DraftPartyRow {
  tempId: string;
  role: PartyRole;
  signing_order: number;
  signer_name: string;
  signer_name_en: string;
  signer_email: string;
  signer_phone: string;
}

interface ContractFormProps {
  mode: "create" | "edit";
  contractId?: string;
}

function getDefaultDates(): { start: string; end: string } {
  const now = new Date();
  const nextYear = new Date(now);
  nextYear.setFullYear(now.getFullYear() + 1);
  return {
    start: now.toISOString().slice(0, 10),
    end: nextYear.toISOString().slice(0, 10),
  };
}

export function ContractForm({ mode, contractId }: ContractFormProps) {
  const router = useRouter();
  const defaultDates = useMemo(() => getDefaultDates(), []);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [addingParty, setAddingParty] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [existingContract, setExistingContract] =
    useState<ContractDetailOut | null>(null);
  const [properties, setProperties] = useState<PropertyOut[]>([]);
  const [existingParties, setExistingParties] = useState<ContractPartyOut[]>(
    []
  );

  // Property selection / inline creation (Create mode)
  const [propertyMode, setPropertyMode] = useState<"new" | "existing">("new");
  const [selectedPropertyId, setSelectedPropertyId] = useState("");
  const [propertyType, setPropertyType] = useState<PropertyType>("CONDO");
  const [projectName, setProjectName] = useState("");
  const [projectNameEn, setProjectNameEn] = useState("");
  const [addressLine, setAddressLine] = useState("");
  const [addressEn, setAddressEn] = useState("");
  const [subdistrict, setSubdistrict] = useState("");
  const [district, setDistrict] = useState("");
  const [province, setProvince] = useState("กรุงเทพมหานคร");
  const [postalCode, setPostalCode] = useState("");

  // Dynamic Specs — CONDO
  const [building, setBuilding] = useState("");
  const [floor, setFloor] = useState("");
  const [unitNumber, setUnitNumber] = useState("");
  const [areaSqm, setAreaSqm] = useState("");
  const [parkingSlot, setParkingSlot] = useState("");

  // Dynamic Specs — HOUSE / TOWNHOME
  const [houseNumber, setHouseNumber] = useState("");
  const [titleDeedNo, setTitleDeedNo] = useState("");
  const [areaSqw, setAreaSqw] = useState("");

  // Document Type & Bilingual Mode
  const [documentType, setDocumentType] = useState<DocumentType>("LEASE");
  const [languageMode, setLanguageMode] = useState<LanguageMode>("TH");
  const [bookingAmount, setBookingAmount] = useState("5000");
  const [expectedLeaseSignDate, setExpectedLeaseSignDate] = useState("");
  const [bookingExpiresAt, setBookingExpiresAt] = useState("");
  const [bookingRefundPolicyTh, setBookingRefundPolicyTh] = useState("");
  const [bookingRefundPolicyEn, setBookingRefundPolicyEn] = useState("");
  const [bookingConditions, setBookingConditions] = useState("");
  const [initialPromptpayTarget, setInitialPromptpayTarget] = useState("");
  const [initialBankName, setInitialBankName] = useState("");
  const [initialAccountName, setInitialAccountName] = useState("");
  const [initialAccountNo, setInitialAccountNo] = useState("");

  // Contract Financial & OCPB
  const [isBusinessOperator, setIsBusinessOperator] = useState(true);
  const [startDate, setStartDate] = useState(defaultDates.start);
  const [endDate, setEndDate] = useState(defaultDates.end);
  const [monthlyRent, setMonthlyRent] = useState("15000");
  const [securityDeposit, setSecurityDeposit] = useState("30000");
  const [advanceRent, setAdvanceRent] = useState("15000");
  const [paymentDueDay, setPaymentDueDay] = useState("5");

  // Initial Meters & Utility Rates
  const [waterRate, setWaterRate] = useState("18 บาท/หน่วย (ตามนิติบุคคล)");
  const [electricRate, setElectricRate] = useState("ตามใบแจ้งหนี้การไฟฟ้าฯ");
  const [initialWaterMeter, setInitialWaterMeter] = useState("");
  const [initialElectricMeter, setInitialElectricMeter] = useState("");

  // Optional Bilingual Clauses (TM.30, Daily Late Fee, Short-Term Sublease Ban < 30 days)
  const [tm30Required, setTm30Required] = useState(false);
  const [lateFeeEnabled, setLateFeeEnabled] = useState(false);
  const [lateFeePerDay, setLateFeePerDay] = useState("500");
  const [noShortTermSublease, setNoShortTermSublease] = useState(true);

  // Extra Terms
  const [specialTerms, setSpecialTerms] = useState("");
  const [houseRules, setHouseRules] = useState("");

  // Parties for Create mode
  const [draftParties, setDraftParties] = useState<DraftPartyRow[]>([
    {
      tempId: "p-landlord",
      role: "LANDLORD",
      signing_order: 1,
      signer_name: "",
      signer_name_en: "",
      signer_email: "",
      signer_phone: "",
    },
    {
      tempId: "p-tenant",
      role: "TENANT",
      signing_order: 2,
      signer_name: "",
      signer_name_en: "",
      signer_email: "",
      signer_phone: "",
    },
  ]);

  // Inline Add Party form for Edit mode
  const [newPartyRole, setNewPartyRole] = useState<PartyRole>("TENANT");
  const [newPartyOrder, setNewPartyOrder] = useState("2");
  const [newPartyName, setNewPartyName] = useState("");
  const [newPartyNameEn, setNewPartyNameEn] = useState("");
  const [newPartyEmail, setNewPartyEmail] = useState("");
  const [newPartyPhone, setNewPartyPhone] = useState("");

  const isLocked = Boolean(
    existingContract?.is_locked ||
      existingContract?.status === "VOID" ||
      existingContract?.status === "ENDED"
  );

  const loadInitialData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (mode === "edit" && contractId) {
        const detail = await getContract(contractId);
        setExistingContract(detail);
        setExistingParties(detail.parties);
        setDocumentType(detail.document_type || "LEASE");
        setLanguageMode(detail.language_mode || "TH");
        if (detail.booking_amount !== null && detail.booking_amount !== undefined) {
          setBookingAmount(String(detail.booking_amount));
        }
        if (detail.booking_expires_at) {
          setBookingExpiresAt(detail.booking_expires_at.slice(0, 16));
        }
        setExpectedLeaseSignDate(
          String(detail.booking_terms?.expected_lease_sign_date || "")
        );
        setBookingRefundPolicyTh(
          String(detail.booking_terms?.refund_policy || "")
        );
        setBookingRefundPolicyEn(
          String(detail.booking_terms?.refund_policy_en || "")
        );
        setBookingConditions(String(detail.booking_terms?.special_conditions || ""));
        setIsBusinessOperator(detail.is_business_operator);
        setStartDate(detail.start_date || "");
        setEndDate(detail.end_date || "");
        setMonthlyRent(String(detail.monthly_rent));
        setSecurityDeposit(String(detail.security_deposit));
        setAdvanceRent(String(detail.advance_rent));
        setPaymentDueDay(String(detail.payment_due_day));

        const util = detail.utility_rates || {};
        setWaterRate(String(util.water_rate || ""));
        setElectricRate(String(util.electric_rate || ""));
        setInitialWaterMeter(String(util.initial_water_meter || ""));
        setInitialElectricMeter(String(util.initial_electric_meter || ""));

        const terms = detail.terms_snapshot || {};
        setSpecialTerms(String(terms.special_terms || ""));
        setHouseRules(String(terms.house_rules || ""));
        setTm30Required(Boolean(terms.tm30_required));
        if (terms.late_fee_per_day !== undefined && terms.late_fee_per_day !== null && Number(terms.late_fee_per_day) > 0) {
          setLateFeeEnabled(true);
          setLateFeePerDay(String(terms.late_fee_per_day));
        } else {
          setLateFeeEnabled(false);
        }
        setNoShortTermSublease(Boolean(terms.no_short_term_sublease));

        if (detail.property) {
          setPropertyType(detail.property.property_type);
          setProjectName(detail.property.project_name || "");
          setAddressLine(detail.property.address_line || "");
          setSubdistrict(detail.property.subdistrict || "");
          setDistrict(detail.property.district || "");
          setProvince(detail.property.province || "");
          setPostalCode(detail.property.postal_code || "");
          const specs = detail.property.property_specs || {};
          setProjectNameEn(String(specs.project_name_en || ""));
          setAddressEn(String(specs.address_en || ""));
          setBuilding(String(specs.building || ""));
          setFloor(String(specs.floor || ""));
          setUnitNumber(String(specs.unit_number || ""));
          setAreaSqm(
            specs.area_sqm !== undefined ? String(specs.area_sqm) : ""
          );
          setParkingSlot(String(specs.parking_slot || ""));
          setHouseNumber(String(specs.house_number || ""));
          setTitleDeedNo(String(specs.title_deed_no || ""));
          setAreaSqw(
            specs.area_sqw !== undefined ? String(specs.area_sqw) : ""
          );
        }

        const nextOrder =
          detail.parties.length > 0
            ? Math.max(...detail.parties.map((p) => p.signing_order)) + 1
            : 1;
        setNewPartyOrder(String(nextOrder));
      } else {
        const propRes = await listProperties();
        setProperties(propRes.items);
        if (propRes.items.length > 0) {
          setSelectedPropertyId(propRes.items[0].id);
        }
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถโหลดข้อมูลสัญญาได้ กรุณาตรวจสอบโทเค็นหรือการเชื่อมต่อ"
      );
    } finally {
      setLoading(false);
    }
  }, [mode, contractId]);

  useEffect(() => {
    if (mode === "create" && typeof window !== "undefined") {
      const sp = new URLSearchParams(window.location.search);
      const t = sp.get("type")?.toUpperCase();
      if (t === "BOOKING") {
        setDocumentType("BOOKING");
        setDraftParties((prev) =>
          prev.map((row) =>
            row.role === "TENANT"
              ? { ...row, signing_order: 1 }
              : row.role === "LANDLORD"
                ? { ...row, signing_order: 2 }
                : row
          )
        );
      }
    }
    loadInitialData();
  }, [loadInitialData, mode]);

  const handleSelectDocumentType = (nextType: DocumentType) => {
    if (mode === "edit") return;
    setDocumentType(nextType);
    if (nextType === "BOOKING") {
      setDraftParties((prev) =>
        prev.map((row) =>
          row.role === "TENANT"
            ? { ...row, signing_order: 1 }
            : row.role === "LANDLORD"
              ? { ...row, signing_order: 2 }
              : row
        )
      );
    } else {
      setDraftParties((prev) =>
        prev.map((row) =>
          row.role === "LANDLORD"
            ? { ...row, signing_order: 1 }
            : row.role === "TENANT"
              ? { ...row, signing_order: 2 }
              : row
        )
      );
    }
  };

  // Live OCPB Compliance Calculation
  const rentNum = Number(monthlyRent) || 0;
  const depositNum = Number(securityDeposit) || 0;
  const advanceNum = Number(advanceRent) || 0;
  const combinedUpfront = depositNum + advanceNum;
  const ocpbCap = rentNum * 3;
  const ocpbRatioPct =
    ocpbCap > 0
      ? Math.min(130, Math.round((combinedUpfront / ocpbCap) * 100))
      : 0;
  const ocpbExceeded =
    isBusinessOperator && rentNum > 0 && combinedUpfront > ocpbCap;
  const bookingAmountNum = Number(bookingAmount) || 0;
  const isBooking = documentType === "BOOKING";
  const leaseDatesInvalid = Boolean(
    isBooking
      ? startDate && endDate && endDate <= startDate
      : !startDate || !endDate || endDate <= startDate
  );

  const handleAddDraftParty = () => {
    const maxOrder = draftParties.reduce(
      (max, p) => Math.max(max, p.signing_order),
      0
    );
    setDraftParties((prev) => [
      ...prev,
      {
        tempId: `p-${Date.now()}`,
        role: "WITNESS",
        signing_order: maxOrder + 1,
        signer_name: "",
        signer_name_en: "",
        signer_email: "",
        signer_phone: "",
      },
    ]);
  };

  const handleUpdateDraftParty = (
    tempId: string,
    field: keyof DraftPartyRow,
    value: string | number
  ) => {
    setDraftParties((prev) =>
      prev.map((row) =>
        row.tempId === tempId ? { ...row, [field]: value } : row
      )
    );
  };

  const handleRemoveDraftParty = (tempId: string) => {
    setDraftParties((prev) => prev.filter((row) => row.tempId !== tempId));
  };

  const handleSubmitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isLocked) return;

    setError(null);
    setSuccessMsg(null);

    if (leaseDatesInvalid) {
      setError("วันสิ้นสุดสัญญาเช่าต้องมากกว่าวันเริ่มต้นสัญญา");
      return;
    }
    if (isBooking && bookingAmountNum <= 0) {
      setError("กรุณาระบุจำนวนเงินจองมากกว่า 0 บาท");
      return;
    }
    if (rentNum <= 0) {
      setError("กรุณาระบุอัตราค่าเช่ารายเดือนมากกว่า 0 บาท");
      return;
    }
    if (ocpbExceeded) {
      setError(
        `ยอดเงินประกัน + ค่าเช่าล่วงหน้า (${formatBaht(combinedUpfront)}) เกินเพดาน สคบ. 3 เท่าของค่าเช่า (${formatBaht(ocpbCap)})`
      );
      return;
    }

    const utility_rates = {
      ...(waterRate.trim() ? { water_rate: waterRate.trim() } : {}),
      ...(electricRate.trim() ? { electric_rate: electricRate.trim() } : {}),
      ...(initialWaterMeter.trim()
        ? { initial_water_meter: initialWaterMeter.trim() }
        : {}),
      ...(initialElectricMeter.trim()
        ? { initial_electric_meter: initialElectricMeter.trim() }
        : {}),
    };

    const existingDeduction =
      existingContract?.terms_snapshot?.booking_deduction ||
      existingContract?.terms_snapshot?.booking_credit;

    const terms_snapshot = {
      ...(existingDeduction
        ? {
            booking_deduction: existingDeduction,
            booking_credit: existingDeduction,
          }
        : {}),
      ...(tm30Required ? { tm30_required: true } : {}),
      ...(lateFeeEnabled && Number(lateFeePerDay) > 0
        ? { late_fee_per_day: Number(lateFeePerDay) }
        : {}),
      ...(noShortTermSublease ? { no_short_term_sublease: true } : {}),
      ...(specialTerms.trim() ? { special_terms: specialTerms.trim() } : {}),
      ...(houseRules.trim() ? { house_rules: houseRules.trim() } : {}),
    };

    const booking_terms = {
      ...(expectedLeaseSignDate.trim()
        ? { expected_lease_sign_date: expectedLeaseSignDate.trim() }
        : {}),
      ...(bookingRefundPolicyTh.trim()
        ? { refund_policy: bookingRefundPolicyTh.trim() }
        : {}),
      ...(bookingRefundPolicyEn.trim()
        ? { refund_policy_en: bookingRefundPolicyEn.trim() }
        : {}),
      ...(bookingConditions.trim()
        ? { special_conditions: bookingConditions.trim() }
        : {}),
    };

    const isoExpiresAt = bookingExpiresAt.trim()
      ? new Date(bookingExpiresAt).toISOString()
      : null;

    setSaving(true);
    try {
      if (mode === "edit" && contractId) {
        const updated = await updateContract(contractId, {
          language_mode: languageMode,
          ...(isBooking
            ? {
                booking_amount: bookingAmountNum,
                booking_expires_at: isoExpiresAt,
                booking_terms,
              }
            : {}),
          is_business_operator: isBusinessOperator,
          start_date: startDate || null,
          end_date: endDate || null,
          monthly_rent: rentNum,
          security_deposit: depositNum,
          advance_rent: advanceNum,
          payment_due_day: Number(paymentDueDay) || 5,
          utility_rates,
          terms_snapshot,
        });
        setExistingContract((prev) =>
          prev ? { ...prev, ...updated } : prev
        );
        setSuccessMsg("บันทึกการแก้ไขรายละเอียดเอกสารเรียบร้อยแล้ว");
        return;
      }

      // Create Mode: 1) Ensure property_id
      let targetPropertyId = selectedPropertyId;
      if (propertyMode === "new") {
        if (!addressLine.trim()) {
          setError("กรุณากรอกที่อยู่ทรัพย์สิน");
          setSaving(false);
          return;
        }
        const bilingualSpecs = {
          ...(projectNameEn.trim() ? { project_name_en: projectNameEn.trim() } : {}),
          ...(addressEn.trim() ? { address_en: addressEn.trim() } : {}),
        };
        const property_specs =
          propertyType === "CONDO"
            ? {
                ...bilingualSpecs,
                ...(building.trim() ? { building: building.trim() } : {}),
                ...(floor.trim() ? { floor: floor.trim() } : {}),
                ...(unitNumber.trim()
                  ? { unit_number: unitNumber.trim() }
                  : {}),
                ...(areaSqm.trim()
                  ? { area_sqm: Number(areaSqm) || areaSqm.trim() }
                  : {}),
                ...(parkingSlot.trim()
                  ? { parking_slot: parkingSlot.trim() }
                  : {}),
              }
            : {
                ...bilingualSpecs,
                ...(houseNumber.trim()
                  ? { house_number: houseNumber.trim() }
                  : {}),
                ...(titleDeedNo.trim()
                  ? { title_deed_no: titleDeedNo.trim() }
                  : {}),
                ...(areaSqw.trim()
                  ? { area_sqw: Number(areaSqw) || areaSqw.trim() }
                  : {}),
              };

        const createdProp = await createProperty({
          property_type: propertyType,
          project_name: projectName.trim() || null,
          address_line: addressLine.trim(),
          subdistrict: subdistrict.trim() || null,
          district: district.trim() || null,
          province: province.trim() || null,
          postal_code: postalCode.trim() || null,
          property_specs,
        });
        targetPropertyId = createdProp.id;
      } else if (!targetPropertyId) {
        setError("กรุณาเลือกทรัพย์สินที่มีอยู่ หรือสลับไปสร้างทรัพย์สินใหม่");
        setSaving(false);
        return;
      }

      // 2) Create Contract or Booking
      const createdContract = await createContract({
        property_id: targetPropertyId,
        document_type: documentType,
        language_mode: languageMode,
        ...(isBooking
          ? {
              booking_amount: bookingAmountNum,
              booking_expires_at: isoExpiresAt,
              booking_terms,
            }
          : {}),
        is_business_operator: isBusinessOperator,
        start_date: startDate || null,
        end_date: endDate || null,
        monthly_rent: rentNum,
        security_deposit: depositNum,
        advance_rent: advanceNum,
        payment_due_day: Number(paymentDueDay) || 5,
        utility_rates,
        terms_snapshot,
      });

      // 3) Add any filled draft parties
      const validParties = draftParties.filter(
        (p) => p.signer_name.trim() && p.signer_email.trim()
      );
      for (const p of validParties) {
        await addContractParty(createdContract.id, {
          role: p.role,
          signing_order: Number(p.signing_order) || 1,
          signer_name: p.signer_name.trim(),
          signer_name_en: p.signer_name_en.trim() || null,
          signer_email: p.signer_email.trim(),
          signer_phone: p.signer_phone.trim() || null,
        });
      }

      // 4) For BOOKING with PromptPay configured, auto-create the server-locked payment request
      if (isBooking && initialPromptpayTarget.trim()) {
        await createContractPayment(createdContract.id, {
          purpose: "BOOKING_FEE",
          amount: bookingAmountNum,
          promptpay_target: initialPromptpayTarget.trim(),
          bank_account_info: {
            ...(initialBankName.trim() ? { bank_name: initialBankName.trim() } : {}),
            ...(initialAccountName.trim() ? { account_name: initialAccountName.trim() } : {}),
            ...(initialAccountNo.trim() ? { account_no: initialAccountNo.trim() } : {}),
          },
        });
      }

      router.push(
        isBooking
          ? `/contracts/${createdContract.id}/payment`
          : `/contracts/${createdContract.id}/attachments`
      );
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถบันทึกสัญญาเช่าได้ กรุณาลองใหม่อีกครั้ง"
      );
    } finally {
      setSaving(false);
    }
  };

  const handleAddPartyInEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!contractId || isLocked) return;
    if (!newPartyName.trim() || !newPartyEmail.trim()) {
      setError("กรุณากรอกชื่อและอีเมลของคู่สัญญา");
      return;
    }

    setAddingParty(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const added = await addContractParty(contractId, {
        role: newPartyRole,
        signing_order: Number(newPartyOrder) || 1,
        signer_name: newPartyName.trim(),
        signer_name_en: newPartyNameEn.trim() || null,
        signer_email: newPartyEmail.trim(),
        signer_phone: newPartyPhone.trim() || null,
      });
      setExistingParties((prev) =>
        [...prev, added].sort((a, b) => a.signing_order - b.signing_order)
      );
      setNewPartyName("");
      setNewPartyNameEn("");
      setNewPartyEmail("");
      setNewPartyPhone("");
      setNewPartyOrder(String((Number(newPartyOrder) || 1) + 1));
      setSuccessMsg(`เพิ่มคู่สัญญา "${added.signer_name}" เรียบร้อยแล้ว`);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "ไม่สามารถเพิ่มคู่สัญญาได้ กรุณาลองใหม่"
      );
    } finally {
      setAddingParty(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-white border border-slate-200 p-10 flex flex-col items-center justify-center gap-2 text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin text-brand-700" />
        <p className="text-sm font-medium">กำลังเตรียมฟอร์มสัญญาเช่า...</p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {mode === "edit" && contractId && (
        <ContractStepNav
          contractId={contractId}
          contractNo={existingContract?.contract_no}
          status={existingContract?.status}
          documentType={existingContract?.document_type}
          languageMode={existingContract?.language_mode}
          isLocked={existingContract?.is_locked}
          activeStep="edit"
        />
      )}

      {mode === "create" && (
        <div>
          <Link
            href="/"
            className="text-xs font-medium text-slate-500 hover:text-brand-700"
          >
            ← กลับหน้ารวมสัญญา
          </Link>
          <h1 className="text-xl font-bold text-slate-900 mt-1">
            {isBooking
              ? "สร้างใบจองห้องพร้อม PromptPay QR"
              : "สร้างสัญญาเช่าฉบับใหม่"}
          </h1>
        </div>
      )}

      {isLocked && (
        <div className="rounded-2xl bg-amber-50 border border-amber-300 p-4 flex items-start gap-3 text-amber-950">
          <Lock className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
          <div className="text-xs sm:text-sm space-y-0.5">
            <p className="font-bold">
              สัญญานี้อยู่ในโหมดอ่านอย่างเดียว (CONTRACT_LOCKED)
            </p>
            <p>
              มีการลงนามแล้วหรือสัญญาสิ้นสุด/ยกเลิก
              ไม่สามารถแก้ไขเนื้อหาหรือเพิ่มคู่สัญญาได้อีก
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

      <form onSubmit={handleSubmitForm} className="space-y-4">
        {/* Section 0: Document Type (LEASE / BOOKING) & Bilingual Mode (TH / EN / TH_EN) */}
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="space-y-2">
              <p className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                <QrCode className="w-4 h-4 text-violet-700" />
                ประเภทเอกสาร (Document Type)
              </p>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  disabled={mode === "edit"}
                  onClick={() => handleSelectDocumentType("LEASE")}
                  className={`rounded-xl border p-3 text-left transition-all disabled:opacity-70 ${
                    !isBooking
                      ? "bg-brand-50 border-brand-600 text-brand-900 shadow-sm"
                      : "bg-white border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  <p className="text-xs sm:text-sm font-bold">สัญญาเช่า (LEASE)</p>
                  <p className="text-[11px] opacity-80 mt-0.5">
                    สัญญาฉบับเต็มพร้อมภาคผนวก ก–ข
                  </p>
                </button>
                <button
                  type="button"
                  disabled={mode === "edit"}
                  onClick={() => handleSelectDocumentType("BOOKING")}
                  className={`rounded-xl border p-3 text-left transition-all disabled:opacity-70 ${
                    isBooking
                      ? "bg-violet-50 border-violet-600 text-violet-900 shadow-sm"
                      : "bg-white border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  <p className="text-xs sm:text-sm font-bold">ใบจอง (BOOKING)</p>
                  <p className="text-[11px] opacity-80 mt-0.5">
                    PromptPay QR + สลิป + PDF 1–2 หน้า
                  </p>
                </button>
              </div>
            </div>

            <div className="space-y-2">
              <p className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                <Globe2 className="w-4 h-4 text-brand-700" />
                โหมดภาษาของเอกสาร PDF (Language Mode)
              </p>
              <div className="grid grid-cols-3 gap-2">
                {(["TH", "EN", "TH_EN"] as LanguageMode[]).map((lm) => {
                  const active = languageMode === lm;
                  return (
                    <button
                      key={lm}
                      type="button"
                      disabled={isLocked}
                      onClick={() => setLanguageMode(lm)}
                      className={`rounded-xl border px-2.5 py-2.5 text-center transition-all disabled:opacity-60 ${
                        active
                          ? "bg-brand-50 border-brand-600 text-brand-900 shadow-sm"
                          : "bg-white border-slate-200 text-slate-600 hover:bg-slate-50"
                      }`}
                    >
                      <p className="text-xs font-bold">
                        {LANGUAGE_MODE_META[lm].shortLabel}
                      </p>
                      <p className="text-[10px] opacity-80 truncate">
                        {lm === "TH"
                          ? "ไทย"
                          : lm === "EN"
                            ? "English"
                            : "2 ภาษา"}
                      </p>
                    </button>
                  );
                })}
              </div>
              <p className="text-[11px] text-slate-500">
                {LANGUAGE_MODE_META[languageMode].description}
              </p>
            </div>
          </div>

          {isBooking && (
            <div className="rounded-2xl bg-violet-50/70 border border-violet-200 p-4 space-y-3">
              <p className="text-xs font-bold text-violet-950">
                ข้อมูลเฉพาะใบจอง (Booking Fee &amp; PromptPay QR ล็อกยอดฝั่ง Server)
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    จำนวนเงินจอง (บาท) *
                  </label>
                  <input
                    type="number"
                    min={1}
                    step="0.01"
                    required
                    disabled={isLocked}
                    value={bookingAmount}
                    onChange={(e) => setBookingAmount(e.target.value)}
                    placeholder="เช่น 5000"
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    วันกำหนดทำสัญญาเช่า
                  </label>
                  <input
                    type="date"
                    disabled={isLocked}
                    value={expectedLeaseSignDate}
                    onChange={(e) => setExpectedLeaseSignDate(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    วันหมดอายุใบจอง
                  </label>
                  <input
                    type="datetime-local"
                    disabled={isLocked}
                    value={bookingExpiresAt}
                    onChange={(e) => setBookingExpiresAt(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
              </div>

              {mode === "create" && (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                  <div>
                    <label className="block text-xs font-semibold text-slate-700 mb-1">
                      เบอร์/เลขพร้อมเพย์รับเงินจอง
                    </label>
                    <input
                      type="text"
                      value={initialPromptpayTarget}
                      onChange={(e) => setInitialPromptpayTarget(e.target.value)}
                      placeholder="เช่น 0812345678"
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">
                      ชื่อธนาคาร
                    </label>
                    <input
                      type="text"
                      value={initialBankName}
                      onChange={(e) => setInitialBankName(e.target.value)}
                      placeholder="เช่น ธนาคารกสิกรไทย"
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">
                      ชื่อบัญชีผู้รับเงิน
                    </label>
                    <input
                      type="text"
                      value={initialAccountName}
                      onChange={(e) => setInitialAccountName(e.target.value)}
                      placeholder="เช่น นายสมชาย ใจดี"
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">
                      เลขที่บัญชีรับโอน
                    </label>
                    <input
                      type="text"
                      value={initialAccountNo}
                      onChange={(e) => setInitialAccountNo(e.target.value)}
                      placeholder="เช่น 123-4-56789-0"
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                    />
                  </div>
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    เงื่อนไขคืน / ริบเงินจอง (ภาษาไทย)
                  </label>
                  <input
                    type="text"
                    disabled={isLocked}
                    value={bookingRefundPolicyTh}
                    onChange={(e) => setBookingRefundPolicyTh(e.target.value)}
                    placeholder="เช่น คืนเงินจอง 100% หากห้องไม่พร้อมส่งมอบ / ริบเงินจองหากผู้จองยกเลิก"
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                {languageMode !== "TH" && (
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">
                      Refund / Forfeiture Policy (English)
                    </label>
                    <input
                      type="text"
                      disabled={isLocked}
                      value={bookingRefundPolicyEn}
                      onChange={(e) => setBookingRefundPolicyEn(e.target.value)}
                      placeholder="e.g. 100% refund if unit unavailable; forfeited on tenant cancellation"
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                    />
                  </div>
                )}
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  เงื่อนไขการจองเพิ่มเติม (ถ้ามี)
                </label>
                <input
                  type="text"
                  disabled={isLocked}
                  value={bookingConditions}
                  onChange={(e) => setBookingConditions(e.target.value)}
                  placeholder="เช่น นัดทำสัญญาเช่าฉบับเต็มภายใน 7 วัน และนำยอดจองมาหักวันทำสัญญา"
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                />
              </div>
            </div>
          )}
        </section>

        {/* Section 1: Dynamic Property Info */}
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
              {propertyType === "CONDO" ? (
                <Building2 className="w-5 h-5 text-brand-700" />
              ) : (
                <Home className="w-5 h-5 text-brand-700" />
              )}
              1. ข้อมูลทรัพย์สินที่ให้เช่า
            </h2>

            {mode === "create" && properties.length > 0 && (
              <div className="inline-flex rounded-xl bg-slate-100 p-1 text-xs font-semibold">
                <button
                  type="button"
                  onClick={() => setPropertyMode("new")}
                  className={`rounded-lg px-3 py-1 transition-colors ${
                    propertyMode === "new"
                      ? "bg-white text-brand-700 shadow-sm"
                      : "text-slate-600"
                  }`}
                >
                  เพิ่มทรัพย์สินใหม่
                </button>
                <button
                  type="button"
                  onClick={() => setPropertyMode("existing")}
                  className={`rounded-lg px-3 py-1 transition-colors ${
                    propertyMode === "existing"
                      ? "bg-white text-brand-700 shadow-sm"
                      : "text-slate-600"
                  }`}
                >
                  เลือกที่มีอยู่ ({properties.length})
                </button>
              </div>
            )}
          </div>

          {mode === "create" && propertyMode === "existing" ? (
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1.5">
                เลือกทรัพย์สินจากรายการของคุณ
              </label>
              <select
                value={selectedPropertyId}
                onChange={(e) => setSelectedPropertyId(e.target.value)}
                className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm focus:border-brand-600 focus:outline-none"
              >
                {properties.map((p) => (
                  <option key={p.id} value={p.id}>
                    [{PROPERTY_TYPE_LABELS[p.property_type]}]{" "}
                    {p.project_name ? `${p.project_name} — ` : ""}
                    {p.address_line}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-2">
                {(["CONDO", "HOUSE", "TOWNHOME"] as PropertyType[]).map(
                  (pt) => {
                    const active = propertyType === pt;
                    return (
                      <button
                        key={pt}
                        type="button"
                        disabled={mode === "edit"}
                        onClick={() => setPropertyType(pt)}
                        className={`rounded-xl border px-3 py-2.5 text-xs sm:text-sm font-bold transition-all ${
                          active
                            ? "bg-brand-50 border-brand-600 text-brand-800 shadow-sm"
                            : "bg-white border-slate-200 text-slate-600 hover:bg-slate-50"
                        } disabled:opacity-70`}
                      >
                        {pt === "CONDO"
                          ? "คอนโดมิเนียม"
                          : pt === "HOUSE"
                            ? "บ้านเดี่ยว"
                            : "ทาวน์โฮม"}
                      </button>
                    );
                  }
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    {propertyType === "CONDO"
                      ? "ชื่อโครงการคอนโดมิเนียม"
                      : "ชื่อหมู่บ้าน / โครงการ (ถ้ามี)"}
                  </label>
                  <input
                    type="text"
                    disabled={mode === "edit"}
                    value={projectName}
                    onChange={(e) => setProjectName(e.target.value)}
                    placeholder={
                      propertyType === "CONDO"
                        ? "เช่น The Line อโศก-รัชดา"
                        : "เช่น หมู่บ้านพฤกษาวิลล์"
                    }
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    ที่ตั้งทรัพย์สิน (ถนน / ซอย / เลขที่) *
                  </label>
                  <input
                    type="text"
                    required={mode === "create" && propertyMode === "new"}
                    disabled={mode === "edit"}
                    value={addressLine}
                    onChange={(e) => setAddressLine(e.target.value)}
                    placeholder="เช่น 99/128 ถ.พระราม 9"
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
              </div>

              {/* Bilingual English Property Name & Address (shown when EN / TH_EN selected) */}
              {languageMode !== "TH" && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-xl bg-sky-50/70 border border-sky-200 p-3.5">
                  <div>
                    <label className="block text-xs font-semibold text-sky-900 mb-1">
                      Project / Property Name (English)
                    </label>
                    <input
                      type="text"
                      disabled={mode === "edit"}
                      value={projectNameEn}
                      onChange={(e) => setProjectNameEn(e.target.value)}
                      placeholder="e.g. The Rhythm Sukhumvit 42"
                      className="w-full rounded-xl border border-sky-200 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-semibold text-sky-900 mb-1">
                      Full Property Address (English)
                    </label>
                    <input
                      type="text"
                      disabled={mode === "edit"}
                      value={addressEn}
                      onChange={(e) => setAddressEn(e.target.value)}
                      placeholder="e.g. 88/125 Sukhumvit 42 Rd, Khlong Toei, Bangkok 10110"
                      className="w-full rounded-xl border border-sky-200 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                    />
                  </div>
                </div>
              )}

              {/* Dynamic Property Specific Fields */}
              {propertyType === "CONDO" ? (
                <div className="rounded-xl bg-blue-50/60 border border-blue-100 p-3.5 space-y-3">
                  <p className="text-xs font-bold text-brand-900">
                    ข้อมูลเฉพาะคอนโดมิเนียม (CONDO)
                  </p>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        อาคาร / ตึก (building)
                      </label>
                      <input
                        type="text"
                        disabled={mode === "edit"}
                        value={building}
                        onChange={(e) => setBuilding(e.target.value)}
                        placeholder="เช่น อาคาร A"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        ชั้น (floor)
                      </label>
                      <input
                        type="text"
                        disabled={mode === "edit"}
                        value={floor}
                        onChange={(e) => setFloor(e.target.value)}
                        placeholder="เช่น 18"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        เลขที่ห้องชุด (unit_number)
                      </label>
                      <input
                        type="text"
                        disabled={mode === "edit"}
                        value={unitNumber}
                        onChange={(e) => setUnitNumber(e.target.value)}
                        placeholder="เช่น 1805"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        พื้นที่ใช้สอย (ตร.ม.)
                      </label>
                      <input
                        type="number"
                        step="0.01"
                        min="0"
                        disabled={mode === "edit"}
                        value={areaSqm}
                        onChange={(e) => setAreaSqm(e.target.value)}
                        placeholder="เช่น 34.5"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                    <div className="col-span-2">
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        สิทธิ์ / เลขที่จอดรถ (parking_slot)
                      </label>
                      <input
                        type="text"
                        disabled={mode === "edit"}
                        value={parkingSlot}
                        onChange={(e) => setParkingSlot(e.target.value)}
                        placeholder="เช่น 1 คัน ไม่ระบุช่อง (หรือช่อง B2-14)"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                  </div>
                </div>
              ) : (
                <div className="rounded-xl bg-emerald-50/60 border border-emerald-100 p-3.5 space-y-3">
                  <p className="text-xs font-bold text-emerald-950">
                    ข้อมูลเฉพาะ
                    {propertyType === "HOUSE" ? "บ้านเดี่ยว" : "ทาวน์โฮม"} (
                    {propertyType})
                  </p>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        บ้านเลขที่ (house_number)
                      </label>
                      <input
                        type="text"
                        disabled={mode === "edit"}
                        value={houseNumber}
                        onChange={(e) => setHouseNumber(e.target.value)}
                        placeholder="เช่น 88/19"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        เลขที่โฉนดที่ดิน (title_deed_no)
                      </label>
                      <input
                        type="text"
                        disabled={mode === "edit"}
                        value={titleDeedNo}
                        onChange={(e) => setTitleDeedNo(e.target.value)}
                        placeholder="เช่น โฉนดเลขที่ 123456"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700 mb-1">
                        ขนาดที่ดิน (ตร.ว.)
                      </label>
                      <input
                        type="number"
                        step="0.1"
                        min="0"
                        disabled={mode === "edit"}
                        value={areaSqw}
                        onChange={(e) => setAreaSqw(e.target.value)}
                        placeholder="เช่น 52.5"
                        className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                      />
                    </div>
                  </div>
                </div>
              )}

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    แขวง / ตำบล
                  </label>
                  <input
                    type="text"
                    disabled={mode === "edit"}
                    value={subdistrict}
                    onChange={(e) => setSubdistrict(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    เขต / อำเภอ
                  </label>
                  <input
                    type="text"
                    disabled={mode === "edit"}
                    value={district}
                    onChange={(e) => setDistrict(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    จังหวัด
                  </label>
                  <input
                    type="text"
                    disabled={mode === "edit"}
                    value={province}
                    onChange={(e) => setProvince(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    รหัสไปรษณีย์
                  </label>
                  <input
                    type="text"
                    maxLength={10}
                    disabled={mode === "edit"}
                    value={postalCode}
                    onChange={(e) => setPostalCode(e.target.value)}
                    placeholder="10310"
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
                  />
                </div>
              </div>
            </div>
          )}
        </section>

        {/* Section 2: Lease Terms & Live OCPB Compliance Bar */}
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
          <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-brand-700" />
            2. ระยะเวลาเช่า ค่าเช่า และเกณฑ์คุ้มครอง สคบ.
          </h2>

          <label className="flex items-start gap-3 rounded-xl bg-slate-50 border border-slate-200 p-3.5 cursor-pointer">
            <input
              type="checkbox"
              disabled={isLocked}
              checked={isBusinessOperator}
              onChange={(e) => setIsBusinessOperator(e.target.checked)}
              className="mt-1 h-4 w-4 rounded border-slate-300 text-brand-700 focus:ring-brand-600"
            />
            <div className="text-xs sm:text-sm">
              <p className="font-bold text-slate-900">
                เปิดโหมดผู้ประกอบธุรกิจตามประกาศ สคบ. (ให้เช่าตั้งแต่ 5 หน่วยขึ้นไป)
              </p>
              <p className="text-slate-600 text-xs mt-0.5">
                บังคับเพดานตามกฎหมาย: เงินประกัน + ค่าเช่าล่วงหน้า ต้องไม่เกิน{" "}
                <strong>3 เท่าของค่าเช่ารายเดือน</strong>
              </p>
            </div>
          </label>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                {isBooking
                  ? "วันที่คาดว่าจะเข้าอยู่ (ไม่บังคับ)"
                  : "วันเริ่มต้นสัญญา *"}
              </label>
              <input
                type="date"
                required={!isBooking}
                disabled={isLocked}
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                {isBooking
                  ? "วันสิ้นสุดสัญญาโดยประมาณ (ไม่บังคับ)"
                  : "วันสิ้นสุดสัญญา *"}
              </label>
              <input
                type="date"
                required={!isBooking}
                disabled={isLocked}
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
                className={`w-full rounded-xl border px-3 py-2 text-sm disabled:bg-slate-100 ${
                  leaseDatesInvalid
                    ? "border-rose-400 bg-rose-50"
                    : "border-slate-300"
                }`}
              />
              {leaseDatesInvalid && (
                <p className="text-[11px] text-rose-600 mt-1">
                  วันสิ้นสุดต้องมากกว่าวันเริ่มต้น
                </p>
              )}
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                กำหนดชำระทุกวันที่ (1–31)
              </label>
              <input
                type="number"
                min={1}
                max={31}
                required
                disabled={isLocked}
                value={paymentDueDay}
                onChange={(e) => setPaymentDueDay(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                ค่าเช่ารายเดือน (บาท) *
              </label>
              <input
                type="number"
                min={1}
                step="0.01"
                required
                disabled={isLocked}
                value={monthlyRent}
                onChange={(e) => setMonthlyRent(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                เงินประกันความเสียหาย (บาท)
              </label>
              <input
                type="number"
                min={0}
                step="0.01"
                required
                disabled={isLocked}
                value={securityDeposit}
                onChange={(e) => setSecurityDeposit(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                ค่าเช่าล่วงหน้า (บาท)
              </label>
              <input
                type="number"
                min={0}
                step="0.01"
                required
                disabled={isLocked}
                value={advanceRent}
                onChange={(e) => setAdvanceRent(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
          </div>

          {/* Booking Deposit Deduction Banner (when LEASE converted from BOOKING) */}
          {!isBooking &&
            (existingContract?.terms_snapshot?.booking_deduction ||
              existingContract?.terms_snapshot?.booking_credit) && (() => {
              const credit =
                existingContract.terms_snapshot.booking_deduction ||
                existingContract.terms_snapshot.booking_credit!;
              const bookingRef =
                credit.source_booking_code || credit.source_booking_no || "-";
              const creditAmt = Number(credit.verified_booking_amount || credit.booking_amount || 0);
              const liveNet = Math.max(0, combinedUpfront - creditAmt);
              return (
                <div className="rounded-2xl bg-violet-50 border border-violet-200 p-4 space-y-2">
                  <p className="text-xs sm:text-sm font-bold text-violet-950">
                    หักเงินจองที่ชำระแล้วตามใบจองเลขที่ {bookingRef}
                  </p>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
                    <div className="rounded-xl bg-white border border-violet-100 p-2.5">
                      <p className="text-slate-500">ยอดรวมวันทำสัญญา (ประกัน+ล่วงหน้า)</p>
                      <p className="font-bold text-slate-900 mt-0.5">
                        {formatBaht(combinedUpfront)}
                      </p>
                    </div>
                    <div className="rounded-xl bg-white border border-violet-100 p-2.5">
                      <p className="text-emerald-700">หักเงินจอง (VERIFIED)</p>
                      <p className="font-bold text-emerald-700 mt-0.5">
                        -{formatBaht(creditAmt)}
                      </p>
                    </div>
                    <div className="rounded-xl bg-white border border-violet-200 p-2.5">
                      <p className="text-violet-800">คงเหลือชำระวันเข้าอยู่สุทธิ</p>
                      <p className="font-extrabold text-violet-950 mt-0.5">
                        {formatBaht(liveNet)}
                      </p>
                    </div>
                  </div>
                </div>
              );
            })()}

          {/* Live OCPB Compliance Bar */}
          <div
            className={`rounded-2xl border p-4 space-y-2.5 transition-colors ${
              ocpbExceeded
                ? "bg-rose-50 border-rose-300 text-rose-950"
                : isBusinessOperator
                  ? "bg-emerald-50/70 border-emerald-200 text-emerald-950"
                  : "bg-slate-50 border-slate-200 text-slate-800"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs sm:text-sm">
              <span className="font-bold flex items-center gap-1.5">
                {ocpbExceeded ? (
                  <AlertTriangle className="w-4 h-4 text-rose-600" />
                ) : (
                  <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                )}
                Live OCPB Compliance Bar (เพดาน 3 เดือน)
              </span>
              <span className="font-mono font-bold">
                {formatBaht(combinedUpfront)} / {formatBaht(ocpbCap)}
              </span>
            </div>

            <div className="h-3 w-full rounded-full bg-white/80 overflow-hidden border border-black/5">
              <div
                className={`h-full rounded-full transition-all duration-300 ${
                  ocpbExceeded
                    ? "bg-rose-600"
                    : ocpbRatioPct >= 90
                      ? "bg-amber-500"
                      : "bg-emerald-600"
                }`}
                style={{ width: `${Math.min(100, ocpbRatioPct)}%` }}
              />
            </div>

            <p className="text-xs leading-relaxed">
              {ocpbExceeded ? (
                <>
                  <strong>
                    เกินเพดาน สคบ. {formatBaht(combinedUpfront - ocpbCap)}!
                  </strong>{" "}
                  ผู้ประกอบธุรกิจไม่สามารถเรียกเก็บเงินประกันรวมค่าเช่าล่วงหน้าเกิน 3
                  เท่า กรุณาปรับลดยอดก่อนบันทึก
                </>
              ) : isBusinessOperator ? (
                <>
                  ผ่านเกณฑ์ประกาศ สคบ. ({ocpbRatioPct}% ของเพดาน 3 เดือน • คงเหลือเพดาน{" "}
                  {formatBaht(Math.max(0, ocpbCap - combinedUpfront))})
                </>
              ) : (
                <>
                  ปิดโหมด สคบ. (ผู้ให้เช่าบุคคลธรรมดาไม่ถึง 5 หน่วย) — ยอดรวมวันทำสัญญา{" "}
                  {formatBaht(combinedUpfront)} ({ocpbRatioPct}% ของ 3 เดือน)
                </>
              )}
            </p>
          </div>
        </section>

        {/* Section 3: Initial Water/Electric Meters & Utility Rates */}
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
          <h2 className="text-base font-bold text-slate-900">
            3. เลขมิเตอร์น้ำ–ไฟตั้งต้น และข้อตกลงเพิ่มเติม
          </h2>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                เลขมิเตอร์น้ำประปาตั้งต้น (วันเข้าอยู่)
              </label>
              <input
                type="text"
                disabled={isLocked}
                value={initialWaterMeter}
                onChange={(e) => setInitialWaterMeter(e.target.value)}
                placeholder="เช่น 00428.5 หน่วย"
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                เลขมิเตอร์ไฟฟ้าตั้งต้น (วันเข้าอยู่)
              </label>
              <input
                type="text"
                disabled={isLocked}
                value={initialElectricMeter}
                onChange={(e) => setInitialElectricMeter(e.target.value)}
                placeholder="เช่น 12940 หน่วย"
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                อัตราค่าน้ำประปา
              </label>
              <input
                type="text"
                disabled={isLocked}
                value={waterRate}
                onChange={(e) => setWaterRate(e.target.value)}
                placeholder="เช่น 18 บาท/หน่วย"
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                อัตราค่าไฟฟ้า
              </label>
              <input
                type="text"
                disabled={isLocked}
                value={electricRate}
                onChange={(e) => setElectricRate(e.target.value)}
                placeholder="เช่น ตามใบแจ้งหนี้การไฟฟ้าฯ"
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
          </div>

          {/* Optional Bilingual Standard Clauses for LEASE (TM.30, Late Fee, Short-Term Sublease Ban) */}
          {!isBooking && (
            <div className="rounded-xl bg-slate-50 border border-slate-200 p-3.5 space-y-2.5">
              <p className="text-xs font-bold text-slate-800">
                ข้อเสริมมาตรฐาน 2 ภาษา (แทรกอัตโนมัติใน PDF)
              </p>
              <label className="flex items-start gap-2.5 text-xs text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  disabled={isLocked}
                  checked={tm30Required}
                  onChange={(e) => setTm30Required(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-300 text-brand-700"
                />
                <span>
                  <strong>แจ้งที่พักคนต่างด้าว ตม.30 (TM.30):</strong>{" "}
                  ผู้เช่าต่างชาติต้องส่งสำเนาหนังสือเดินทางภายใน 24 ชม. เพื่อแจ้ง ตม.30
                </span>
              </label>

              <div className="flex flex-wrap items-center gap-2.5 text-xs text-slate-700">
                <label className="inline-flex items-center gap-2.5 cursor-pointer">
                  <input
                    type="checkbox"
                    disabled={isLocked}
                    checked={lateFeeEnabled}
                    onChange={(e) => setLateFeeEnabled(e.target.checked)}
                    className="h-4 w-4 rounded border-slate-300 text-brand-700"
                  />
                  <span>
                    <strong>ค่าปรับชำระค่าเช่าล่าช้ารายวัน (Daily Late Fee):</strong>
                  </span>
                </label>
                {lateFeeEnabled && (
                  <div className="inline-flex items-center gap-1.5">
                    <input
                      type="number"
                      min={1}
                      step="1"
                      disabled={isLocked}
                      value={lateFeePerDay}
                      onChange={(e) => setLateFeePerDay(e.target.value)}
                      className="w-24 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-bold"
                    />
                    <span>บาท/วัน</span>
                  </div>
                )}
              </div>

              <label className="flex items-start gap-2.5 text-xs text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  disabled={isLocked}
                  checked={noShortTermSublease}
                  onChange={(e) => setNoShortTermSublease(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-300 text-brand-700"
                />
                <span>
                  <strong>ข้อห้ามเช่าช่วงระยะสั้นต่ำกว่า 30 วัน (No Airbnb):</strong>{" "}
                  ห้ามปล่อยเช่ารายวันหรือผ่านแพลตฟอร์มที่พักระยะสั้นโดยเด็ดขาด
                </span>
              </label>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                ข้อตกลงเพิ่มเติม (Special Terms)
              </label>
              <textarea
                rows={2}
                disabled={isLocked}
                value={specialTerms}
                onChange={(e) => setSpecialTerms(e.target.value)}
                placeholder="เช่น ห้ามเลี้ยงสัตว์และสูบบุหรี่ภายในห้องชุด"
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                ระเบียบการอยู่อาศัย (House Rules)
              </label>
              <textarea
                rows={2}
                disabled={isLocked}
                value={houseRules}
                onChange={(e) => setHouseRules(e.target.value)}
                placeholder="เช่น ปฏิบัติตามข้อบังคับนิติบุคคลอาคารชุด"
                className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100"
              />
            </div>
          </div>
        </section>

        {/* Section 4: Parties (Create mode inline batch) */}
        {mode === "create" && (
          <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
                  <Users className="w-5 h-5 text-brand-700" />
                  4. คู่สัญญาและลำดับการลงนาม (signing_order)
                </h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  ต้องมีอย่างน้อย ผู้ให้เช่า (LANDLORD) และ ผู้เช่า (TENANT)
                  ก่อนส่งลงนาม
                </p>
              </div>
              <button
                type="button"
                onClick={handleAddDraftParty}
                className="inline-flex items-center gap-1 rounded-xl bg-slate-100 hover:bg-slate-200 px-3 py-2 text-xs font-bold text-slate-700"
              >
                <Plus className="w-3.5 h-3.5" />
                เพิ่มผู้ลงนาม
              </button>
            </div>

            <div className="space-y-3">
              {draftParties.map((party, index) => (
                <div
                  key={party.tempId}
                  className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-3"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-bold text-brand-900">
                      คู่สัญญาที่ {index + 1}
                    </span>
                    {draftParties.length > 1 && (
                      <button
                        type="button"
                        onClick={() => handleRemoveDraftParty(party.tempId)}
                        className="text-rose-600 hover:text-rose-800 p-1"
                        aria-label="ลบคู่สัญญาแถวนี้"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-12 gap-2.5">
                    <div className="sm:col-span-3">
                      <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                        บทบาท
                      </label>
                      <select
                        value={party.role}
                        onChange={(e) =>
                          handleUpdateDraftParty(
                            party.tempId,
                            "role",
                            e.target.value as PartyRole
                          )
                        }
                        className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                      >
                        {(
                          [
                            "LANDLORD",
                            "TENANT",
                            "WITNESS",
                            "AGENT",
                          ] as PartyRole[]
                        ).map((role) => (
                          <option key={role} value={role}>
                            {PARTY_ROLE_LABELS[role]}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="sm:col-span-2">
                      <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                        ลำดับเซ็น
                      </label>
                      <input
                        type="number"
                        min={1}
                        max={20}
                        value={party.signing_order}
                        onChange={(e) =>
                          handleUpdateDraftParty(
                            party.tempId,
                            "signing_order",
                            Number(e.target.value) || 1
                          )
                        }
                        className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                      />
                    </div>
                    <div className="sm:col-span-3">
                      <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                        ชื่อ–นามสกุล
                      </label>
                      <input
                        type="text"
                        value={party.signer_name}
                        onChange={(e) =>
                          handleUpdateDraftParty(
                            party.tempId,
                            "signer_name",
                            e.target.value
                          )
                        }
                        placeholder="นายสมชาย ใจดี"
                        className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                      />
                    </div>
                    <div className="sm:col-span-4">
                      <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                        อีเมล (สำหรับรับรหัส OTP)
                      </label>
                      <input
                        type="email"
                        value={party.signer_email}
                        onChange={(e) =>
                          handleUpdateDraftParty(
                            party.tempId,
                            "signer_email",
                            e.target.value
                          )
                        }
                        placeholder="signer@example.com"
                        className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                      />
                    </div>
                    {languageMode !== "TH" && (
                      <div className="sm:col-span-6">
                        <label className="block text-[11px] font-semibold text-sky-800 mb-1">
                          Full Name (English — optional)
                        </label>
                        <input
                          type="text"
                          value={party.signer_name_en}
                          onChange={(e) =>
                            handleUpdateDraftParty(
                              party.tempId,
                              "signer_name_en",
                              e.target.value
                            )
                          }
                          placeholder="e.g. Mr. Somchai Jaidee"
                          className="w-full rounded-xl border border-sky-200 bg-white px-2.5 py-2 text-xs sm:text-sm"
                        />
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Submit Bar */}
        {!isLocked && (
          <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-end gap-2.5">
            {mode === "edit" && contractId && (
              <Link
                href={
                  isBooking
                    ? `/contracts/${contractId}/payment`
                    : `/contracts/${contractId}/attachments`
                }
                className="inline-flex items-center justify-center rounded-xl border border-slate-300 bg-white px-4 py-3 text-sm font-bold text-slate-700 hover:bg-slate-50"
              >
                {isBooking
                  ? "ถัดไป: PromptPay QR & สลิป →"
                  : "ถัดไป: จัดการรูปภาพแนบ →"}
              </Link>
            )}
            <button
              type="submit"
              disabled={saving || ocpbExceeded || leaseDatesInvalid}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-brand-700 hover:bg-brand-800 text-white px-5 py-3 text-sm font-bold shadow-sm disabled:opacity-50 transition-colors"
            >
              {saving ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Save className="w-4 h-4" />
              )}
              <span>
                {mode === "create"
                  ? isBooking
                    ? "สร้างใบจองและไปหน้า PromptPay QR"
                    : "บันทึกและไปอัปโหลดรูปแนบท้าย (S3)"
                  : isBooking
                    ? "บันทึกการแก้ไขใบจอง"
                    : "บันทึกการแก้ไขสัญญา"}
              </span>
            </button>
          </div>
        )}
      </form>

      {/* Edit Mode: Parties Management Card */}
      {mode === "edit" && contractId && (
        <section className="rounded-2xl bg-white border border-slate-200 shadow-sm p-4 sm:p-5 space-y-4">
          <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
            <Users className="w-5 h-5 text-brand-700" />
            รายชื่อคู่สัญญาและลำดับการลงนาม ({existingParties.length} คน)
          </h2>

          {existingParties.length === 0 ? (
            <p className="text-xs text-slate-500">
              ยังไม่มีคู่สัญญา กรุณาเพิ่มอย่างน้อย ผู้ให้เช่า และ ผู้เช่า ด้านล่าง
            </p>
          ) : (
            <div className="space-y-2">
              {existingParties.map((p) => {
                const sm = SIGN_STATUS_META[p.sign_status];
                return (
                  <div
                    key={p.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs sm:text-sm"
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <span className="w-7 h-7 rounded-full bg-brand-700 text-white text-xs font-bold flex items-center justify-center shrink-0">
                        {p.signing_order}
                      </span>
                      <div className="min-w-0">
                        <p className="font-bold text-slate-900 truncate">
                          {p.signer_name}{" "}
                          <span className="font-medium text-slate-500">
                            ({PARTY_ROLE_LABELS[p.role]})
                          </span>
                        </p>
                        <p className="text-xs text-slate-500 truncate">
                          {p.signer_email}
                          {p.signer_phone ? ` • ${p.signer_phone}` : ""}
                        </p>
                      </div>
                    </div>
                    <span
                      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${sm.badgeClass}`}
                    >
                      {sm.label}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {!isLocked && (
            <form
              onSubmit={handleAddPartyInEdit}
              className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-3"
            >
              <p className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                <UserPlus className="w-4 h-4 text-brand-700" />
                เพิ่มคู่สัญญาใหม่
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-12 gap-2.5">
                <div className="sm:col-span-3">
                  <select
                    value={newPartyRole}
                    onChange={(e) =>
                      setNewPartyRole(e.target.value as PartyRole)
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                  >
                    {(
                      ["LANDLORD", "TENANT", "WITNESS", "AGENT"] as PartyRole[]
                    ).map((r) => (
                      <option key={r} value={r}>
                        {PARTY_ROLE_LABELS[r]}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="sm:col-span-2">
                  <input
                    type="number"
                    min={1}
                    max={20}
                    value={newPartyOrder}
                    onChange={(e) => setNewPartyOrder(e.target.value)}
                    placeholder="ลำดับ"
                    className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                  />
                </div>
                <div className="sm:col-span-3">
                  <input
                    type="text"
                    required
                    value={newPartyName}
                    onChange={(e) => setNewPartyName(e.target.value)}
                    placeholder="ชื่อ–นามสกุล *"
                    className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                  />
                </div>
                <div className="sm:col-span-4">
                  <input
                    type="email"
                    required
                    value={newPartyEmail}
                    onChange={(e) => setNewPartyEmail(e.target.value)}
                    placeholder="อีเมลรับ OTP *"
                    className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                  />
                </div>
              </div>
              <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-2">
                <div className="flex flex-col sm:flex-row gap-2">
                  {languageMode !== "TH" && (
                    <input
                      type="text"
                      value={newPartyNameEn}
                      onChange={(e) => setNewPartyNameEn(e.target.value)}
                      placeholder="Full Name (English)"
                      className="sm:w-56 rounded-xl border border-sky-200 bg-white px-2.5 py-2 text-xs sm:text-sm"
                    />
                  )}
                  <input
                    type="tel"
                    value={newPartyPhone}
                    onChange={(e) => setNewPartyPhone(e.target.value)}
                    placeholder="เบอร์โทรศัพท์ (ไม่บังคับ)"
                    className="sm:w-56 rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs sm:text-sm"
                  />
                </div>
                <button
                  type="submit"
                  disabled={addingParty}
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white px-4 py-2 text-xs font-bold disabled:opacity-50"
                >
                  {addingParty ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Plus className="w-3.5 h-3.5" />
                  )}
                  เพิ่มคู่สัญญา
                </button>
              </div>
            </form>
          )}
        </section>
      )}
    </div>
  );
}
