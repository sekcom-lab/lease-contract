"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Check, Eraser, Maximize2, PenTool, X } from "lucide-react";

interface SignaturePadProps {
  value: string | null;
  onChange: (pngDataUrl: string | null) => void;
  disabled?: boolean;
}

interface Point {
  x: number;
  y: number;
}

function drawOnCanvas(
  canvas: HTMLCanvasElement,
  strokes: Point[][]
): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);

  // Transparent background (no fillRect!) so PNG export has transparent alpha
  ctx.strokeStyle = "#0f172a";
  ctx.lineWidth = Math.max(2.6, canvas.width * 0.0042);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  for (const stroke of strokes) {
    if (stroke.length === 0) continue;
    ctx.beginPath();
    if (stroke.length === 1) {
      ctx.arc(stroke[0].x, stroke[0].y, ctx.lineWidth / 2, 0, Math.PI * 2);
      ctx.fillStyle = "#0f172a";
      ctx.fill();
      continue;
    }
    ctx.moveTo(stroke[0].x, stroke[0].y);
    for (let i = 1; i < stroke.length - 1; i++) {
      const midX = (stroke[i].x + stroke[i + 1].x) / 2;
      const midY = (stroke[i].y + stroke[i + 1].y) / 2;
      ctx.quadraticCurveTo(stroke[i].x, stroke[i].y, midX, midY);
    }
    const last = stroke[stroke.length - 1];
    ctx.lineTo(last.x, last.y);
    ctx.stroke();
  }
}

interface RawPadProps {
  heightClass: string;
  initialDataUrl: string | null;
  onExport: (pngDataUrl: string | null) => void;
  disabled?: boolean;
}

function InteractiveCanvas({
  heightClass,
  initialDataUrl,
  onExport,
  disabled = false,
}: RawPadProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const strokesRef = useRef<Point[][]>([]);
  const isDrawingRef = useRef(false);
  const [hasStroke, setHasStroke] = useState(Boolean(initialDataUrl));

  // Set crisp backing resolution
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(300, Math.round(rect.width * dpr));
    const height = Math.max(160, Math.round(rect.height * dpr));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    if (initialDataUrl && strokesRef.current.length === 0) {
      const img = new Image();
      img.onload = () => {
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        const scale = Math.min(
          canvas.width / img.width,
          canvas.height / img.height
        );
        const dw = img.width * scale;
        const dh = img.height * scale;
        ctx.drawImage(
          img,
          (canvas.width - dw) / 2,
          (canvas.height - dh) / 2,
          dw,
          dh
        );
      };
      img.src = initialDataUrl;
    } else if (strokesRef.current.length > 0) {
      drawOnCanvas(canvas, strokesRef.current);
    }
  }, [initialDataUrl]);

  const getRelativePoint = (
    e: React.PointerEvent<HTMLCanvasElement>
  ): Point => {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;
    return {
      x: (e.clientX - rect.left) * scaleX,
      y: (e.clientY - rect.top) * scaleY,
    };
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (disabled) return;
    e.preventDefault();
    const canvas = canvasRef.current;
    if (!canvas) return;
    canvas.setPointerCapture(e.pointerId);
    isDrawingRef.current = true;
    const pt = getRelativePoint(e);
    strokesRef.current.push([pt]);
    drawOnCanvas(canvas, strokesRef.current);
    setHasStroke(true);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!isDrawingRef.current || disabled) return;
    e.preventDefault();
    const canvas = canvasRef.current;
    if (!canvas) return;
    const currentStroke = strokesRef.current[strokesRef.current.length - 1];
    if (!currentStroke) return;
    currentStroke.push(getRelativePoint(e));
    drawOnCanvas(canvas, strokesRef.current);
  };

  const finishStroke = useCallback(() => {
    if (!isDrawingRef.current) return;
    isDrawingRef.current = false;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const pngDataUrl = canvas.toDataURL("image/png");
    onExport(pngDataUrl);
  }, [onExport]);

  const handleClear = () => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    strokesRef.current = [];
    const ctx = canvas.getContext("2d");
    ctx?.clearRect(0, 0, canvas.width, canvas.height);
    setHasStroke(false);
    onExport(null);
  };

  return (
    <div className="space-y-2">
      <div className="relative rounded-2xl border-2 border-dashed border-slate-300 bg-white overflow-hidden">
        {/* Guide line */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-6 bottom-8 border-b border-slate-200"
        />
        {!hasStroke && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-slate-400 gap-1">
            <PenTool className="w-5 h-5" />
            <span className="text-xs">ใช้นิ้วหรือเมาส์เซ็นชื่อในกรอบนี้</span>
          </div>
        )}
        <canvas
          ref={canvasRef}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={finishStroke}
          onPointerCancel={finishStroke}
          className={`w-full ${heightClass} touch-canvas block cursor-crosshair`}
        />
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-slate-500">
          บันทึกเป็นไฟล์ PNG พื้นหลังโปร่งใสอัตโนมัติ
        </span>
        <button
          type="button"
          onClick={handleClear}
          disabled={disabled || !hasStroke}
          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
        >
          <Eraser className="w-3.5 h-3.5" />
          ล้างลายเซ็น
        </button>
      </div>
    </div>
  );
}

