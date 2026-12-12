"""Synchronous in-memory image validation, sanitization, resizing, and Thai watermarking.

Memory & security guardrails (MASTER_RULES.md & SPEC.md):
- Zero disk temp files for uploads (all processing happens in RAM via BytesIO).
- Max 10 MB upload size; verified via python-magic (with HEIC/HEIF ftyp fallback).
- Decompression bomb guard: Image.MAX_IMAGE_PIXELS = 45_000_000.
- Strips ALL EXIF/GPS metadata, converts ICC profiles to sRGB, flattens alpha onto white,
  resizes longest side to <= 1,600 px, and closes all Pillow Image objects immediately.
- Applies Thai Sarabun watermark with ImageFont.Layout.RAQM in 3 modes:
  1. IDENTITY_OWNERSHIP: diagonal 35° tiled watermark across full image (JPEG quality 85%).
  2. CHECKIN_CONDITION / INVENTORY: bottom-right translucent black bar with Thai datetime
     (Asia/Bangkok) and contract code (JPEG quality 82%).
  3. PAYMENT_SLIP: bottom-right translucent dark-blue bar with booking slip evidence text,
     contract code & Thai datetime (JPEG quality 85% to preserve slip ref/QR clarity).
"""

from __future__ import annotations

import io
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import magic
import pillow_heif
from PIL import (
    Image,
    ImageCms,
    ImageDraw,
    ImageFont,
    ImageOps,
    UnidentifiedImageError,
    features,
)

from app.config import DEFAULT_SARABUN_FONT, get_settings
from app.errors import ImageValidationError

logger = logging.getLogger(__name__)

# Register HEIC/HEIF opener and enforce decompression-bomb pixel ceiling
pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 45_000_000

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10,485,760 bytes (10 MB)
MAX_LONG_EDGE_PX = 1600
IDENTITY_JPEG_QUALITY = 85
CONDITION_JPEG_QUALITY = 82
PAYMENT_SLIP_JPEG_QUALITY = 85
IDENTITY_WATERMARK_ANGLE_DEG = 35

ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/heic",
        "image/heif",
        "image/heic-sequence",
        "image/heif-sequence",
    }
)

HEIF_FTYP_BRANDS: frozenset[bytes] = frozenset(
    {
        b"heic",
        b"heix",
        b"hevc",
        b"hevx",
        b"heim",
        b"heis",
        b"hevm",
        b"hevs",
        b"mif1",
        b"msf1",
    }
)

EXIF_DATETIME_ORIGINAL_TAG = 36867
EXIF_DATETIME_TAG = 306

ImageCategory = Literal[
    "IDENTITY_OWNERSHIP",
    "CHECKIN_CONDITION",
    "INVENTORY",
    "PAYMENT_SLIP",
]


@dataclass(frozen=True, slots=True)
class ProcessedImageResult:
    """Result returned after in-memory image sanitization and watermarking."""

    data: bytes
    mime_type: str
    file_size_bytes: int
    width: int
    height: int
    has_watermark: bool
    source_mime_type: str
    captured_at: datetime | None


def _get_bangkok_tz() -> timezone | ZoneInfo:
    try:
        return ZoneInfo("Asia/Bangkok")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7))


def _detect_heif_ftyp(header: bytes) -> str | None:
    """Fallback ISO BMFF `ftyp` header detection for HEIC/HEIF containers."""
    if len(header) < 12 or header[4:8] != b"ftyp":
        return None
    major_brand = header[8:12].lower()
    if major_brand in HEIF_FTYP_BRANDS:
        return "image/heic" if major_brand.startswith(b"hei") or major_brand.startswith(b"hev") else "image/heif"

    # Scan compatible brands (4-byte chunks starting at offset 16)
    limit = min(len(header), 64)
    for offset in range(16, limit - 3, 4):
        brand = header[offset : offset + 4].lower()
        if brand in HEIF_FTYP_BRANDS:
            return "image/heic" if brand.startswith(b"hei") or brand.startswith(b"hev") else "image/heif"
    return None


