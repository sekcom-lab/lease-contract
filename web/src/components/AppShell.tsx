"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  CheckCircle2,
  FilePlus2,
  FileText,
  KeyRound,
  Loader2,
  LogOut,
  RefreshCw,
  ShieldCheck,
  WifiOff,
  X,
} from "lucide-react";
import {
  checkApiHealth,
  decodeAuthPrincipal,
  getApiBaseUrl,
  getAuthToken,
  setAuthToken,
  subscribeAuthChange,
  subscribeColdStartState,
  type ColdStartState,
} from "@/lib/api";
import type { DecodedJwtPrincipal } from "@/lib/types";

interface AppShellProps {
  children: React.ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  const pathname = usePathname();
  const [coldStart, setColdStart] = useState<ColdStartState>({
    isWaking: false,
    isOffline: false,
    lastHealthyAt: null,
    message: null,
  });
  const [principal, setPrincipal] = useState<DecodedJwtPrincipal | null>(null);
  const [hasToken, setHasToken] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [tokenError, setTokenError] = useState<string | null>(null);
  const [wakingManually, setWakingManually] = useState(false);

  const syncAuthState = useCallback(() => {
    const token = getAuthToken();
    setHasToken(Boolean(token));
    setPrincipal(decodeAuthPrincipal(token));
  }, []);