export function SignaturePad({
  value,
  onChange,
  disabled = false,
}: SignaturePadProps) {
  const [fullscreenOpen, setFullscreenOpen] = useState(false);
  const [modalDraft, setModalDraft] = useState<string | null>(value);

  const openFullscreen = () => {
    setModalDraft(value);
    setFullscreenOpen(true);
  };

  const confirmFullscreen = () => {
    onChange(modalDraft);
    setFullscreenOpen(false);
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <label className="text-sm font-bold text-slate-800">
          ลายมือชื่ออิเล็กทรอนิกส์ (วาดด้วยนิ้วหรือเมาส์)
        </label>
        <button
          type="button"
          onClick={openFullscreen}
          disabled={disabled}
          className="inline-flex items-center gap-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-700 disabled:opacity-40"
        >
          <Maximize2 className="w-3.5 h-3.5" />
          เต็มจอแนวนอน
        </button>
      </div>

      <InteractiveCanvas
        key={fullscreenOpen ? "inline-paused" : `inline-${value ? "filled" : "empty"}`}
        heightClass="h-44 sm:h-52"
        initialDataUrl={value}
        onExport={onChange}
        disabled={disabled}
      />

      {/* Landscape / Fullscreen Modal for effortless mobile finger signing */}
      {fullscreenOpen && (
        <div
          className="fixed inset-0 z-50 bg-slate-900/90 flex flex-col justify-between p-3 sm:p-6"
          role="dialog"
          aria-modal="true"
          aria-label="หน้าต่างวาดลายเซ็นเต็มจอ"
        >
          <div className="flex items-center justify-between text-white pb-2">
            <div>
              <h3 className="text-sm sm:text-base font-bold">
                วาดลายเซ็นเต็มจอ (แนะนำให้หมุนมือถือเป็นแนวนอน)
              </h3>
              <p className="text-xs text-slate-300">
                ลายเซ็นจะถูกบันทึกเป็นภาพ PNG พื้นหลังโปร่งใสสำหรับฝังในเอกสาร PDF
              </p>
            </div>
            <button
              type="button"
              onClick={() => setFullscreenOpen(false)}
              className="rounded-lg bg-white/10 p-2 hover:bg-white/20"
              aria-label="ปิดเต็มจอ"
            >
              <X className="w-5 h-5" />
            </button>
          </div>

          <div className="flex-1 flex flex-col justify-center bg-white rounded-2xl p-3 sm:p-4">
            <InteractiveCanvas
              key="fullscreen-pad"
              heightClass="h-[58vh] min-h-[240px]"
              initialDataUrl={modalDraft}
              onExport={setModalDraft}
              disabled={disabled}
            />
          </div>

          <div className="flex items-center justify-end gap-2 pt-3">
            <button
              type="button"
              onClick={() => setFullscreenOpen(false)}
              className="rounded-xl bg-white/15 px-4 py-2.5 text-xs font-semibold text-white hover:bg-white/25"
            >
              ยกเลิก
            </button>
            <button
              type="button"
              onClick={confirmFullscreen}
              className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-5 py-2.5 text-xs font-bold text-white hover:bg-emerald-500"
            >
              <Check className="w-4 h-4" />
              ใช้ลายเซ็นนี้
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