def validate_magic_bytes(data: bytes, *, max_bytes: int = MAX_UPLOAD_BYTES) -> str:
    """Validate upload byte size (<= 10 MB) and true MIME type via python-magic.

    Includes an ISO BMFF `ftyp` fallback for HEIC/HEIF images that libmagic may
    misclassify as `application/octet-stream` or `video/quicktime`.
    """
    if not data:
        raise ImageValidationError(
            "Uploaded file is empty.",
            error_code="EMPTY_FILE",
            status_code=422,
        )

    if len(data) > max_bytes:
        raise ImageValidationError(
            f"File size ({len(data)} bytes) exceeds the maximum allowed limit of {max_bytes // (1024 * 1024)} MB.",
            error_code="FILE_TOO_LARGE",
            status_code=413,
        )

    header = data[:8192]
    detected_mime = (magic.from_buffer(header, mime=True) or "").strip().lower()

    if detected_mime in ALLOWED_MIME_TYPES:
        return detected_mime

    # Fallback: check ISO BMFF ftyp header for HEIC/HEIF
    heif_mime = _detect_heif_ftyp(header)
    if heif_mime is not None:
        return heif_mime

    raise ImageValidationError(
        f"Unsupported file type '{detected_mime or 'unknown'}'. Allowed formats: JPEG, PNG, WebP, HEIC/HEIF.",
        error_code="UNSUPPORTED_IMAGE_TYPE",
        status_code=422,
    )


def _extract_exif_captured_at(img: Image.Image) -> datetime | None:
    """Safely read EXIF capture timestamp before stripping metadata."""
    try:
        exif = img.getexif()
        if not exif:
            return None
        raw_dt = exif.get(EXIF_DATETIME_ORIGINAL_TAG) or exif.get(EXIF_DATETIME_TAG)
        if not raw_dt or not isinstance(raw_dt, str):
            return None
        parsed = datetime.strptime(raw_dt.strip(), "%Y:%m:%d %H:%M:%S")
        return parsed.replace(tzinfo=_get_bangkok_tz())
    except Exception:
        return None


def _convert_icc_to_srgb(img: Image.Image) -> Image.Image:
    """Convert embedded ICC color profile to sRGB if present, closing intermediates."""
    icc_bytes = img.info.get("icc_profile")
    if not icc_bytes:
        return img

    try:
        src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_bytes))
        dst_profile = ImageCms.createProfile("sRGB")

        if img.mode in {"RGBA", "LA"}:
            rgba = img if img.mode == "RGBA" else img.convert("RGBA")
            alpha = rgba.getchannel("A")
            rgb = rgba.convert("RGB")
            converted_rgb = ImageCms.profileToProfile(
                rgb,
                src_profile,
                dst_profile,
                outputMode="RGB",
            )
            converted_rgba = converted_rgb.convert("RGBA")
            converted_rgba.putalpha(alpha)
            rgb.close()
            converted_rgb.close()
            if rgba is not img:
                rgba.close()
            img.close()
            return converted_rgba

        working = img
        if working.mode not in {"RGB", "CMYK", "L"}:
            working = img.convert("RGB")
        converted = ImageCms.profileToProfile(
            working,
            src_profile,
            dst_profile,
            outputMode="RGB",
        )
        if working is not img:
            working.close()
        img.close()
        return converted
    except Exception as exc:
        logger.warning("ICC profile conversion skipped due to error: %s", exc)
        return img


def _flatten_to_rgb_white(img: Image.Image) -> Image.Image:
    """Flatten transparent pixels (PNG/WebP alpha) onto a solid white RGB canvas."""
    has_alpha = img.mode in {"RGBA", "LA", "PA"} or (
        img.mode == "P" and "transparency" in img.info
    )
    if has_alpha:
        rgba = img if img.mode == "RGBA" else img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        if rgba is not img:
            rgba.close()
        img.close()
        return background

    if img.mode != "RGB":
        rgb = img.convert("RGB")
        img.close()
        return rgb

    # Create a clean pixel copy with zero inherited metadata / info dict
    clean = Image.new("RGB", img.size)
    clean.paste(img)
    img.close()
    return clean


