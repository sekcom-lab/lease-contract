import imageCompression from "browser-image-compression";

export const MAX_CLIENT_LONG_EDGE_PX = 1600;
export const MAX_CLIENT_UPLOAD_MB = 2;
export const MAX_BACKEND_UPLOAD_BYTES = 10 * 1024 * 1024; // 10 MB hard ceiling

export interface PreResizeResult {
  file: File;
  originalSize: number;
  compressedSize: number;
  wasCompressed: boolean;
}

function isHeicOrHeif(file: File): boolean {
  const type = (file.type || "").toLowerCase();
  const name = (file.name || "").toLowerCase();
  return (
    type === "image/heic" ||
    type === "image/heif" ||
    name.endsWith(".heic") ||
    name.endsWith(".heif")
  );
}

/**
 * Resize & compress mobile photos client-side before sending to Render Free (512 MB RAM):
 * - Longest edge <= 1,600 px
 * - Target file size <= 2 MB (JPEG)
 * - Falls back gracefully to original file (if <= 10 MB) for formats the browser canvas cannot decode (e.g., HEIC on desktop).
 */
export async function preResizeImageForUpload(
  inputFile: File
): Promise<PreResizeResult> {
  const originalSize = inputFile.size;

  if (originalSize === 0) {
    throw new Error("ไฟล์รูปภาพว่างเปล่า กรุณาเลือกไฟล์ใหม่อีกครั้ง");
  }

  // If browser cannot natively decode HEIC/HEIF in Canvas, pass through to backend pillow-heif (if <= 10 MB)
  if (isHeicOrHeif(inputFile)) {
    if (originalSize > MAX_BACKEND_UPLOAD_BYTES) {
      throw new Error(
        "ไฟล์ HEIC มีขนาดเกิน 10 MB กรุณาแปลงเป็น JPG หรือถ่ายภาพความละเอียดมาตรฐานก่อนอัปโหลด"
      );
    }
    return {
      file: inputFile,
      originalSize,
      compressedSize: originalSize,
      wasCompressed: false,
    };
  }

  try {
    const compressedBlob = await imageCompression(inputFile, {
      maxSizeMB: MAX_CLIENT_UPLOAD_MB,
      maxWidthOrHeight: MAX_CLIENT_LONG_EDGE_PX,
      useWebWorker: true,
      fileType: "image/jpeg",
      initialQuality: 0.85,
      alwaysKeepResolution: false,
    });

    const baseName = inputFile.name.replace(/\.[^/.]+$/, "") || "photo";
    const normalizedFile = new File([compressedBlob], `${baseName}.jpg`, {
      type: "image/jpeg",
      lastModified: Date.now(),
    });

    if (normalizedFile.size > MAX_BACKEND_UPLOAD_BYTES) {
      throw new Error("ขนาดรูปภาพหลังย่อยังคงเกิน 10 MB กรุณาเลือกรูปที่มีขนาดเล็กลง");
    }

    return {
      file: normalizedFile,
      originalSize,
      compressedSize: normalizedFile.size,
      wasCompressed: true,
    };
  } catch (err) {
    // Graceful fallback if browser canvas/WebWorker fails on an uncommon image format
    if (originalSize <= MAX_BACKEND_UPLOAD_BYTES) {
      return {
        file: inputFile,
        originalSize,
        compressedSize: originalSize,
        wasCompressed: false,
      };
    }
    if (err instanceof Error && err.message.includes("10 MB")) {
      throw err;
    }
    throw new Error(
      "ไม่สามารถย่อขนาดรูปภาพได้ และไฟล์ต้นฉบับมีขนาดเกิน 10 MB กรุณาเลือกรูปที่เล็กลง"
    );
  }
}