  // Pick up ?token= or ?signer_token= automatically (for Guest Signer links)
  useEffect(() => {
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      const urlToken = params.get("signer_token") || params.get("token");
      if (urlToken && urlToken.trim()) {
        setAuthToken(urlToken.trim());
        // Strip token from browser address bar to avoid leaking in history/screenshots
        params.delete("signer_token");
        params.delete("token");
        const nextQuery = params.toString();
        const cleanUrl = `${window.location.pathname}${nextQuery ? `?${nextQuery}` : ""}${window.location.hash}`;
        window.history.replaceState({}, "", cleanUrl);
      }
    }
    syncAuthState();
    const unsubAuth = subscribeAuthChange(syncAuthState);
    const unsubCold = subscribeColdStartState(setColdStart);
    return () => {
      unsubAuth();
      unsubCold();
    };
  }, [syncAuthState]);

  // Background polite health ping on initial app open to wake Render Free early
  useEffect(() => {
    let active = true;
    checkApiHealth().catch(() => {
      if (!active) return;
    });
    return () => {
      active = false;
    };
  }, []);

  const handleManualWake = async () => {
    setWakingManually(true);
    try {
      await checkApiHealth();
    } catch {
      // Banner state already updated by api.ts
    } finally {
      setWakingManually(false);
    }
  };

  const handleSaveToken = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = tokenInput.trim().replace(/^Bearer\s+/i, "");
    if (!trimmed) {
      setTokenError("กรุณาวาง JWT Token หรือ Guest Signer Token");
      return;
    }
    if (trimmed.split(".").length < 3) {
      setTokenError("รูปแบบโทเค็นไม่ถูกต้อง (JWT ต้องประกอบด้วย 3 ส่วนคั่นด้วยจุด)");
      return;
    }
    setTokenError(null);
    setAuthToken(trimmed);
    setTokenInput("");
    setAuthModalOpen(false);
  };

  const handleClearToken = () => {
    setAuthToken(null);
    setTokenInput("");
    setTokenError(null);
    setAuthModalOpen(false);
  };

  const isDashboard = pathname === "/";
  const isNewContract = pathname === "/contracts/new";

  return (
    <div className="min-h-screen flex flex-col">
      {/* Top Header */}
      <header className="sticky top-0 z-30 bg-[#1e3a5f] text-white shadow-sm">
        <div className="max-w-5xl mx-auto px-4 h-14 flex items-center justify-between gap-3">
          <Link
            href="/"
            className="flex items-center gap-2.5 min-w-0 hover:opacity-95 transition-opacity"
          >
            <div className="w-8 h-8 rounded-lg bg-white/15 border border-white/20 flex items-center justify-center shrink-0">
              <ShieldCheck className="w-5 h-5 text-emerald-300" />
            </div>
            <div className="min-w-0">
              <p className="text-sm sm:text-base font-bold leading-tight truncate">
                สัญญาเช่าดิจิทัล
              </p>
              <p className="text-[11px] text-blue-200 leading-tight hidden sm:block truncate">
                Lease Contract &amp; E-Signature PWA
              </p>
            </div>
          </Link>

          <div className="flex items-center gap-2 shrink-0">
            <Link
              href="/contracts/new"
              className="hidden sm:inline-flex items-center gap-1.5 rounded-lg bg-white/15 hover:bg-white/25 px-3 py-1.5 text-xs font-semibold transition-colors"
            >
              <FilePlus2 className="w-4 h-4" />
              สร้างสัญญาใหม่
            </Link>

            <button
              type="button"
              onClick={() => {
                setTokenError(null);
                setAuthModalOpen(true);
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium border transition-colors ${
                hasToken
                  ? "bg-emerald-500/20 border-emerald-300/40 text-emerald-100 hover:bg-emerald-500/30"
                  : "bg-amber-400/20 border-amber-300/50 text-amber-100 hover:bg-amber-400/30"
              }`}
              title="ตั้งค่าโทเค็นยืนยันตัวตน (JWT / Guest Signer Token)"
            >
              <KeyRound className="w-3.5 h-3.5 shrink-0" />
              <span className="max-w-[110px] sm:max-w-[160px] truncate">
                {hasToken
                  ? principal?.tokenType === "guest_signer"
                    ? "ผู้ลงนามชั่วคราว"
                    : principal?.email || "เชื่อมต่อแล้ว"
                  : "ใส่โทเค็นเข้าใช้งาน"}
              </span>
            </button>
          </div>
        </div>
      </header>

      {/* Polite Render Free Cold Start / Offline Banner */}
      {(coldStart.isWaking || coldStart.isOffline) && (
        <div
          role="status"
          className={`border-b px-4 py-2.5 text-xs sm:text-sm ${
            coldStart.isWaking
              ? "bg-amber-50 border-amber-200 text-amber-900"
              : "bg-slate-100 border-slate-200 text-slate-800"
          }`}
        >
          <div className="max-w-5xl mx-auto flex flex-col sm:flex-row sm:items-center justify-between gap-2">
            <div className="flex items-start sm:items-center gap-2">
              {coldStart.isWaking ? (
                <Loader2 className="w-4 h-4 animate-spin text-amber-600 shrink-0 mt-0.5 sm:mt-0" />
              ) : (
                <WifiOff className="w-4 h-4 text-slate-600 shrink-0 mt-0.5 sm:mt-0" />
              )}
              <span>
                {coldStart.message ||
                  "เซิร์ฟเวอร์กำลังตื่นจากโหมดประหยัดพลังงาน (Render Free Cold Start) กรุณารอสักครู่..."}
              </span>
            </div>
            {coldStart.isOffline && (
              <button
                type="button"
                onClick={handleManualWake}
                disabled={wakingManually}
                className="self-start sm:self-auto inline-flex items-center gap-1.5 rounded-md bg-white border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                <RefreshCw
                  className={`w-3.5 h-3.5 ${wakingManually ? "animate-spin" : ""}`}
                />
                ปลุกเซิร์ฟเวอร์อีกครั้ง
              </button>
            )}
          </div>
        </div>
      )}

      {/* Main Content */}
      <main className="flex-1 w-full max-w-5xl mx-auto px-4 pt-4 pb-24 sm:pb-10">
        {children}
      </main>

      {/* Mobile Bottom Navigation */}
      <nav
        aria-label="เมนูหลักมือถือ"
        className="sm:hidden fixed bottom-0 inset-x-0 z-30 bg-white/95 backdrop-blur border-t border-slate-200"
        style={{ paddingBottom: "env(safe-area-inset-bottom)" }}
      >
        <div className="grid grid-cols-3 h-14">
          <Link
            href="/"
            className={`flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium ${
              isDashboard ? "text-brand-700" : "text-slate-500"
            }`}
          >
            <FileText className="w-5 h-5" />
            <span>สัญญาทั้งหมด</span>
          </Link>
          <Link
            href="/contracts/new"
            className={`flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium ${
              isNewContract ? "text-brand-700" : "text-slate-500"
            }`}
          >
            <FilePlus2 className="w-5 h-5" />
            <span>สร้างสัญญา</span>
          </Link>
          <button
            type="button"
            onClick={() => {
              setTokenError(null);
              setAuthModalOpen(true);
            }}
            className={`flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium ${
              hasToken ? "text-emerald-700" : "text-amber-700"
            }`}
          >
            <KeyRound className="w-5 h-5" />
            <span>{hasToken ? "บัญชีผู้ใช้" : "ใส่โทเค็น"}</span>
          </button>
        </div>
      </nav>

      {/* Auth / JWT Session Modal */}
      {authModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-slate-900/50 p-0 sm:p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="auth-modal-title"
        >
          <div className="w-full sm:max-w-lg rounded-t-2xl sm:rounded-2xl bg-white shadow-xl border border-slate-200 p-5 space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2
                  id="auth-modal-title"
                  className="text-base font-bold text-slate-900"
                >
                  ตั้งค่าการยืนยันตัวตน (JWT / Guest Signer Token)
                </h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  เชื่อมต่อ API: <code className="text-slate-700">{getApiBaseUrl()}</code>
                </p>
              </div>
              <button
                type="button"
                onClick={() => setAuthModalOpen(false)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                aria-label="ปิดหน้าต่าง"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {hasToken && principal && (
              <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 text-xs text-emerald-900 space-y-1">
                <div className="flex items-center gap-1.5 font-semibold">
                  <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                  <span>
                    สถานะปัจจุบัน:{" "}
                    {principal.tokenType === "guest_signer"
                      ? "Guest Signer Scoped Token"
                      : "User JWT"}
                  </span>
                </div>
                {principal.email && <p>อีเมล: {principal.email}</p>}
                {principal.userId && (
                  <p className="font-mono text-[11px] truncate">
                    User ID: {principal.userId}
                  </p>
                )}
                {principal.contractId && (
                  <p className="font-mono text-[11px] truncate">
                    Scoped Contract: {principal.contractId}
                  </p>
                )}
              </div>
            )}

            <form onSubmit={handleSaveToken} className="space-y-3">
              <div>
                <label
                  htmlFor="jwt-token-input"
                  className="block text-xs font-semibold text-slate-700 mb-1"
                >
                  วาง Bearer JWT Token หรือ Guest Signer Token
                </label>
                <textarea
                  id="jwt-token-input"
                  rows={3}
                  value={tokenInput}
                  onChange={(e) => setTokenInput(e.target.value)}
                  placeholder="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs font-mono focus:border-brand-600 focus:outline-none focus:ring-2 focus:ring-brand-500/20"
                />
                {tokenError && (
                  <p className="text-xs text-rose-600 mt-1">{tokenError}</p>
                )}
                <p className="text-[11px] text-slate-500 mt-1.5">
                  * ระบบเก็บโทเค็นเฉพาะเซสชันปัจจุบัน (`sessionStorage`) และเก็บลิงก์รูปภาพ
                  Signed URL ไว้ในหน่วยความจำชั่วคราว (Memory-Only) เท่านั้น ไม่บันทึกลง
                  localStorage
                </p>
              </div>

              <div className="flex items-center justify-between gap-2 pt-1">
                {hasToken ? (
                  <button
                    type="button"
                    onClick={handleClearToken}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-100"
                  >
                    <LogOut className="w-4 h-4" />
                    ล้างโทเค็น
                  </button>
                ) : (
                  <span />
                )}

                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setAuthModalOpen(false)}
                    className="rounded-xl border border-slate-200 px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                  >
                    ยกเลิก
                  </button>
                  <button
                    type="submit"
                    className="rounded-xl bg-brand-700 px-4 py-2 text-xs font-semibold text-white hover:bg-brand-800"
                  >
                    บันทึกและใช้งาน
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