def _resolve_watermark_font_path() -> str:
    """Resolve Sarabun font path, requiring the container path in production."""
    settings = get_settings()
    candidates = [
        Path(settings.watermark_font_path),
        Path(DEFAULT_SARABUN_FONT),
    ]

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    if settings.is_production:
        raise RuntimeError(
            f"Required Thai watermark font not found at '{DEFAULT_SARABUN_FONT}'."
        )

    # Local non-production development fallbacks (e.g. Windows/macOS dev hosts)
    dev_fallbacks = [
        Path("C:/Windows/Fonts/LeelawUI.ttf"),
        Path("C:/Windows/Fonts/tahoma.ttf"),
        Path("/System/Library/Fonts/Supplemental/Thonburi.ttc"),
    ]
    for fallback in dev_fallbacks:
        if fallback.is_file():
            logger.warning(
                "Sarabun font not found at '%s'; using non-production fallback '%s'.",
                DEFAULT_SARABUN_FONT,
                fallback,
            )
            return str(fallback)

    raise RuntimeError(
        f"Thai watermark font not found at '{DEFAULT_SARABUN_FONT}' and no local fallback is available."
    )


def _load_watermark_font(font_size: int) -> ImageFont.FreeTypeFont:
    """Load Sarabun-Regular.ttf with ImageFont.Layout.RAQM for accurate Thai shaping."""
    font_path = _resolve_watermark_font_path()
    settings = get_settings()
    raqm_available = bool(features.check("raqm"))

    if raqm_available or settings.is_production:
        return ImageFont.truetype(
            font_path,
            size=font_size,
            layout_engine=ImageFont.Layout.RAQM,
        )

    logger.warning(
        "Pillow RAQM layout engine is unavailable on this non-production host; "
        "falling back to basic layout engine."
    )
    return ImageFont.truetype(font_path, size=font_size)


def _apply_identity_watermark(img: Image.Image, *, contract_code: str) -> Image.Image:
    """Stamp tiled 35-degree diagonal Thai purpose watermark across the entire image."""
    watermark_text = (
        f"ใช้สำหรับทำสัญญาเช่าเลขที่ {contract_code} เท่านั้น ห้ามนำไปใช้เพื่อการอื่น"
    )
    width, height = img.size
    font_size = max(16, min(34, int(max(width, height) * 0.025)))
    font = _load_watermark_font(font_size)

    # Measure single watermark string
    measure_img = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    try:
        measure_draw = ImageDraw.Draw(measure_img)
        bbox = measure_draw.textbbox((0, 0), watermark_text, font=font)
        text_w = max(1, int(bbox[2] - bbox[0]))
        text_h = max(1, int(bbox[3] - bbox[1]))
    finally:
        measure_img.close()

    # Build oversized canvas so rotation by 35 degrees completely covers all corners
    diag = int(math.ceil(math.hypot(width, height))) + max(text_w, text_h) * 2
    overlay = Image.new("RGBA", (diag, diag), (0, 0, 0, 0))
    rotated: Image.Image | None = None
    cropped: Image.Image | None = None
    base_rgba: Image.Image | None = None
    composited: Image.Image | None = None

    try:
        draw = ImageDraw.Draw(overlay)
        step_x = text_w + max(60, int(font_size * 3.0))
        step_y = text_h + max(75, int(font_size * 3.5))

        row_index = 0
        y = -step_y
        while y < diag + step_y:
            x_offset = (step_x // 2) if (row_index % 2 == 1) else 0
            x = -step_x + x_offset
            while x < diag + step_x:
                # Subtle light halo + crimson-slate text ensures legibility on light & dark scans
                draw.text(
                    (x + 1, y + 1),
                    watermark_text,
                    font=font,
                    fill=(255, 255, 255, 85),
                )
                draw.text(
                    (x, y),
                    watermark_text,
                    font=font,
                    fill=(175, 20, 20, 105),
                )
                x += step_x
            y += step_y
            row_index += 1

        rotated = overlay.rotate(
            IDENTITY_WATERMARK_ANGLE_DEG,
            resample=Image.Resampling.BICUBIC,
            expand=False,
        )
        left = (diag - width) // 2
        top = (diag - height) // 2
        cropped = rotated.crop((left, top, left + width, top + height))

        base_rgba = img.convert("RGBA")
        composited = Image.alpha_composite(base_rgba, cropped)
        result_rgb = composited.convert("RGB")
        return result_rgb
    finally:
        overlay.close()
        if rotated is not None:
            rotated.close()
        if cropped is not None:
            cropped.close()
        if base_rgba is not None:
            base_rgba.close()
        if composited is not None:
            composited.close()


def _format_thai_timestamp(dt: datetime) -> str:
    """Format timestamp in Asia/Bangkok timezone with Buddhist Era year."""
    bkk = dt.astimezone(_get_bangkok_tz())
    buddhist_year = bkk.year + 543
    return f"{bkk.day:02d}/{bkk.month:02d}/{buddhist_year} {bkk.hour:02d}:{bkk.minute:02d} น. (ICT)"


def _apply_bottom_right_bar_watermark(
    img: Image.Image,
    *,
    stamp_text: str,
    bar_fill: tuple[int, int, int, int],
    text_fill: tuple[int, int, int, int] = (255, 255, 255, 245),
) -> Image.Image:
    """Stamp a translucent rounded bar with Thai text at the bottom-right corner."""
    width, height = img.size
    font_size = max(14, min(28, int(max(width, height) * 0.022)))
    font = _load_watermark_font(font_size)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    base_rgba: Image.Image | None = None
    composited: Image.Image | None = None

    try:
        draw = ImageDraw.Draw(overlay)
        bbox = draw.textbbox((0, 0), stamp_text, font=font)
        text_w = int(bbox[2] - bbox[0])
        text_h = int(bbox[3] - bbox[1])

        # Shrink font slightly if image is very narrow so text stays inside bounds
        while text_w > int(width * 0.90) and font_size > 11:
            font_size -= 2
            font = _load_watermark_font(font_size)
            bbox = draw.textbbox((0, 0), stamp_text, font=font)
            text_w = int(bbox[2] - bbox[0])
            text_h = int(bbox[3] - bbox[1])

        pad_x = max(10, int(font_size * 0.7))
        pad_y = max(6, int(font_size * 0.45))
        margin = max(10, int(min(width, height) * 0.02))

        box_w = min(width - margin, text_w + pad_x * 2)
        box_h = text_h + pad_y * 2
        x2 = width - margin
        y2 = height - margin
        x1 = max(0, x2 - box_w)
        y1 = max(0, y2 - box_h)

        draw.rounded_rectangle(
            [(x1, y1), (x2, y2)],
            radius=max(4, int(font_size * 0.25)),
            fill=bar_fill,
        )
        text_x = x1 + pad_x - int(bbox[0])
        text_y = y1 + pad_y - int(bbox[1])
        draw.text(
            (text_x, text_y),
            stamp_text,
            font=font,
            fill=text_fill,
        )

        base_rgba = img.convert("RGBA")
        composited = Image.alpha_composite(base_rgba, overlay)
        result_rgb = composited.convert("RGB")
        return result_rgb
    finally:
        overlay.close()
        if base_rgba is not None:
            base_rgba.close()
        if composited is not None:
            composited.close()


def _apply_timestamp_bar_watermark(
    img: Image.Image,
    *,
    contract_code: str,
    timestamp: datetime,
) -> Image.Image:
    """Stamp translucent black bar with Thai date-time & contract code at bottom-right."""
    stamp_text = f"{_format_thai_timestamp(timestamp)} | สัญญา {contract_code}"
    return _apply_bottom_right_bar_watermark(
        img,
        stamp_text=stamp_text,
        bar_fill=(0, 0, 0, 170),
    )


def _apply_payment_slip_watermark(
    img: Image.Image,
    *,
    contract_code: str,
    timestamp: datetime,
) -> Image.Image:
    """Stamp translucent dark-blue booking evidence bar at bottom-right of a payment slip."""
    stamp_text = f"หลักฐานการโอนเงินจอง {contract_code} | {_format_thai_timestamp(timestamp)}"
    return _apply_bottom_right_bar_watermark(
        img,
        stamp_text=stamp_text,
        bar_fill=(15, 35, 95, 185),
        text_fill=(255, 255, 255, 248),
    )


def process_image(
    raw_bytes: bytes,
    *,
    category: ImageCategory,
    contract_code: str,
    now: datetime | None = None,
    max_upload_bytes: int = MAX_UPLOAD_BYTES,
) -> ProcessedImageResult:
    """Validate, sanitize, resize, watermark, and encode an image purely in memory."""
    source_mime = validate_magic_bytes(raw_bytes, max_bytes=max_upload_bytes)
    timestamp = now or datetime.now(_get_bangkok_tz())

    img: Image.Image | None = None
    watermarked: Image.Image | None = None
    try:
        try:
            with io.BytesIO(raw_bytes) as buf:
                opened = Image.open(buf)
                opened.load()
                img = opened
        except Image.DecompressionBombError as exc:
            raise ImageValidationError(
                "Image resolution exceeds the safe limit (45 megapixels).",
                error_code="IMAGE_TOO_LARGE_DIMENSIONS",
                status_code=422,
            ) from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ImageValidationError(
                "Unable to decode uploaded image file.",
                error_code="CORRUPT_IMAGE",
                status_code=422,
            ) from exc

        captured_at = _extract_exif_captured_at(img)

        # 1. Auto-orient according to EXIF orientation tag
        transposed = ImageOps.exif_transpose(img)
        if transposed is not img:
            img.close()
            img = transposed

        # 2. Convert ICC color profile to sRGB
        img = _convert_icc_to_srgb(img)

        # 3. Flatten transparent backgrounds (PNG/WebP) onto solid white & strip metadata
        img = _flatten_to_rgb_white(img)

        # 4. Resize longest side to <= 1,600 px while maintaining aspect ratio
        if max(img.width, img.height) > MAX_LONG_EDGE_PX:
            img.thumbnail((MAX_LONG_EDGE_PX, MAX_LONG_EDGE_PX), Image.Resampling.LANCZOS)

        # 5. Apply category-specific Thai watermark (3 modes)
        if category == "IDENTITY_OWNERSHIP":
            watermarked = _apply_identity_watermark(img, contract_code=contract_code)
            jpeg_quality = IDENTITY_JPEG_QUALITY
        elif category in {"CHECKIN_CONDITION", "INVENTORY"}:
            watermarked = _apply_timestamp_bar_watermark(
                img,
                contract_code=contract_code,
                timestamp=timestamp,
            )
            jpeg_quality = CONDITION_JPEG_QUALITY
        elif category == "PAYMENT_SLIP":
            watermarked = _apply_payment_slip_watermark(
                img,
                contract_code=contract_code,
                timestamp=timestamp,
            )
            jpeg_quality = PAYMENT_SLIP_JPEG_QUALITY
        else:
            raise ImageValidationError(
                f"Unknown attachment category '{category}'.",
                error_code="INVALID_CATEGORY",
                status_code=422,
            )

        width, height = watermarked.size

        # 6. Encode to clean JPEG without EXIF/GPS/ICC metadata
        out_buf = io.BytesIO()
        try:
            watermarked.save(
                out_buf,
                format="JPEG",
                quality=jpeg_quality,
                optimize=True,
                progressive=True,
            )
            jpeg_bytes = out_buf.getvalue()
        finally:
            out_buf.close()

        return ProcessedImageResult(
            data=jpeg_bytes,
            mime_type="image/jpeg",
            file_size_bytes=len(jpeg_bytes),
            width=width,
            height=height,
            has_watermark=True,
            source_mime_type=source_mime,
            captured_at=captured_at,
        )
    finally:
        if watermarked is not None:
            watermarked.close()
        if img is not None:
            img.close()


def process_payment_slip(
    raw_bytes: bytes,
    *,
    contract_code: str,
    now: datetime | None = None,
    max_upload_bytes: int = MAX_UPLOAD_BYTES,
) -> ProcessedImageResult:
    """Validate, sanitize (strip EXIF/GPS, flatten alpha, resize <= 1600px), and stamp
    a translucent dark-blue Thai booking evidence bar (JPEG 85%) on a transfer slip.
    """
    return process_image(
        raw_bytes,
        category="PAYMENT_SLIP",
        contract_code=contract_code,
        now=now,
        max_upload_bytes=max_upload_bytes,
    )
