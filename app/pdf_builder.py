"""Low-RAM Thai Lease Contract PDF Engine (fpdf2 + uharfbuzz + PyMuPDF).

Designed strictly for Render Free (512 MB RAM):
- Uses fpdf2 + uharfbuzz (Sarabun-Regular.ttf / Sarabun-Bold.ttf) with mandatory
  `set_text_shaping(use_shaping_engine=True)` for accurate Thai vowel & tone mark placement.
- Uses PyMuPDF (`pymupdf`) for metadata embedding, stream optimization (`garbage=4, deflate=True, clean=True`),
  and exact page counting.
- Implements Adaptive Size Control (<= 18 MB):
  - Pass 0: original downloaded images
  - Pass 1 (if > 18 MB): re-compress Annex B images in `work_dir` to 1,200 px / JPEG quality 75%
  - Pass 2 (if still > 18 MB): Annex B to 1,000 px / 68% + Annex A to 1,350 px / 80%
- Computes final SHA-256 hash and calls `gc.collect()` immediately on completion.
"""

from __future__ import annotations

import gc
import hashlib
import logging
import math
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fpdf import FPDF
from fpdf.enums import MethodReturnValue, XPos, YPos
from PIL import Image

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 preferred import
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

from app.config import PROJECT_ROOT, Settings, get_settings
from app.errors import PdfBuildError

logger = logging.getLogger(__name__)

# Size & Compression Guardrails
DEFAULT_MAX_PDF_BYTES = 18 * 1024 * 1024  # 18 MB
PASS1_ANNEX_B_MAX_PX = 1200
PASS1_ANNEX_B_QUALITY = 75
PASS2_ANNEX_B_MAX_PX = 1000
PASS2_ANNEX_B_QUALITY = 68
PASS2_ANNEX_A_MAX_PX = 1350
PASS2_ANNEX_A_QUALITY = 80
MAX_CAPTION_CHARS = 100

# Page Geometry (A4 Portrait: 210mm x 297mm)
PAGE_MARGIN_L = 15.0
PAGE_MARGIN_R = 15.0
PAGE_MARGIN_T = 18.0
PAGE_MARGIN_B = 18.0
CONTENT_WIDTH = 210.0 - PAGE_MARGIN_L - PAGE_MARGIN_R  # 180.0 mm
FOOTER_TOP_LIMIT = 278.0

THAI_MONTHS = (
    "",
    "มกราคม",
    "กุมภาพันธ์",
    "มีนาคม",
    "เมษายน",
    "พฤษภาคม",
    "มิถุนายน",
    "กรกฎาคม",
    "สิงหาคม",
    "กันยายน",
    "ตุลาคม",
    "พฤศจิกายน",
    "ธันวาคม",
)

EN_MONTHS = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

PROPERTY_TYPE_LABELS: dict[str, str] = {
    "CONDO": "คอนโดมิเนียม / ห้องชุด (CONDO)",
    "HOUSE": "บ้านพักอาศัย (HOUSE)",
    "TOWNHOME": "ทาวน์โฮม / ทาวน์เฮาส์ (TOWNHOME)",
}

PROPERTY_TYPE_LABELS_EN: dict[str, str] = {
    "CONDO": "Condominium Unit (CONDO)",
    "HOUSE": "Detached House (HOUSE)",
    "TOWNHOME": "Townhome / Townhouse (TOWNHOME)",
}

PARTY_ROLE_LABELS: dict[str, str] = {
    "LANDLORD": "ผู้ให้เช่า",
    "TENANT": "ผู้เช่า",
    "WITNESS": "พยาน",
    "AGENT": "ตัวแทน / นายหน้า",
}

PARTY_ROLE_LABELS_EN: dict[str, str] = {
    "LANDLORD": "Landlord",
    "TENANT": "Tenant",
    "WITNESS": "Witness",
    "AGENT": "Agent",
}

CATEGORY_LABELS: dict[str, str] = {
    "IDENTITY_OWNERSHIP": "เอกสารแสดงตัวตน / กรรมสิทธิ์",
    "CHECKIN_CONDITION": "สภาพทรัพย์สินก่อนเข้าอยู่",
    "INVENTORY": "รายการทรัพย์สิน / อุปกรณ์",
}

CATEGORY_LABELS_EN: dict[str, str] = {
    "IDENTITY_OWNERSHIP": "Identity & Ownership Documents",
    "CHECKIN_CONDITION": "Pre-Move-In Condition & Meters",
    "INVENTORY": "Furniture & Appliances Inventory",
}

ROOM_TAG_LABELS: dict[str, str] = {
    "METER_WATER": "มิเตอร์น้ำประปา (METER_WATER)",
    "METER_ELECTRIC": "มิเตอร์ไฟฟ้า (METER_ELECTRIC)",
    "LIVING_ROOM": "ห้องนั่งเล่น",
    "BEDROOM": "ห้องนอน",
    "BATHROOM": "ห้องน้ำ",
    "KITCHEN": "ห้องครัว",
    "BALCONY": "ระเบียง",
    "PARKING": "ที่จอดรถ",
    "EXTERIOR": "ภายนอกอาคาร",
    "ID_CARD": "บัตรประจำตัวประชาชน",
    "TITLE_DEED": "โฉนดที่ดิน / หนังสือกรรมสิทธิ์ห้องชุด",
}

ROOM_TAG_LABELS_EN: dict[str, str] = {
    "METER_WATER": "Water Meter (METER_WATER)",
    "METER_ELECTRIC": "Electric Meter (METER_ELECTRIC)",
    "LIVING_ROOM": "Living Room",
    "BEDROOM": "Bedroom",
    "BATHROOM": "Bathroom",
    "KITCHEN": "Kitchen",
    "BALCONY": "Balcony",
    "PARKING": "Parking",
    "EXTERIOR": "Exterior",
    "ID_CARD": "National ID / Passport",
    "TITLE_DEED": "Title Deed / Condominium Ownership",
}

PAYMENT_STATUS_LABELS_TH: dict[str, str] = {
    "PENDING": "รอการโอนเงิน",
    "SLIP_UPLOADED": "แนบสลิปแล้ว (รอตรวจสอบ)",
    "VERIFIED": "ตรวจรับยอดเงินถูกต้องแล้ว (VERIFIED)",
    "REJECTED": "ปฏิเสธสลิป",
}

PAYMENT_STATUS_LABELS_EN: dict[str, str] = {
    "PENDING": "Pending Transfer",
    "SLIP_UPLOADED": "Slip Uploaded (Pending Verification)",
    "VERIFIED": "Payment Verified (VERIFIED)",
    "REJECTED": "Slip Rejected",
}

# Bilingual 2-column geometry (Left TH 85 mm + Gutter 4 mm + Right EN 85 mm = 174 mm centered on 210 mm A4)
BILINGUAL_COL_W = 85.0
BILINGUAL_GUTTER = 4.0
BILINGUAL_TOTAL_W = (BILINGUAL_COL_W * 2.0) + BILINGUAL_GUTTER  # 174.0 mm
BILINGUAL_LEFT_X = (210.0 - BILINGUAL_TOTAL_W) / 2.0  # 18.0 mm
BILINGUAL_RIGHT_X = BILINGUAL_LEFT_X + BILINGUAL_COL_W + BILINGUAL_GUTTER  # 107.0 mm


@dataclass(frozen=True, slots=True)
class BuiltPdfResult:
    """Metadata and path for the finalized, optimized contract PDF."""

    pdf_path: Path
    file_size_bytes: int
    sha256: str
    total_pages: int
    compression_pass: int
    annex_a_pages: int
    annex_b_pages: int


def _get_bangkok_tz() -> timezone | ZoneInfo:
    try:
        return ZoneInfo("Asia/Bangkok")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7))


def _resolve_sarabun_fonts(
    *,
    font_dir: str | Path | None = None,
    settings: Settings | None = None,
) -> tuple[Path, Path]:
    """Locate Sarabun-Regular.ttf and Sarabun-Bold.ttf with dev fallback."""
    cfg = settings or get_settings()
    candidate_dirs: list[Path] = []
    if font_dir is not None:
        candidate_dirs.append(Path(font_dir))
    env_thai_font_dir = os.environ.get("THAI_FONT_DIR", "").strip()
    if env_thai_font_dir:
        candidate_dirs.append(Path(env_thai_font_dir))
    candidate_dirs.extend(
        [
            Path(cfg.pdf_font_dir),
            Path("/usr/share/fonts/truetype/sarabun"),
            PROJECT_ROOT / "tmp" / "fonts",
            PROJECT_ROOT / "assets" / "fonts",
        ]
    )

    for directory in candidate_dirs:
        reg = directory / "Sarabun-Regular.ttf"
        bold = directory / "Sarabun-Bold.ttf"
        if reg.is_file() and bold.is_file():
            return reg, bold

    if cfg.is_production:
        raise PdfBuildError(
            "Required Thai fonts Sarabun-Regular.ttf and Sarabun-Bold.ttf were not found "
            f"in '{cfg.pdf_font_dir}'."
        )

    # Local Windows/macOS non-production fallback
    dev_pairs = [
        (Path("C:/Windows/Fonts/tahoma.ttf"), Path("C:/Windows/Fonts/tahomabd.ttf")),
        (Path("C:/Windows/Fonts/LeelawUI.ttf"), Path("C:/Windows/Fonts/LeelawUI.ttf")),
    ]
    for reg, bold in dev_pairs:
        if reg.is_file() and bold.is_file():
            logger.warning(
                "Sarabun fonts not found in '%s'; using non-production fallback '%s'.",
                cfg.pdf_font_dir,
                reg,
            )
            return reg, bold

    raise PdfBuildError(
        "Sarabun-Regular.ttf / Sarabun-Bold.ttf not found and no local Thai font fallback available."
    )


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        raw = value.strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    return None


def format_thai_date(value: Any) -> str:
    """Format a date as Thai Buddhist Era (e.g. 11 ธันวาคม 2569)."""
    d = _parse_date(value)
    if d is None:
        return "-"
    month_name = THAI_MONTHS[d.month] if 1 <= d.month <= 12 else str(d.month)
    return f"{d.day} {month_name} {d.year + 543}"


def format_thai_datetime(value: Any) -> str:
    """Format a datetime in Asia/Bangkok timezone with Buddhist Era year."""
    dt = _parse_datetime(value)
    if dt is None:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    bkk = dt.astimezone(_get_bangkok_tz())
    return (
        f"{bkk.day:02d}/{bkk.month:02d}/{bkk.year + 543} "
        f"{bkk.hour:02d}:{bkk.minute:02d}:{bkk.second:02d} น. (ICT)"
    )


def format_baht(value: Any) -> str:
    """Format monetary value with comma separators and 2 decimals."""
    if value is None or value == "":
        return "0.00 บาท"
    try:
        amount = Decimal(str(value))
        return f"{amount:,.2f} บาท"
    except (InvalidOperation, ValueError):
        return f"{value} บาท"


def format_en_date(value: Any) -> str:
    """Format a date in English CE format (e.g. 11 December 2026)."""
    d = _parse_date(value)
    if d is None:
        return "-"
    month_name = EN_MONTHS[d.month] if 1 <= d.month <= 12 else str(d.month)
    return f"{d.day} {month_name} {d.year}"


def format_en_datetime(value: Any) -> str:
    """Format a datetime in Asia/Bangkok timezone with CE year."""
    dt = _parse_datetime(value)
    if dt is None:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    bkk = dt.astimezone(_get_bangkok_tz())
    return (
        f"{bkk.day:02d}/{bkk.month:02d}/{bkk.year} "
        f"{bkk.hour:02d}:{bkk.minute:02d}:{bkk.second:02d} (ICT)"
    )


def format_thb_en(value: Any) -> str:
    """Format monetary value in THB for English / bilingual columns."""
    if value is None or value == "":
        return "0.00 THB"
    try:
        amount = Decimal(str(value))
        return f"{amount:,.2f} THB"
    except (InvalidOperation, ValueError):
        return f"{value} THB"


def _format_room_label_en(room_tag: str | None) -> str:
    if not room_tag or not str(room_tag).strip():
        return "General"
    raw = str(room_tag).strip()
    return ROOM_TAG_LABELS_EN.get(raw.upper(), raw)


def _format_full_address_en(prop: dict[str, Any]) -> str:
    specs = prop.get("property_specs") or {}
    if isinstance(specs, dict):
        explicit_en = specs.get("address_en")
        if explicit_en and str(explicit_en).strip():
            return _clean_text(explicit_en, default="-")

    parts: list[str] = []
    if prop.get("address_line"):
        parts.append(str(prop["address_line"]).strip())
    if prop.get("subdistrict"):
        parts.append(f"Subdistrict {str(prop['subdistrict']).strip()}")
    if prop.get("district"):
        parts.append(f"District {str(prop['district']).strip()}")
    if prop.get("province"):
        parts.append(f"{str(prop['province']).strip()}")
    if prop.get("postal_code"):
        parts.append(str(prop["postal_code"]).strip())
    return ", ".join(p for p in parts if p) or "-"


def _clean_text(value: Any, *, default: str = "-", max_len: int | None = None) -> str:
    if value is None:
        return default
    text = " ".join(str(value).replace("\r", " ").replace("\n", " ").split()).strip()
    if not text:
        return default
    if max_len is not None and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def _format_room_label(room_tag: str | None) -> str:
    if not room_tag or not str(room_tag).strip():
        return "ทั่วไป"
    raw = str(room_tag).strip()
    return ROOM_TAG_LABELS.get(raw.upper(), raw)


def _format_full_address(prop: dict[str, Any]) -> str:
    parts: list[str] = []
    if prop.get("address_line"):
        parts.append(str(prop["address_line"]).strip())
    if prop.get("subdistrict"):
        parts.append(f"แขวง/ตำบล {str(prop['subdistrict']).strip()}")
    if prop.get("district"):
        parts.append(f"เขต/อำเภอ {str(prop['district']).strip()}")
    if prop.get("province"):
        parts.append(f"จังหวัด {str(prop['province']).strip()}")
    if prop.get("postal_code"):
        parts.append(str(prop["postal_code"]).strip())
    return " ".join(p for p in parts if p) or "-"


def _get_image_dimensions(image_path: Path) -> tuple[int, int]:
    """Read image pixel dimensions and immediately close file handle."""
    with Image.open(image_path) as img:
        return img.size


def _fit_image_rect(
    img_w: int,
    img_h: int,
    *,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
) -> tuple[float, float, float, float]:
    """Compute aspect-preserving centered (x, y, w, h) inside a bounding box without cropping."""
    if img_w <= 0 or img_h <= 0:
        return box_x, box_y, box_w, box_h
    scale = min(box_w / float(img_w), box_h / float(img_h))
    draw_w = img_w * scale
    draw_h = img_h * scale
    draw_x = box_x + (box_w - draw_w) / 2.0
    draw_y = box_y + (box_h - draw_h) / 2.0
    return draw_x, draw_y, draw_w, draw_h


def _ensure_within_work_dir(file_path: Path, work_dir: Path) -> Path:
    """Prevent path traversal: allow PDF media files strictly inside the contract's `work_dir`."""
    resolved_root = work_dir.resolve()
    resolved_target = file_path.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise PdfBuildError(
            f"Blocked media file outside work_dir: {resolved_target}",
            error_code="INVALID_MEDIA_PATH",
            status_code=400,
        )
    if not resolved_target.is_file():
        raise PdfBuildError(
            f"Missing media file for PDF render: {resolved_target}",
            error_code="MISSING_MEDIA_FILE",
            status_code=400,
        )
    return resolved_target


def sort_parties(parties: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order contract parties deterministically by signing_order."""
    indexed = list(enumerate(parties))
    indexed.sort(
        key=lambda item: (
            int(item[1]["signing_order"])
            if isinstance(item[1].get("signing_order"), int)
            else 99,
            item[0],
        )
    )
    return [party for _i, party in indexed]


def sort_annex_a_attachments(attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order Annex A identity/ownership documents by sort_order then created_at."""
    indexed = list(enumerate(attachments))
    indexed.sort(
        key=lambda item: (
            int(item[1]["sort_order"])
            if isinstance(item[1].get("sort_order"), int)
            else 0,
            str(item[1].get("created_at") or ""),
            item[0],
        )
    )
    return [att for _i, att in indexed]


def sort_annex_b_attachments(attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order Annex B photos: METER_WATER, METER_ELECTRIC first, then CHECKIN_CONDITION, then INVENTORY."""

    def _sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, str, int]:
        idx, att = item
        cat = str(att.get("category") or "").upper()
        room = str(att.get("room_tag") or "").strip().upper()
        if room == "METER_WATER":
            priority = 0
        elif room == "METER_ELECTRIC":
            priority = 1
        elif cat == "CHECKIN_CONDITION":
            priority = 2
        else:
            priority = 3
        raw_order = att.get("sort_order")
        order_num = int(raw_order) if isinstance(raw_order, int) else 0
        created = str(att.get("created_at") or "")
        return (priority, order_num, created, idx)

    indexed = list(enumerate(attachments))
    indexed.sort(key=_sort_key)
    return [att for _i, att in indexed]


class ContractPDF(FPDF):
    """A4 Portrait Thai / English / Bilingual Lease & Booking PDF (fpdf2 + uharfbuzz)."""

    def __init__(
        self,
        *,
        contract_code: str,
        regular_font_path: Path,
        bold_font_path: Path,
        document_type: str = "LEASE",
        language_mode: str = "TH",
    ) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.contract_code = contract_code
        self.document_type = str(document_type or "LEASE").upper()
        self.language_mode = str(language_mode or "TH").upper()
        self.set_margins(PAGE_MARGIN_L, PAGE_MARGIN_T, PAGE_MARGIN_R)
        self.set_auto_page_break(auto=True, margin=PAGE_MARGIN_B)

        # Register Sarabun Thai/Latin fonts (Regular + Bold)
        self.add_font("Sarabun", style="", fname=str(regular_font_path))
        self.add_font("Sarabun", style="B", fname=str(bold_font_path))

        # Mandatory HarfBuzz shaping for accurate Thai vowels & tone marks
        self.set_text_shaping(use_shaping_engine=True)
        self.alias_nb_pages()

    def header(self) -> None:
        """Render document reference code in the top-right corner of every page."""
        self.set_y(8.0)
        self.set_font("Sarabun", "", 8.5)
        self.set_text_color(71, 85, 105)  # Slate 600
        if self.document_type == "BOOKING":
            if self.language_mode == "EN":
                header_text = f"Booking No.: {self.contract_code}"
            elif self.language_mode == "TH_EN":
                header_text = f"เลขที่ใบจอง / Booking No.: {self.contract_code}"
            else:
                header_text = f"เลขที่ใบจอง: {self.contract_code}"
        else:
            if self.language_mode == "EN":
                header_text = f"Contract No.: {self.contract_code}"
            elif self.language_mode == "TH_EN":
                header_text = f"เลขที่สัญญา / Contract No.: {self.contract_code}"
            else:
                header_text = f"เลขที่สัญญา: {self.contract_code}"

        self.cell(
            CONTENT_WIDTH,
            5.0,
            header_text,
            align="R",
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        self.set_draw_color(203, 213, 225)  # Slate 300
        self.set_line_width(0.25)
        self.line(PAGE_MARGIN_L, 14.5, 210.0 - PAGE_MARGIN_R, 14.5)
        self.set_y(PAGE_MARGIN_T)
        self.set_text_color(15, 23, 42)  # Slate 900

    def footer(self) -> None:
        """Render legal annex disclaimer (bottom-left) and continuous page numbers (bottom-right)."""
        self.set_draw_color(203, 213, 225)  # Slate 300
        self.set_line_width(0.25)
        self.line(PAGE_MARGIN_L, 281.5, 210.0 - PAGE_MARGIN_R, 281.5)

        self.set_y(-14.5)
        self.set_font("Sarabun", "", 8.0 if self.language_mode == "TH_EN" else 8.5)
        self.set_text_color(100, 116, 139)  # Slate 500

        if self.document_type == "BOOKING":
            if self.language_mode == "EN":
                left_text = "Attached transfer slip forms an integral part of this Booking Agreement."
                right_text = f"Page {self.page_no()} of {{nb}}"
            elif self.language_mode == "TH_EN":
                left_text = "หลักฐานการโอนเงินถือเป็นส่วนหนึ่งของใบจอง / Payment slip forms part of this Booking"
                right_text = f"หน้า/Page {self.page_no()}/{{nb}}"
            else:
                left_text = "หลักฐานการโอนเงินจองถือเป็นส่วนหนึ่งของใบจองฉบับนี้"
                right_text = f"หน้า {self.page_no()} จาก {{nb}}"
        else:
            if self.language_mode == "EN":
                left_text = "All attached annexes form an integral part of this Lease Agreement."
                right_text = f"Page {self.page_no()} of {{nb}}"
            elif self.language_mode == "TH_EN":
                left_text = "ภาคผนวกแนบท้ายเป็นส่วนหนึ่งของสัญญา / Annexes form part of this Lease"
                right_text = f"หน้า/Page {self.page_no()}/{{nb}}"
            else:
                left_text = "ภาคผนวกแนบท้ายถือเป็นส่วนหนึ่งของสัญญาเช่าฉบับนี้"
                right_text = f"หน้า {self.page_no()} จาก {{nb}}"

        y_pos = self.get_y()
        self.set_xy(PAGE_MARGIN_L, y_pos)
        self.cell(135.0, 6.0, left_text, align="L")
        self.set_text_color(51, 65, 85)  # Slate 700
        self.set_xy(PAGE_MARGIN_L + 135.0, y_pos)
        self.cell(CONTENT_WIDTH - 135.0, 6.0, right_text, align="R")
        self.set_text_color(15, 23, 42)  # Slate 900

    # ------------------------------------------------------------------
    # Reusable Building Blocks
    # ------------------------------------------------------------------

    def ensure_space(self, needed_height_mm: float) -> None:
        if self.get_y() + needed_height_mm > FOOTER_TOP_LIMIT:
            self.add_page()

    def draw_section_heading(self, title: str, *, min_body_space: float = 16.0) -> None:
        """Render a clean Slate editorial section heading with bottom rule."""
        self.ensure_space(11.0 + min_body_space)
        self.ln(2.5)
        self.set_font("Sarabun", "B", 11.5)
        self.set_text_color(15, 23, 42)  # Slate 900
        self.cell(
            CONTENT_WIDTH,
            6.5,
            title,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        y_line = self.get_y() + 0.3
        self.set_draw_color(15, 23, 42)
        self.set_line_width(0.4)
        self.line(PAGE_MARGIN_L, y_line, PAGE_MARGIN_L + 22.0, y_line)
        self.set_draw_color(203, 213, 225)  # Slate 300
        self.set_line_width(0.25)
        self.line(PAGE_MARGIN_L + 22.0, y_line, 210.0 - PAGE_MARGIN_R, y_line)
        self.ln(2.2)

    def draw_kv_table(
        self,
        rows: list[tuple[str, str]],
        *,
        label_width: float = 56.0,
        row_line_height: float = 5.3,
    ) -> None:
        """Render a 2-column key-value table with auto height across both columns."""
        value_width = CONTENT_WIDTH - label_width
        pad_h = 2.5
        pad_v = 1.15
        self.set_draw_color(203, 213, 225)  # Slate 300
        self.set_line_width(0.2)

        for label, value in rows:
            safe_label = _clean_text(label, default="-")
            safe_value = _clean_text(value, default="-")

            # Measure both label & value lines so long labels never clip
            self.set_font("Sarabun", "B", 9.5)
            label_lines = self.multi_cell(
                label_width - (pad_h * 2),
                row_line_height,
                safe_label,
                wrapmode="CHAR",
                dry_run=True,
                output=MethodReturnValue.LINES,
            )
            self.set_font("Sarabun", "", 9.5)
            value_lines = self.multi_cell(
                value_width - (pad_h * 2),
                row_line_height,
                safe_value,
                wrapmode="CHAR",
                dry_run=True,
                output=MethodReturnValue.LINES,
            )
            num_lines = max(1, len(label_lines), len(value_lines))
            row_h = max(6.8, num_lines * row_line_height + (pad_v * 2))

            self.ensure_space(row_h + 1.5)
            y_start = self.get_y()

            # Slate 50 label column fill + crisp white value column
            self.set_fill_color(248, 250, 252)
            self.set_draw_color(203, 213, 225)
            self.set_line_width(0.2)
            self.rect(PAGE_MARGIN_L, y_start, label_width, row_h, style="DF")
            self.set_fill_color(255, 255, 255)
            self.rect(PAGE_MARGIN_L + label_width, y_start, value_width, row_h, style="DF")

            # Draw label text
            self.set_xy(PAGE_MARGIN_L + pad_h, y_start + pad_v)
            self.set_font("Sarabun", "B", 9.5)
            self.set_text_color(30, 41, 59)  # Slate 800
            self.multi_cell(
                label_width - (pad_h * 2),
                row_line_height,
                safe_label,
                align="L",
                wrapmode="CHAR",
            )

            # Draw value text
            self.set_xy(PAGE_MARGIN_L + label_width + pad_h, y_start + pad_v)
            self.set_font("Sarabun", "", 9.5)
            self.set_text_color(15, 23, 42)  # Slate 900
            self.multi_cell(
                value_width - (pad_h * 2),
                row_line_height,
                safe_value,
                align="L",
                wrapmode="CHAR",
            )
            self.set_xy(PAGE_MARGIN_L, y_start + row_h)

    def draw_contained_image(
        self,
        image_path: Path,
        *,
        box_x: float,
        box_y: float,
        box_w: float,
        box_h: float,
    ) -> None:
        """Place an image inside a box preserving exact aspect ratio (object-fit: contain)."""
        iw, ih = _get_image_dimensions(image_path)
        if iw <= 0 or ih <= 0:
            return
        dx, dy, dw, dh = _fit_image_rect(
            iw,
            ih,
            box_x=box_x,
            box_y=box_y,
            box_w=box_w,
            box_h=box_h,
        )
        self.image(str(image_path), x=dx, y=dy, w=dw, h=dh)

    def draw_appendix_header(self, title: str, subtitle: str) -> None:
        """Render clean Slate appendix page title, subtitle, and crisp divider."""
        self.set_y(PAGE_MARGIN_T)
        self.set_font("Sarabun", "B", 11.8)
        self.set_text_color(15, 23, 42)  # Slate 900
        self.cell(
            CONTENT_WIDTH,
            6.0,
            title,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

        self.set_font("Sarabun", "", 8.5)
        self.set_text_color(71, 85, 105)  # Slate 600
        self.cell(
            CONTENT_WIDTH,
            4.5,
            subtitle,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

        self.set_draw_color(15, 23, 42)
        self.set_line_width(0.4)
        self.line(PAGE_MARGIN_L, 29.8, 210.0 - PAGE_MARGIN_R, 29.8)
        self.set_text_color(15, 23, 42)

    def bilingual_row(
        self,
        th_text: str,
        en_text: str,
        is_bold: bool = False,
        *,
        font_size: float = 8.5,
        line_height: float = 4.6,
        pad_x: float = 1.2,
        pad_y: float = 1.0,
        draw_divider: bool = True,
    ) -> float:
        """Render a parallel 2-column Thai/English row (85 mm TH + 4 mm gap + 85 mm EN).

        Measures both sides via `dry_run=True` first and uses `max(h_th, h_en)` so
        parallel Thai and English blocks stay strictly aligned and never split unevenly
        across page breaks.
        """
        s_th = _clean_text(th_text, default="-")
        s_en = _clean_text(en_text, default="-")
        style = "B" if is_bold else ""
        inner_w = BILINGUAL_COL_W - (pad_x * 2.0)

        self.set_font("Sarabun", style, font_size)
        th_lines = self.multi_cell(
            inner_w,
            line_height,
            s_th,
            wrapmode="CHAR",
            dry_run=True,
            output=MethodReturnValue.LINES,
        )
        en_lines = self.multi_cell(
            inner_w,
            line_height,
            s_en,
            wrapmode="WORD",
            dry_run=True,
            output=MethodReturnValue.LINES,
        )
        h_th = max(1, len(th_lines)) * line_height
        h_en = max(1, len(en_lines)) * line_height
        row_h = max(h_th, h_en) + (pad_y * 2.0)

        self.ensure_space(row_h + 1.5)
        y_start = self.get_y()

        if draw_divider:
            center_x = BILINGUAL_LEFT_X + BILINGUAL_COL_W + (BILINGUAL_GUTTER / 2.0)
            self.set_draw_color(226, 232, 240)
            self.set_line_width(0.2)
            self.line(center_x, y_start + 0.5, center_x, y_start + row_h - 0.5)

        self.set_text_color(15, 23, 42)
        self.set_font("Sarabun", style, font_size)

        self.set_xy(BILINGUAL_LEFT_X + pad_x, y_start + pad_y)
        self.multi_cell(inner_w, line_height, s_th, align="L", wrapmode="CHAR")

        self.set_xy(BILINGUAL_RIGHT_X + pad_x, y_start + pad_y)
        self.multi_cell(inner_w, line_height, s_en, align="L", wrapmode="WORD")

        self.set_xy(PAGE_MARGIN_L, y_start + row_h)
        return row_h

    def draw_bilingual_heading(
        self,
        th_title: str,
        en_title: str,
        *,
        min_body_space: float = 16.0,
    ) -> None:
        """Render paired Thai (left 85 mm) and English (right 85 mm) section heading."""
        self.ensure_space(10.5 + min_body_space)
        self.ln(2.0)
        y_top = self.get_y()
        self.set_font("Sarabun", "B", 10.2)
        self.set_text_color(15, 23, 42)
        self.set_xy(BILINGUAL_LEFT_X, y_top)
        self.cell(BILINGUAL_COL_W, 5.8, th_title, align="L")
        self.set_xy(BILINGUAL_RIGHT_X, y_top)
        self.cell(BILINGUAL_COL_W, 5.8, en_title, align="L")

        y_line = y_top + 6.1
        self.set_draw_color(15, 23, 42)
        self.set_line_width(0.35)
        self.line(BILINGUAL_LEFT_X, y_line, BILINGUAL_LEFT_X + BILINGUAL_COL_W, y_line)
        self.line(BILINGUAL_RIGHT_X, y_line, BILINGUAL_RIGHT_X + BILINGUAL_COL_W, y_line)
        self.set_y(y_line + 1.6)

    def draw_bilingual_kv_table(
        self,
        rows: list[tuple[str, str, str, str]],
        *,
        row_line_height: float = 4.5,
    ) -> None:
        """Render synchronized 2-column parallel Thai/English key-value rows without vertical drift.

        Uses the exact 85 mm (TH) + 4 mm (gap) + 85 mm (EN) column grid. Both left and right
        heights are measured with `dry_run=True` before drawing (`max(h_th, h_en)`).
        """
        pad_h = 1.8
        pad_v = 0.95
        inner_w = BILINGUAL_COL_W - (pad_h * 2.0)
        th_lbl_w = 31.0
        th_val_w = inner_w - th_lbl_w - 1.4
        en_lbl_w = 33.0
        en_val_w = inner_w - en_lbl_w - 1.4

        for th_label, th_value, en_label, en_value in rows:
            s_th_l = _clean_text(th_label, default="-")
            s_th_v = _clean_text(th_value, default="-")
            s_en_l = _clean_text(en_label, default="-")
            s_en_v = _clean_text(en_value, default="-")

            self.set_font("Sarabun", "B", 8.3)
            th_l_lines = self.multi_cell(
                th_lbl_w, row_line_height, s_th_l, wrapmode="CHAR", dry_run=True, output=MethodReturnValue.LINES
            )
            en_l_lines = self.multi_cell(
                en_lbl_w, row_line_height, s_en_l, wrapmode="WORD", dry_run=True, output=MethodReturnValue.LINES
            )
            self.set_font("Sarabun", "", 8.3)
            th_v_lines = self.multi_cell(
                th_val_w, row_line_height, s_th_v, wrapmode="CHAR", dry_run=True, output=MethodReturnValue.LINES
            )
            en_v_lines = self.multi_cell(
                en_val_w, row_line_height, s_en_v, wrapmode="WORD", dry_run=True, output=MethodReturnValue.LINES
            )

            h_th = max(1, len(th_l_lines), len(th_v_lines)) * row_line_height
            h_en = max(1, len(en_l_lines), len(en_v_lines)) * row_line_height
            row_h = max(6.0, max(h_th, h_en) + (pad_v * 2.0))

            self.ensure_space(row_h + 1.5)
            y_start = self.get_y()

            self.set_draw_color(203, 213, 225)
            self.set_line_width(0.2)
            # Left TH box (85 mm)
            th_split = th_lbl_w + pad_h + 0.4
            self.set_fill_color(248, 250, 252)
            self.rect(BILINGUAL_LEFT_X, y_start, th_split, row_h, style="DF")
            self.set_fill_color(255, 255, 255)
            self.rect(
                BILINGUAL_LEFT_X + th_split,
                y_start,
                BILINGUAL_COL_W - th_split,
                row_h,
                style="DF",
            )
            # Right EN box (85 mm)
            en_split = en_lbl_w + pad_h + 0.4
            self.set_fill_color(248, 250, 252)
            self.rect(BILINGUAL_RIGHT_X, y_start, en_split, row_h, style="DF")
            self.set_fill_color(255, 255, 255)
            self.rect(
                BILINGUAL_RIGHT_X + en_split,
                y_start,
                BILINGUAL_COL_W - en_split,
                row_h,
                style="DF",
            )

            # Draw Thai label & value
            self.set_xy(BILINGUAL_LEFT_X + pad_h * 0.7, y_start + pad_v)
            self.set_font("Sarabun", "B", 8.3)
            self.set_text_color(30, 41, 59)
            self.multi_cell(th_lbl_w, row_line_height, s_th_l, align="L", wrapmode="CHAR")

            self.set_xy(BILINGUAL_LEFT_X + th_split + 1.0, y_start + pad_v)
            self.set_font("Sarabun", "", 8.3)
            self.set_text_color(15, 23, 42)
            self.multi_cell(th_val_w, row_line_height, s_th_v, align="L", wrapmode="CHAR")

            # Draw English label & value
            self.set_xy(BILINGUAL_RIGHT_X + pad_h * 0.7, y_start + pad_v)
            self.set_font("Sarabun", "B", 8.3)
            self.set_text_color(30, 41, 59)
            self.multi_cell(en_lbl_w, row_line_height, s_en_l, align="L", wrapmode="WORD")

            self.set_xy(BILINGUAL_RIGHT_X + en_split + 1.0, y_start + pad_v)
            self.set_font("Sarabun", "", 8.3)
            self.set_text_color(15, 23, 42)
            self.multi_cell(en_val_w, row_line_height, s_en_v, align="L", wrapmode="WORD")

            self.set_xy(PAGE_MARGIN_L, y_start + row_h)

    def draw_bilingual_clauses(
        self,
        clause_pairs: list[tuple[str, str]],
        *,
        line_height: float = 4.5,
    ) -> None:
        """Render paired Thai (left 85 mm) and English (right 85 mm) clauses via `bilingual_row`."""
        for th_text, en_text in clause_pairs:
            self.bilingual_row(
                th_text,
                en_text,
                is_bold=False,
                font_size=8.4,
                line_height=line_height,
                pad_x=1.2,
                pad_y=1.0,
                draw_divider=True,
            )

    def draw_prevailing_language_banner(self) -> None:
        """Render mandatory Thai-prevailing legal clause box at the end of TH_EN documents."""
        th_title = "ข้อบังคับภาษาหลัก (Prevailing Language Clause)"
        en_title = "Prevailing Language Clause (Thai Version Prevails)"
        th_body = (
            "ในกรณีที่ข้อความภาษาไทยและภาษาอังกฤษมีความหมายขัดแย้งกัน "
            "ให้ถือเอาข้อความภาษาไทยเป็นหลักในการตีความและบังคับใช้ตามกฎหมายไทย"
        )
        en_body = (
            "In the event of any discrepancy between the Thai and English versions, "
            "the Thai version shall prevail and govern under the laws of Thailand."
        )

        col_w = BILINGUAL_COL_W - 4.0
        self.set_font("Sarabun", "", 8.2)
        th_lines = self.multi_cell(col_w, 4.3, th_body, wrapmode="CHAR", dry_run=True, output=MethodReturnValue.LINES)
        en_lines = self.multi_cell(col_w, 4.3, en_body, wrapmode="WORD", dry_run=True, output=MethodReturnValue.LINES)
        box_h = 7.6 + max(2, len(th_lines), len(en_lines)) * 4.3 + 2.2

        self.ensure_space(box_h + 2.5)
        self.ln(1.2)
        y_start = self.get_y()
        self.set_fill_color(239, 246, 255)  # Blue 50
        self.set_draw_color(37, 99, 235)    # Blue 600
        self.set_line_width(0.35)
        self.rect(BILINGUAL_LEFT_X, y_start, BILINGUAL_TOTAL_W, box_h, style="DF")

        self.set_fill_color(37, 99, 235)
        self.rect(BILINGUAL_LEFT_X, y_start, 2.0, box_h, style="F")

        # Left Thai (85 mm grid)
        self.set_xy(BILINGUAL_LEFT_X + 3.5, y_start + 1.6)
        self.set_font("Sarabun", "B", 8.5)
        self.set_text_color(30, 58, 138)
        self.cell(col_w, 4.8, th_title)
        self.set_xy(BILINGUAL_LEFT_X + 3.5, y_start + 6.8)
        self.set_font("Sarabun", "", 8.2)
        self.set_text_color(30, 41, 59)
        self.multi_cell(col_w, 4.3, th_body, align="L", wrapmode="CHAR")

        # Right English (85 mm grid)
        self.set_xy(BILINGUAL_RIGHT_X + 1.5, y_start + 1.6)
        self.set_font("Sarabun", "B", 8.5)
        self.set_text_color(30, 58, 138)
        self.cell(col_w, 4.8, en_title)
        self.set_xy(BILINGUAL_RIGHT_X + 1.5, y_start + 6.8)
        self.set_font("Sarabun", "", 8.2)
        self.set_text_color(30, 41, 59)
        self.multi_cell(col_w, 4.3, en_body, align="L", wrapmode="WORD")

        self.set_text_color(15, 23, 42)
        self.set_y(y_start + box_h + 2.0)

    def draw_booking_payment_slip_section(
        self,
        payments: list[dict[str, Any]],
        *,
        section_number: int = 4,
    ) -> None:
        """Render verified booking payment record + embedded transfer slip image compactly."""
        if self.language_mode == "TH_EN":
            self.draw_bilingual_heading(
                f"{section_number}. หลักฐานการโอนเงินจองและการตรวจรับ",
                f"{section_number}. Booking Payment Proof & Verification",
                min_body_space=58.0,
            )
        elif self.language_mode == "EN":
            self.draw_section_heading(
                f"{section_number}. Booking Payment Proof & Verification",
                min_body_space=58.0,
            )
        else:
            self.draw_section_heading(
                f"{section_number}. หลักฐานการโอนเงินจองและการตรวจรับ",
                min_body_space=58.0,
            )

        if not payments:
            self.set_font("Sarabun", "", 9.0)
            self.set_text_color(100, 116, 139)
            msg = (
                "No booking payment record attached."
                if self.language_mode == "EN"
                else "ยังไม่มีรายการชำระเงินจองแนบในเอกสาร"
                if self.language_mode == "TH"
                else "ยังไม่มีรายการชำระเงินจอง / No booking payment record attached"
            )
            self.cell(CONTENT_WIDTH, 6.0, msg, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.set_text_color(15, 23, 42)
            return

        # Prioritize VERIFIED booking fee payments first
        ordered = sorted(
            payments,
            key=lambda p: (
                0 if str(p.get("payment_status") or "").upper() == "VERIFIED" else 1,
                str(p.get("created_at") or ""),
            ),
        )

        for pay in ordered[:2]:
            card_h = 56.0
            self.ensure_space(card_h + 3.0)
            y_top = self.get_y()

            self.set_draw_color(203, 213, 225)
            self.set_fill_color(255, 255, 255)
            self.set_line_width(0.25)
            self.rect(PAGE_MARGIN_L, y_top, CONTENT_WIDTH, card_h, style="DF")

            status_code = str(pay.get("payment_status") or "PENDING").upper()
            is_verified = status_code == "VERIFIED"
            left_w = 112.0
            right_x = PAGE_MARGIN_L + left_w + 3.0
            right_w = CONTENT_WIDTH - left_w - 6.0

            # Status pill top-left
            self.set_xy(PAGE_MARGIN_L + 3.0, y_top + 3.0)
            self.set_font("Sarabun", "B", 8.5)
            if is_verified:
                self.set_fill_color(220, 252, 231)
                self.set_text_color(22, 101, 52)
            else:
                self.set_fill_color(254, 243, 199)
                self.set_text_color(146, 64, 14)

            if self.language_mode == "EN":
                status_text = PAYMENT_STATUS_LABELS_EN.get(status_code, status_code)
            elif self.language_mode == "TH_EN":
                status_text = (
                    f"{PAYMENT_STATUS_LABELS_TH.get(status_code, status_code)} | "
                    f"{PAYMENT_STATUS_LABELS_EN.get(status_code, status_code)}"
                )
            else:
                status_text = PAYMENT_STATUS_LABELS_TH.get(status_code, status_code)
            self.cell(left_w - 4.0, 5.5, status_text, fill=True, align="L")

            # Details block
            bank_info = pay.get("bank_account_info") or {}
            bank_str = ""
            if isinstance(bank_info, dict):
                b_parts = [
                    str(bank_info.get(k)).strip()
                    for k in ("bank_name", "account_name", "account_no")
                    if bank_info.get(k)
                ]
                bank_str = " | ".join(b_parts)

            ref_no = _clean_text(pay.get("transfer_ref_no"), default="-")
            pp_target = _clean_text(pay.get("promptpay_target"), default="-")

            if self.language_mode == "EN":
                lines = [
                    f"Amount Paid: {format_thb_en(pay.get('amount'))}",
                    f"PromptPay / Account: {pp_target}" + (f" ({bank_str})" if bank_str else ""),
                    f"Transfer Ref. No.: {ref_no}",
                    f"Slip Uploaded At: {format_en_datetime(pay.get('slip_uploaded_at'))}",
                    f"Verified At: {format_en_datetime(pay.get('verified_at'))}",
                ]
            elif self.language_mode == "TH_EN":
                lines = [
                    f"จำนวนเงินจอง / Amount: {format_baht(pay.get('amount'))} ({format_thb_en(pay.get('amount'))})",
                    f"พร้อมเพย์/บัญชี / PromptPay: {pp_target}" + (f" ({bank_str})" if bank_str else ""),
                    f"เลขที่อ้างอิงสลิป / Ref No.: {ref_no}",
                    f"แนบสลิปเมื่อ / Uploaded: {format_thai_datetime(pay.get('slip_uploaded_at'))}",
                    f"ตรวจรับเมื่อ / Verified: {format_thai_datetime(pay.get('verified_at'))}",
                ]
            else:
                lines = [
                    f"จำนวนเงินจองที่โอน: {format_baht(pay.get('amount'))}",
                    f"พร้อมเพย์ / บัญชีรับเงิน: {pp_target}" + (f" ({bank_str})" if bank_str else ""),
                    f"เลขที่อ้างอิงการโอน: {ref_no}",
                    f"เวลาที่แนบสลิป: {format_thai_datetime(pay.get('slip_uploaded_at'))}",
                    f"เวลาที่เจ้าของตรวจรับ: {format_thai_datetime(pay.get('verified_at'))}",
                ]

            self.set_text_color(15, 23, 42)
            self.set_font("Sarabun", "", 8.4)
            cur_y = y_top + 10.5
            for idx, ln_text in enumerate(lines):
                self.set_xy(PAGE_MARGIN_L + 3.5, cur_y)
                if idx == 0:
                    self.set_font("Sarabun", "B", 9.0)
                else:
                    self.set_font("Sarabun", "", 8.3)
                self.multi_cell(left_w - 5.0, 4.4, _clean_text(ln_text, max_len=140), wrapmode="CHAR")
                cur_y = self.get_y() + 1.0

            # Right slip image frame
            slip_box_y = y_top + 3.0
            slip_box_h = card_h - 6.0
            self.set_fill_color(248, 250, 252)
            self.set_draw_color(203, 213, 225)
            self.rect(right_x, slip_box_y, right_w, slip_box_h, style="DF")

            local_slip = pay.get("local_slip_path")
            if local_slip and Path(str(local_slip)).is_file():
                self.draw_contained_image(
                    Path(str(local_slip)),
                    box_x=right_x + 1.5,
                    box_y=slip_box_y + 1.5,
                    box_w=right_w - 3.0,
                    box_h=slip_box_h - 3.0,
                )
            else:
                self.set_xy(right_x, slip_box_y + (slip_box_h / 2.0) - 3.0)
                self.set_font("Sarabun", "", 8.0)
                self.set_text_color(148, 163, 184)
                no_slip_label = "(No Slip Image)" if self.language_mode == "EN" else "(ไม่มีภาพสลิป)"
                self.cell(right_w, 5.5, no_slip_label, align="C")

            self.set_text_color(15, 23, 42)
            self.set_y(y_top + card_h + 2.5)

    def draw_ocpb_banner(self, contract: dict[str, Any]) -> None:
        """Render highlighted OCPB statutory compliance banner when is_business_operator=True."""
        monthly_rent = Decimal(str(contract.get("monthly_rent") or 0))
        deposit = Decimal(str(contract.get("security_deposit") or 0))
        advance = Decimal(str(contract.get("advance_rent") or 0))
        total_upfront = deposit + advance
        max_allowed = monthly_rent * Decimal("3")

        if self.language_mode == "EN":
            banner_title = (
                "OCPB Statutory Notice — Residential Leasing Business Controlled Contract"
            )
            banner_body = (
                "The Landlord operates under the Office of the Consumer Protection Board (OCPB) Notification "
                "(5 or more residential units). Combined security deposit and advance rent "
                f"({format_thb_en(total_upfront)}) does not exceed 3 months' rent ({format_thb_en(max_allowed)}), "
                "and utility charges must not exceed actual utility provider rates."
            )
        elif self.language_mode == "TH_EN":
            banner_title = (
                "ประกาศ สคบ. (ธุรกิจควบคุมสัญญา) | OCPB Statutory Controlled Contract Notice"
            )
            banner_body = (
                f"ผู้ให้เช่าอยู่ภายใต้บังคับประกาศ สคบ. ยอดประกัน+ล่วงหน้า ({format_baht(total_upfront)}) ไม่เกิน 3 เท่าของค่าเช่า ({format_baht(max_allowed)}) | "
                f"Subject to OCPB Notification: deposit + advance rent ({format_thb_en(total_upfront)}) does not exceed 3x monthly rent ({format_thb_en(max_allowed)})."
            )
        else:
            banner_title = (
                "แจ้งเตือนตามประกาศคณะกรรมการว่าด้วยสัญญา (สคบ.) — "
                "ธุรกิจการให้เช่าอาคารเพื่ออยู่อาศัยเป็นธุรกิจที่ควบคุมสัญญา"
            )
            banner_body = (
                "ผู้ให้เช่าอยู่ภายใต้บังคับประกาศ สคบ. (ผู้ประกอบธุรกิจให้เช่าตั้งแต่ 5 หน่วยขึ้นไป) "
                f"โดยยอดเงินประกันความเสียหายรวมค่าเช่าล่วงหน้า ({format_baht(total_upfront)}) "
                f"ไม่เกิน 3 เท่าของค่าเช่ารายเดือน ({format_baht(max_allowed)}) "
                "และห้ามเรียกเก็บค่าน้ำประปา/ค่าไฟฟ้าเกินอัตราที่ผู้ให้บริการเรียกเก็บจริง"
            )

        self.set_font("Sarabun", "", 8.8)
        body_lines = self.multi_cell(
            CONTENT_WIDTH - 8.0,
            4.6,
            banner_body,
            wrapmode="CHAR",
            dry_run=True,
            output=MethodReturnValue.LINES,
        )
        box_h = 8.0 + max(2, len(body_lines)) * 4.6 + 2.5
        self.ensure_space(box_h + 2.5)

        y_start = self.get_y()
        self.set_fill_color(254, 243, 199)  # Soft amber
        self.set_draw_color(217, 119, 6)    # Amber-600
        self.set_line_width(0.45)
        self.rect(PAGE_MARGIN_L, y_start, CONTENT_WIDTH, box_h, style="DF")

        # Left accent strip
        self.set_fill_color(217, 119, 6)
        self.rect(PAGE_MARGIN_L, y_start, 2.2, box_h, style="F")

        self.set_xy(PAGE_MARGIN_L + 5.0, y_start + 1.8)
        self.set_font("Sarabun", "B", 9.2)
        self.set_text_color(146, 64, 14)
        self.cell(
            CONTENT_WIDTH - 8.0,
            5.2,
            banner_title,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

        self.set_xy(PAGE_MARGIN_L + 5.0, y_start + 7.5)
        self.set_font("Sarabun", "", 8.8)
        self.set_text_color(120, 53, 15)
        self.multi_cell(CONTENT_WIDTH - 8.0, 4.6, banner_body, wrapmode="CHAR")

        self.set_text_color(15, 23, 42)
        self.set_y(y_start + box_h + 2.2)

    def draw_signature_section(
        self,
        parties: list[dict[str, Any]],
        *,
        section_number: int = 5,
        compact: bool = False,
    ) -> None:
        """Render 2-column e-signature cards sorted by signing_order with PNG, timestamp & IP."""
        if self.language_mode == "TH_EN":
            self.draw_bilingual_heading(
                f"{section_number}. การลงนามอิเล็กทรอนิกส์ (E-Signature)",
                f"{section_number}. Electronic Signatures & Audit Trail",
                min_body_space=48.0 if compact else 54.0,
            )
        elif self.language_mode == "EN":
            self.draw_section_heading(
                f"{section_number}. Electronic Signatures & Audit Trail",
                min_body_space=48.0 if compact else 54.0,
            )
        else:
            self.draw_section_heading(
                f"{section_number}. การลงนามอิเล็กทรอนิกส์ (E-Signature & Audit Trail)",
                min_body_space=48.0 if compact else 54.0,
            )

        if not parties:
            self.set_font("Sarabun", "", 9.5)
            msg = "No signing parties listed" if self.language_mode == "EN" else "ยังไม่มีข้อมูลคู่สัญญา"
            self.cell(
                CONTENT_WIDTH,
                7.0,
                msg,
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )
            return

        ordered_parties = sort_parties(parties)
        gap = 6.0
        card_w = (CONTENT_WIDTH - gap) / 2.0  # 87.0 mm
        card_h = 46.0 if compact else 54.0

        for row_idx in range(0, len(ordered_parties), 2):
            pair = ordered_parties[row_idx : row_idx + 2]
            self.ensure_space(card_h + 3.0)
            y_top = self.get_y()

            for col_idx, party in enumerate(pair):
                x_left = PAGE_MARGIN_L + col_idx * (card_w + gap)
                self._draw_single_signature_card(
                    party=party,
                    x=x_left,
                    y=y_top,
                    w=card_w,
                    h=card_h,
                    compact=compact,
                )

            self.set_y(y_top + card_h + 3.0)

    def _draw_single_signature_card(
        self,
        *,
        party: dict[str, Any],
        x: float,
        y: float,
        w: float,
        h: float,
        compact: bool = False,
    ) -> None:
        role_code = str(party.get("role") or "").upper()
        role_th = PARTY_ROLE_LABELS.get(role_code, role_code or "คู่สัญญา")
        role_en = PARTY_ROLE_LABELS_EN.get(role_code, role_code or "Party")
        if self.language_mode == "EN":
            header_label = f"Signed by {role_en}"
        elif self.language_mode == "TH_EN":
            header_label = f"ลงชื่อ {role_th} / {role_en}"
        else:
            header_label = f"ลงชื่อ {role_th}"

        signer_name_th = _clean_text(party.get("signer_name"), default="-")
        signer_name_en = _clean_text(party.get("signer_name_en"), default="")
        if self.language_mode == "EN":
            signer_name = signer_name_en or signer_name_th
        elif self.language_mode == "TH_EN" and signer_name_en and signer_name_en != signer_name_th:
            signer_name = f"{signer_name_th} ({signer_name_en})"
        else:
            signer_name = signer_name_th
        sign_status = str(party.get("sign_status") or "PENDING").upper()
        signed_at = party.get("signed_at")
        signed_ip = _clean_text(party.get("signed_ip"), default="-")
        verification = _clean_text(party.get("verification_method"), default="SCOPED_LINK_ESIGN")
        sig_local_path = party.get("local_signature_path")

        # Card outer frame
        self.set_draw_color(203, 213, 225)  # Slate 300
        self.set_fill_color(255, 255, 255)
        self.set_line_width(0.25)
        self.rect(x, y, w, h, style="DF")

        # Header bar (Slate 50)
        hdr_h = 6.5 if compact else 7.5
        self.set_fill_color(248, 250, 252)
        self.rect(x, y, w, hdr_h, style="DF")
        self.set_xy(x + 2.0, y + 0.8)
        self.set_font("Sarabun", "B", 9.0 if compact else 9.5)
        self.set_text_color(15, 23, 42)
        self.cell(w - 4.0, 5.0, header_label, align="C")

        # Signature PNG box
        sig_box_x = x + 10.0
        sig_box_y = y + hdr_h + 1.5
        sig_box_w = w - 20.0
        sig_box_h = 15.5 if compact else 20.0
        baseline_y = sig_box_y + sig_box_h + 1.0
        placed_sig = False

        if sig_local_path:
            p = Path(sig_local_path)
            if p.is_file():
                try:
                    self.draw_contained_image(
                        p,
                        box_x=sig_box_x,
                        box_y=sig_box_y,
                        box_w=sig_box_w,
                        box_h=sig_box_h,
                    )
                    placed_sig = True
                except Exception as exc:
                    logger.warning("Failed to embed signature image '%s': %s", p, exc)

        # Signature baseline
        self.set_draw_color(148, 163, 184)
        self.set_line_width(0.2)
        self.line(x + 12.0, baseline_y, x + w - 12.0, baseline_y)

        if not placed_sig:
            self.set_xy(x + 4.0, sig_box_y + (sig_box_h / 2.0) - 2.5)
            self.set_font("Sarabun", "", 8.2)
            self.set_text_color(148, 163, 184)
            if self.language_mode == "EN":
                placeholder = "(Electronically Signed)" if sign_status == "SIGNED" else "(Pending Signature)"
            else:
                placeholder = "(ลงนามอิเล็กทรอนิกส์แล้ว)" if sign_status == "SIGNED" else "(รอการลงนาม)"
            self.cell(w - 8.0, 5.0, placeholder, align="C")

        # Signer Name
        self.set_xy(x + 2.0, baseline_y + 1.2)
        self.set_font("Sarabun", "B", 9.0 if compact else 9.5)
        self.set_text_color(15, 23, 42)
        self.cell(w - 4.0, 5.0, f"( {signer_name} )", align="C")

        # Timestamp & IP audit metadata
        self.set_font("Sarabun", "", 7.5 if compact else 7.8)
        self.set_text_color(100, 116, 139)
        if sign_status == "SIGNED":
            if self.language_mode == "EN":
                ts_text = f"Signed: {format_en_datetime(signed_at)}"
                ip_text = f"IP: {signed_ip} | Auth: {verification}"
            else:
                ts_text = f"ลงนามเมื่อ: {format_thai_datetime(signed_at)}"
                ip_text = f"IP: {signed_ip} | ยืนยัน: {verification}"
        else:
            ts_text = "Status: Pending" if self.language_mode == "EN" else "สถานะ: รอการลงนาม"
            ip_text = "IP: -"

        self.set_xy(x + 2.0, baseline_y + 6.6)
        self.cell(w - 4.0, 4.2, ts_text, align="C")
        self.set_xy(x + 2.0, baseline_y + 11.0)
        self.cell(w - 4.0, 4.2, ip_text, align="C")
        self.set_text_color(15, 23, 42)

    # ------------------------------------------------------------------
    # Annex A: IDENTITY_OWNERSHIP (2 images per page, 1 col x 2 rows)
    # ------------------------------------------------------------------

    def render_annex_a(self, items: list[dict[str, Any]]) -> int:
        """Render Annex A on fresh pages with strictly 2 images per page (1x2)."""
        if not items:
            return 0

        ordered = sort_annex_a_attachments(items)
        pages_added = 0
        total = len(ordered)
        total_sheets = math.ceil(total / 2)
        gap_y = 5.5
        start_y = 33.0
        card_h = (FOOTER_TOP_LIMIT - start_y - gap_y) / 2.0  # ~119.75 mm

        for page_offset in range(0, total, 2):
            self.add_page()
            pages_added += 1
            batch = ordered[page_offset : page_offset + 2]

            if self.language_mode == "EN":
                a_title = f"Annex A: Identity & Ownership Documents (Sheet {pages_added}/{total_sheets})"
                a_subtitle = (
                    f"All copies are watermarked exclusively for Lease Agreement {self.contract_code}."
                )
            elif self.language_mode == "TH_EN":
                a_title = (
                    f"ภาคผนวก ก / Annex A: เอกสารแสดงตัวตนและกรรมสิทธิ์ ({pages_added}/{total_sheets})"
                )
                a_subtitle = (
                    f"ประทับลายน้ำสำหรับสัญญาเลขที่ {self.contract_code} เท่านั้น | "
                    f"Watermarked exclusively for Contract {self.contract_code}"
                )
            else:
                a_title = (
                    "ภาคผนวก ก: เอกสารแสดงตัวตนและหลักฐานกรรมสิทธิ์ "
                    f"(แผ่นที่ {pages_added}/{total_sheets})"
                )
                a_subtitle = (
                    "เอกสารทุกฉบับผ่านการประทับลายน้ำเพื่อใช้ประกอบสัญญาเช่าเลขที่ "
                    f"{self.contract_code} เท่านั้น"
                )
            self.draw_appendix_header(title=a_title, subtitle=a_subtitle)

            for slot_idx, att in enumerate(batch):
                item_num = page_offset + slot_idx + 1
                card_y = start_y + slot_idx * (card_h + gap_y)
                self._draw_annex_a_card(
                    att=att,
                    item_num=item_num,
                    total=total,
                    x=PAGE_MARGIN_L,
                    y=card_y,
                    w=CONTENT_WIDTH,
                    h=card_h,
                )

        return pages_added

    def _draw_annex_a_card(
        self,
        *,
        att: dict[str, Any],
        item_num: int,
        total: int,
        x: float,
        y: float,
        w: float,
        h: float,
    ) -> None:
        room_label = _format_room_label(att.get("room_tag"))
        cat_label = CATEGORY_LABELS.get("IDENTITY_OWNERSHIP", "เอกสารแสดงตัวตน / กรรมสิทธิ์")
        caption = _clean_text(att.get("caption"), default="-", max_len=MAX_CAPTION_CHARS)
        local_path = Path(str(att["local_path"]))

        pad = 3.0
        caption_area_h = 18.0
        frame_x = x + pad
        frame_y = y + pad
        frame_w = w - (pad * 2)
        frame_h = h - (pad * 2) - caption_area_h

        # Outer card border (Slate 300)
        self.set_draw_color(203, 213, 225)
        self.set_fill_color(255, 255, 255)
        self.set_line_width(0.25)
        self.rect(x, y, w, h, style="DF")

        # Matte Slate 50 background inside image frame
        self.set_fill_color(248, 250, 252)
        self.rect(frame_x, frame_y, frame_w, frame_h, style="F")

        # Image area (preserve exact aspect ratio, never crop)
        if local_path.is_file():
            self.draw_contained_image(
                local_path,
                box_x=frame_x + 1.5,
                box_y=frame_y + 1.5,
                box_w=frame_w - 3.0,
                box_h=frame_h - 3.0,
            )
        else:
            self.set_xy(frame_x, frame_y + frame_h / 2.0 - 3.0)
            self.set_font("Sarabun", "", 9.0)
            self.set_text_color(148, 163, 184)
            self.cell(frame_w, 6.0, "(ไม่พบไฟล์รูปภาพ)", align="C")

        # Bottom tag pill, document number, and bounded caption
        text_y = frame_y + frame_h + 2.0

        # Pill badge for document type
        self.set_font("Sarabun", "B", 8.0)
        self.set_fill_color(226, 232, 240)  # Slate 200
        self.set_text_color(30, 41, 59)  # Slate 800
        pill_w = min(frame_w - 65.0, self.get_string_width(room_label) + 5.0)
        self.set_xy(frame_x, text_y)
        self.cell(pill_w, 5.0, room_label, fill=True, align="C")

        # Subtle category label next to pill
        self.set_xy(frame_x + pill_w + 2.5, text_y)
        self.set_font("Sarabun", "", 8.0)
        self.set_text_color(100, 116, 139)  # Slate 500
        self.cell(frame_w - pill_w - 34.5, 5.0, f"หมวด: {cat_label}")

        # Document sequence counter (top-right of footer block)
        self.set_xy(frame_x + frame_w - 30.0, text_y)
        self.set_font("Sarabun", "B", 8.5)
        self.set_text_color(51, 65, 85)  # Slate 700
        self.cell(30.0, 5.0, f"เอกสารที่ {item_num}/{total}", align="R")

        # Caption (max 2 lines cleanly clipped)
        self.set_xy(frame_x, text_y + 6.0)
        self.set_font("Sarabun", "", 8.6)
        self.set_text_color(15, 23, 42)
        full_caption = f"คำอธิบาย: {caption}"
        cap_lines = self.multi_cell(
            frame_w,
            4.3,
            full_caption,
            wrapmode="CHAR",
            dry_run=True,
            output=MethodReturnValue.LINES,
        )
        clipped = cap_lines[:2]
        if len(cap_lines) > 2 and clipped:
            clipped[-1] = clipped[-1][:-1].rstrip() + "…"
        self.multi_cell(frame_w, 4.3, "\n".join(clipped), wrapmode="CHAR")
        self.set_text_color(15, 23, 42)

    # ------------------------------------------------------------------
    # Annex B: CHECKIN_CONDITION + INVENTORY (4 images per page, 2x2)
    # ------------------------------------------------------------------

    def render_annex_b(self, items: list[dict[str, Any]]) -> int:
        """Render Annex B on fresh pages with strictly 4 images per page (2x2)."""
        if not items:
            return 0

        ordered = sort_annex_b_attachments(items)
        pages_added = 0
        total = len(ordered)
        total_sheets = math.ceil(total / 4)

        gap_x = 6.0
        gap_y = 5.5
        start_y = 33.0
        card_w = (CONTENT_WIDTH - gap_x) / 2.0  # 87.0 mm
        card_h = (FOOTER_TOP_LIMIT - start_y - gap_y) / 2.0  # ~119.75 mm

        for page_offset in range(0, total, 4):
            self.add_page()
            pages_added += 1
            batch = ordered[page_offset : page_offset + 4]

            if self.language_mode == "EN":
                b_title = (
                    f"Annex B: Check-In Condition, Utility Meters & Inventory "
                    f"(Sheet {pages_added}/{total_sheets})"
                )
                b_subtitle = "Photographic record of initial water/electric meters, room condition, and inventory."
            elif self.language_mode == "TH_EN":
                b_title = (
                    f"ภาคผนวก ข / Annex B: สภาพทรัพย์สิน มิเตอร์น้ำ-ไฟ และอุปกรณ์ "
                    f"({pages_added}/{total_sheets})"
                )
                b_subtitle = (
                    "ภาพถ่ายมิเตอร์น้ำ-ไฟ สภาพห้อง และรายการอุปกรณ์ | "
                    "Initial meters, room condition & inventory photos"
                )
            else:
                b_title = (
                    "ภาคผนวก ข: บันทึกสภาพทรัพย์สิน มิเตอร์น้ำ-ไฟ และรายการอุปกรณ์ "
                    f"(แผ่นที่ {pages_added}/{total_sheets})"
                )
                b_subtitle = "บันทึกภาพถ่ายเลขมิเตอร์ สภาพห้อง และเฟอร์นิเจอร์ ณ วันตรวจรับทรัพย์สินก่อนเข้าอยู่"
            self.draw_appendix_header(title=b_title, subtitle=b_subtitle)

            for slot_idx, att in enumerate(batch):
                seq_no = page_offset + slot_idx + 1
                row = slot_idx // 2
                col = slot_idx % 2
                card_x = PAGE_MARGIN_L + col * (card_w + gap_x)
                card_y = start_y + row * (card_h + gap_y)
                self._draw_annex_b_card(
                    att=att,
                    seq_no=seq_no,
                    x=card_x,
                    y=card_y,
                    w=card_w,
                    h=card_h,
                )

        return pages_added

    def _draw_annex_b_card(
        self,
        *,
        att: dict[str, Any],
        seq_no: int,
        x: float,
        y: float,
        w: float,
        h: float,
    ) -> None:
        cat = str(att.get("category") or "CHECKIN_CONDITION").upper()
        cat_label = CATEGORY_LABELS.get(cat, cat)
        raw_room = str(att.get("room_tag") or "").strip()
        is_meter = raw_room.upper() in {"METER_WATER", "METER_ELECTRIC"}
        room_label = _format_room_label(raw_room)
        caption = _clean_text(att.get("caption"), default="-", max_len=MAX_CAPTION_CHARS)
        local_path = Path(str(att["local_path"]))

        pad = 2.5
        caption_area_h = 24.0
        frame_x = x + pad
        frame_y = y + pad
        frame_w = w - (pad * 2)
        frame_h = h - (pad * 2) - caption_area_h

        # Card outer frame (Slate 300)
        self.set_draw_color(203, 213, 225)
        self.set_fill_color(255, 255, 255)
        self.set_line_width(0.25)
        self.rect(x, y, w, h, style="DF")

        # Matte Slate 50 frame behind image (object-fit: contain, zero cropping)
        self.set_fill_color(248, 250, 252)
        self.rect(frame_x, frame_y, frame_w, frame_h, style="F")

        if local_path.is_file():
            self.draw_contained_image(
                local_path,
                box_x=frame_x + 1.0,
                box_y=frame_y + 1.0,
                box_w=frame_w - 2.0,
                box_h=frame_h - 2.0,
            )
        else:
            self.set_xy(frame_x, frame_y + frame_h / 2.0 - 3.0)
            self.set_font("Sarabun", "", 8.5)
            self.set_text_color(148, 163, 184)
            self.cell(frame_w, 6.0, "(ไม่พบไฟล์รูปภาพ)", align="C")

        # Bottom metadata block: Tag pill + sequence number, category, bounded caption
        text_y = frame_y + frame_h + 1.8

        # Room tag pill (soft blue highlight for meters, Slate 200 for rooms/inventory)
        self.set_font("Sarabun", "B", 7.6)
        if is_meter:
            self.set_fill_color(219, 234, 254)
            self.set_text_color(30, 64, 175)
        else:
            self.set_fill_color(226, 232, 240)
            self.set_text_color(30, 41, 59)

        short_room = _clean_text(room_label, default="ทั่วไป", max_len=36)
        pill_w = min(frame_w - 18.0, self.get_string_width(short_room) + 4.5)
        self.set_xy(frame_x, text_y)
        self.cell(pill_w, 4.8, short_room, fill=True, align="C")

        # Sequence label on right
        self.set_xy(frame_x + frame_w - 17.5, text_y)
        self.set_font("Sarabun", "B", 8.2)
        self.set_text_color(51, 65, 85)  # Slate 700
        self.cell(17.5, 4.8, f"รูปที่ {seq_no}", align="R")

        # Category line
        self.set_xy(frame_x, text_y + 5.6)
        self.set_font("Sarabun", "", 7.5)
        self.set_text_color(100, 116, 139)  # Slate 500
        self.cell(frame_w, 3.8, f"หมวด: {cat_label}")

        # Caption (max 3 lines cleanly clipped)
        self.set_xy(frame_x, text_y + 9.8)
        self.set_font("Sarabun", "", 8.0)
        self.set_text_color(15, 23, 42)
        cap_lines = self.multi_cell(
            frame_w,
            4.0,
            caption,
            wrapmode="CHAR",
            dry_run=True,
            output=MethodReturnValue.LINES,
        )
        clipped = cap_lines[:3]
        if len(cap_lines) > 3 and clipped:
            clipped[-1] = clipped[-1][:-1].rstrip() + "…"
        self.multi_cell(frame_w, 4.0, "\n".join(clipped), wrapmode="CHAR")
        self.set_text_color(15, 23, 42)


# ---------------------------------------------------------------------------
# Main Contract Content Rendering Helpers
# ---------------------------------------------------------------------------


def _build_property_rows(prop: dict[str, Any]) -> list[tuple[str, str]]:
    prop_type = str(prop.get("property_type") or "CONDO").upper()
    specs = prop.get("property_specs") or {}
    if not isinstance(specs, dict):
        specs = {}

    rows: list[tuple[str, str]] = [
        ("ประเภททรัพย์สิน", PROPERTY_TYPE_LABELS.get(prop_type, prop_type)),
        ("ชื่อโครงการ / หมู่บ้าน", _clean_text(prop.get("project_name"), default="-")),
        ("ที่ตั้งทรัพย์สิน", _format_full_address(prop)),
    ]

    if prop_type == "CONDO":
        area_sqm = specs.get("area_sqm")
        unit_no = specs.get("unit_number") if specs.get("unit_number") not in (None, "") else specs.get("room_no")
        parking = specs.get("parking_slot")
        if parking in (None, "") and specs.get("parking_slots") not in (None, ""):
            parking = f"{specs.get('parking_slots')} คัน"
        rows.extend(
            [
                ("อาคาร / ตึก", _clean_text(specs.get("building"), default="-")),
                ("ชั้นที่", _clean_text(specs.get("floor"), default="-")),
                ("เลขที่ห้องชุด", _clean_text(unit_no, default="-")),
                (
                    "พื้นที่ใช้สอย",
                    f"{area_sqm} ตารางเมตร" if area_sqm not in (None, "") else "-",
                ),
                ("สิทธิ์ / เลขที่จอดรถ", _clean_text(parking, default="-")),
            ]
        )
    elif prop_type in {"HOUSE", "TOWNHOME"}:
        house_no = specs.get("house_number") if specs.get("house_number") not in (None, "") else specs.get("house_no")
        area_sqw = specs.get("area_sqw") if specs.get("area_sqw") not in (None, "") else specs.get("land_area_sqw")
        rows.extend(
            [
                ("บ้านเลขที่", _clean_text(house_no, default="-")),
                ("เลขที่โฉนดที่ดิน", _clean_text(specs.get("title_deed_no"), default="-")),
                (
                    "ขนาดที่ดิน",
                    f"{area_sqw} ตารางวา" if area_sqw not in (None, "") else "-",
                ),
            ]
        )
        if "pet_allowed" in specs and specs.get("pet_allowed") is not None:
            rows.append(("การเลี้ยงสัตว์", "อนุญาต" if specs.get("pet_allowed") else "ไม่อนุญาต"))

    return rows


def _build_property_rows_en(prop: dict[str, Any]) -> list[tuple[str, str]]:
    prop_type = str(prop.get("property_type") or "CONDO").upper()
    specs = prop.get("property_specs") or {}
    if not isinstance(specs, dict):
        specs = {}

    project_en = specs.get("project_name_en") or prop.get("project_name")
    rows: list[tuple[str, str]] = [
        ("Property Type", PROPERTY_TYPE_LABELS_EN.get(prop_type, prop_type)),
        ("Project / Village", _clean_text(project_en, default="-")),
        ("Property Address", _format_full_address_en(prop)),
    ]

    if prop_type == "CONDO":
        area_sqm = specs.get("area_sqm")
        unit_no = specs.get("unit_number") if specs.get("unit_number") not in (None, "") else specs.get("room_no")
        building_en = specs.get("building_en") or specs.get("building")
        parking = specs.get("parking_slot_en") or specs.get("parking_slot")
        if parking in (None, "") and specs.get("parking_slots") not in (None, ""):
            parking = f"{specs.get('parking_slots')} slot(s)"
        rows.extend(
            [
                ("Building / Tower", _clean_text(building_en, default="-")),
                ("Floor", _clean_text(specs.get("floor"), default="-")),
                ("Unit Number", _clean_text(unit_no, default="-")),
                ("Usable Area", f"{area_sqm} sq.m." if area_sqm not in (None, "") else "-"),
                ("Parking Entitlement", _clean_text(parking, default="-")),
            ]
        )
    elif prop_type in {"HOUSE", "TOWNHOME"}:
        house_no = specs.get("house_number") if specs.get("house_number") not in (None, "") else specs.get("house_no")
        area_sqw = specs.get("area_sqw") if specs.get("area_sqw") not in (None, "") else specs.get("land_area_sqw")
        rows.extend(
            [
                ("House Number", _clean_text(house_no, default="-")),
                ("Title Deed No.", _clean_text(specs.get("title_deed_no"), default="-")),
                ("Land Area", f"{area_sqw} sq.wah" if area_sqw not in (None, "") else "-"),
            ]
        )
        if "pet_allowed" in specs and specs.get("pet_allowed") is not None:
            rows.append(("Pets", "Allowed" if specs.get("pet_allowed") else "Not Allowed"))

    return rows


def _build_booking_property_rows(
    prop: dict[str, Any],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Build compact paired (TH, EN) property rows preserving all key specs for 1-2 page Booking PDFs."""
    prop_type = str(prop.get("property_type") or "CONDO").upper()
    specs = prop.get("property_specs") or {}
    if not isinstance(specs, dict):
        specs = {}

    project_th = _clean_text(prop.get("project_name"), default="-")
    project_en = _clean_text(specs.get("project_name_en") or prop.get("project_name"), default="-")
    addr_th = _format_full_address(prop)
    addr_en = _format_full_address_en(prop)

    if prop_type == "CONDO":
        unit_no = specs.get("unit_number") if specs.get("unit_number") not in (None, "") else specs.get("room_no")
        area_sqm = specs.get("area_sqm")
        parking_th = specs.get("parking_slot") or (
            f"{specs.get('parking_slots')} คัน" if specs.get("parking_slots") not in (None, "") else None
        )
        parking_en = specs.get("parking_slot_en") or specs.get("parking_slot") or (
            f"{specs.get('parking_slots')} slot(s)" if specs.get("parking_slots") not in (None, "") else None
        )
        raw_bldg_th = str(specs.get("building") or "").strip()
        raw_bldg_en = str(specs.get("building_en") or specs.get("building") or "").strip()
        bldg_th_str = (
            raw_bldg_th
            if (not raw_bldg_th or raw_bldg_th.startswith(("อาคาร", "ตึก")))
            else f"อาคาร {raw_bldg_th}"
        )
        bldg_en_str = (
            raw_bldg_en
            if (not raw_bldg_en or raw_bldg_en.lower().startswith(("tower", "building", "bldg")))
            else f"Bldg {raw_bldg_en}"
        )
        spec_parts_th = [
            bldg_th_str,
            f"ชั้น {specs['floor']}" if specs.get("floor") not in (None, "") else "",
            f"ห้อง {unit_no}" if unit_no not in (None, "") else "",
            f"พื้นที่ {area_sqm} ตร.ม." if area_sqm not in (None, "") else "",
            f"จอดรถ {parking_th}" if parking_th not in (None, "") else "",
        ]
        spec_parts_en = [
            bldg_en_str,
            f"Floor {specs['floor']}" if specs.get("floor") not in (None, "") else "",
            f"Unit {unit_no}" if unit_no not in (None, "") else "",
            f"{area_sqm} sq.m." if area_sqm not in (None, "") else "",
            f"Parking {parking_en}" if parking_en not in (None, "") else "",
        ]
        spec_th = " | ".join(p for p in spec_parts_th if p) or "-"
        spec_en = " | ".join(p for p in spec_parts_en if p) or "-"
    else:
        house_no = specs.get("house_number") if specs.get("house_number") not in (None, "") else specs.get("house_no")
        area_sqw = specs.get("area_sqw") if specs.get("area_sqw") not in (None, "") else specs.get("land_area_sqw")
        spec_parts_th = [
            f"บ้านเลขที่ {house_no}" if house_no not in (None, "") else "",
            f"โฉนดเลขที่ {specs['title_deed_no']}" if specs.get("title_deed_no") not in (None, "") else "",
            f"ที่ดิน {area_sqw} ตร.ว." if area_sqw not in (None, "") else "",
        ]
        spec_parts_en = [
            f"House No. {house_no}" if house_no not in (None, "") else "",
            f"Title Deed {specs['title_deed_no']}" if specs.get("title_deed_no") not in (None, "") else "",
            f"Land {area_sqw} sq.wah" if area_sqw not in (None, "") else "",
        ]
        spec_th = " | ".join(p for p in spec_parts_th if p) or "-"
        spec_en = " | ".join(p for p in spec_parts_en if p) or "-"

    th_rows = [
        ("โครงการ / ทรัพย์สิน", f"{project_th} ({PROPERTY_TYPE_LABELS.get(prop_type, prop_type)})"),
        ("รายละเอียดห้อง / แปลง", spec_th),
        ("ที่ตั้งทรัพย์สิน", addr_th),
    ]
    en_rows = [
        ("Project / Property", f"{project_en} ({PROPERTY_TYPE_LABELS_EN.get(prop_type, prop_type)})"),
        ("Unit / Plot Specs", spec_en),
        ("Property Address", addr_en),
    ]
    return th_rows, en_rows


def _extract_booking_credit(contract: dict[str, Any]) -> dict[str, Any] | None:
    terms = contract.get("terms_snapshot") or {}
    if isinstance(terms, dict):
        for key in ("booking_deduction", "booking_credit"):
            credit = terms.get(key)
            if isinstance(credit, dict):
                amt = credit.get("verified_booking_amount")
                if amt is None:
                    amt = credit.get("booking_amount")
                if amt is not None:
                    return {
                        "source_booking_code": credit.get("source_booking_code")
                        or credit.get("source_booking_no")
                        or contract.get("source_booking_code")
                        or contract.get("source_booking_no"),
                        "verified_booking_amount": amt,
                        "net_movein_payable": credit.get("net_movein_payable"),
                    }
    if contract.get("source_booking_id") and contract.get("booking_amount") is not None:
        return {
            "source_booking_code": contract.get("source_booking_code")
            or contract.get("source_booking_no")
            or str(contract.get("source_booking_id"))[:8].upper(),
            "verified_booking_amount": contract.get("booking_amount"),
            "net_movein_payable": None,
        }
    return None


def _build_financial_and_meter_rows(contract: dict[str, Any]) -> list[tuple[str, str]]:
    monthly_rent = Decimal(str(contract.get("monthly_rent") or 0))
    security_deposit = Decimal(str(contract.get("security_deposit") or 0))
    advance_rent = Decimal(str(contract.get("advance_rent") or 0))
    total_movein = security_deposit + advance_rent
    due_day = contract.get("payment_due_day", 5)

    rows: list[tuple[str, str]] = [
        (
            "ระยะเวลาการเช่า",
            f"ตั้งแต่วันที่ {format_thai_date(contract.get('start_date'))} "
            f"ถึงวันที่ {format_thai_date(contract.get('end_date'))}",
        ),
        ("อัตราค่าเช่ารายเดือน", format_baht(monthly_rent)),
        ("เงินประกันความเสียหาย", format_baht(security_deposit)),
        ("ค่าเช่าล่วงหน้า", format_baht(advance_rent)),
        ("รวมยอดชำระ ณ วันทำสัญญา", format_baht(total_movein)),
    ]

    credit = _extract_booking_credit(contract)
    if credit is not None:
        booking_no = _clean_text(credit.get("source_booking_code") or credit.get("source_booking_no"), default="-")
        credit_amt = Decimal(str(credit.get("verified_booking_amount") or 0))
        net_payable = Decimal(
            str(
                credit.get("net_movein_payable")
                if credit.get("net_movein_payable") is not None
                else max(Decimal("0"), total_movein - credit_amt)
            )
        )
        rows.append(
            (
                f"หักเงินจอง ({booking_no})",
                f"หักเงินจองที่ชำระแล้วตามใบจองเลขที่ {booking_no} (-{format_baht(credit_amt)})",
            )
        )
        rows.append(("คงเหลือชำระวันเข้าอยู่", format_baht(net_payable)))

    rows.append(("กำหนดชำระค่าเช่าประจำเดือน", f"ภายในวันที่ {due_day} ของทุกเดือน"))

    util = contract.get("utility_rates") or {}
    if isinstance(util, dict):
        water_rate = util.get("water_rate") or util.get("water_per_unit") or util.get("water")
        electric_rate = (
            util.get("electric_rate")
            or util.get("electric_per_unit")
            or util.get("electricity_rate")
            or util.get("electric")
        )
        water_meter = (
            util.get("initial_water_meter")
            or util.get("water_meter_start")
            or util.get("water_meter")
        )
        electric_meter = (
            util.get("initial_electric_meter")
            or util.get("electric_meter_start")
            or util.get("electric_meter")
        )

        rows.append(
            (
                "อัตราค่าน้ำประปา",
                _clean_text(water_rate, default="ตามใบแจ้งหนี้การประปา / นิติบุคคล"),
            )
        )
        rows.append(
            (
                "เลขมิเตอร์น้ำประปาตั้งต้น",
                _clean_text(water_meter, default="ตามภาพถ่ายในภาคผนวก ข"),
            )
        )
        rows.append(
            (
                "อัตราค่าไฟฟ้า",
                _clean_text(electric_rate, default="ตามใบแจ้งหนี้การไฟฟ้าฯ"),
            )
        )
        rows.append(
            (
                "เลขมิเตอร์ไฟฟ้าตั้งต้น",
                _clean_text(electric_meter, default="ตามภาพถ่ายในภาคผนวก ข"),
            )
        )

        handled_keys = {
            "water_rate",
            "water_per_unit",
            "water",
            "electric_rate",
            "electric_per_unit",
            "electricity_rate",
            "electric",
            "initial_water_meter",
            "water_meter_start",
            "water_meter",
            "initial_electric_meter",
            "electric_meter_start",
            "electric_meter",
        }
        for key, val in util.items():
            if key not in handled_keys and val not in (None, ""):
                rows.append((f"ค่าบริการเพิ่มเติม ({key})", _clean_text(val)))

    return rows


def _build_financial_and_meter_rows_en(contract: dict[str, Any]) -> list[tuple[str, str]]:
    monthly_rent = Decimal(str(contract.get("monthly_rent") or 0))
    security_deposit = Decimal(str(contract.get("security_deposit") or 0))
    advance_rent = Decimal(str(contract.get("advance_rent") or 0))
    total_movein = security_deposit + advance_rent
    due_day = contract.get("payment_due_day", 5)

    rows: list[tuple[str, str]] = [
        (
            "Lease Term",
            f"From {format_en_date(contract.get('start_date'))} "
            f"to {format_en_date(contract.get('end_date'))}",
        ),
        ("Monthly Rent", format_thb_en(monthly_rent)),
        ("Security Deposit", format_thb_en(security_deposit)),
        ("Advance Rent", format_thb_en(advance_rent)),
        ("Gross Move-In Amount", format_thb_en(total_movein)),
    ]

    credit = _extract_booking_credit(contract)
    if credit is not None:
        booking_no = _clean_text(credit.get("source_booking_code") or credit.get("source_booking_no"), default="-")
        credit_amt = Decimal(str(credit.get("verified_booking_amount") or 0))
        net_payable = Decimal(
            str(
                credit.get("net_movein_payable")
                if credit.get("net_movein_payable") is not None
                else max(Decimal("0"), total_movein - credit_amt)
            )
        )
        rows.append(
            (
                f"Less: Booking Deposit ({booking_no})",
                f"-{format_thb_en(credit_amt)}",
            )
        )
        rows.append(("Net Move-In Payable", format_thb_en(net_payable)))

    rows.append(("Monthly Payment Due", f"On or before day {due_day} of each month"))

    util = contract.get("utility_rates") or {}
    if isinstance(util, dict):
        water_rate = util.get("water_rate") or util.get("water_per_unit") or util.get("water")
        electric_rate = (
            util.get("electric_rate")
            or util.get("electric_per_unit")
            or util.get("electricity_rate")
            or util.get("electric")
        )
        water_meter = (
            util.get("initial_water_meter")
            or util.get("water_meter_start")
            or util.get("water_meter")
        )
        electric_meter = (
            util.get("initial_electric_meter")
            or util.get("electric_meter_start")
            or util.get("electric_meter")
        )
        rows.append(("Water Utility Rate", _clean_text(water_rate, default="Per official / juristic invoice")))
        rows.append(("Initial Water Meter", _clean_text(water_meter, default="As recorded in Annex B")))
        rows.append(("Electricity Rate", _clean_text(electric_rate, default="Per MEA / PEA official invoice")))
        rows.append(("Initial Electric Meter", _clean_text(electric_meter, default="As recorded in Annex B")))

        handled_keys = {
            "water_rate", "water_per_unit", "water",
            "electric_rate", "electric_per_unit", "electricity_rate", "electric",
            "initial_water_meter", "water_meter_start", "water_meter",
            "initial_electric_meter", "electric_meter_start", "electric_meter",
        }
        for key, val in util.items():
            if key not in handled_keys and val not in (None, ""):
                rows.append((f"Additional Fee ({key})", _clean_text(val)))

    return rows


def _is_truthy_clause_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return value > 0
    if isinstance(value, str):
        cleaned = value.strip().lower()
        return cleaned not in {"", "0", "false", "no", "off", "none"}
    if isinstance(value, dict):
        if "enabled" in value:
            return _is_truthy_clause_flag(value["enabled"])
        return bool(value)
    return False


def _format_late_fee_rate(value: Any) -> tuple[str, str] | None:
    """Parse daily late fee from numeric, string, or dict into (th_rate, en_rate)."""
    if value in (None, "", False):
        return None
    raw_amount: Any = value
    grace_days: int | None = None
    if isinstance(value, dict):
        if "enabled" in value and not _is_truthy_clause_flag(value["enabled"]):
            return None
        raw_amount = (
            value.get("daily_amount")
            or value.get("amount_per_day")
            or value.get("amount")
            or value.get("rate")
        )
        raw_grace = value.get("grace_days")
        if isinstance(raw_grace, int) and raw_grace > 0:
            grace_days = raw_grace
    if raw_amount in (None, "", False):
        return None
    try:
        dec = Decimal(str(raw_amount))
        if dec <= Decimal("0"):
            return None
        rate_th = f"{dec:,.2f} บาท/วัน"
        rate_en = f"{dec:,.2f} THB/day"
    except (InvalidOperation, ValueError):
        cleaned = _clean_text(raw_amount, default="")
        if not cleaned:
            return None
        rate_th = cleaned
        rate_en = cleaned

    if grace_days:
        rate_th = f"{rate_th} (หลังพ้นระยะผ่อนผัน {grace_days} วัน)"
        rate_en = f"{rate_en} (after a {grace_days}-day grace period)"
    return rate_th, rate_en


def _build_contract_clauses_paired(contract: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Build 1-to-1 aligned (TH clauses, EN clauses) including bilingual optional clauses from terms_snapshot."""
    is_ocpb = bool(contract.get("is_business_operator"))
    due_day = contract.get("payment_due_day", 5)

    th_clauses = [
        "1. วัตถุประสงค์การเช่า: ผู้เช่าตกลงเช่าทรัพย์สินตามรายละเอียดในสัญญานี้เพื่อใช้เป็นที่อยู่อาศัยเท่านั้น และจะไม่นำทรัพย์สินออกให้เช่าช่วงหรือโอนสิทธิการเช่าให้บุคคลภายนอกโดยไม่ได้รับความยินยอมเป็นลายลักษณ์อักษรจากผู้ให้เช่า",
        f"2. การชำระค่าเช่าและค่าสาธารณูปโภค: ผู้เช่าตกลงชำระค่าเช่ารายเดือนภายในวันที่ {due_day} ของทุกเดือน พร้อมชำระค่าน้ำประปา ค่าไฟฟ้า และค่าบริการสาธารณูปโภคตามอัตราและเลขมิเตอร์ตั้งต้นที่ระบุไว้ในสัญญานี้",
        (
            "3. เงินประกันความเสียหาย (ตามเกณฑ์ สคบ.): ผู้ให้เช่าจะคืนเงินประกันให้แก่ผู้เช่าทันทีเมื่อสิ้นสุดสัญญา หรือภายใน 7 วันนับแต่วันที่ผู้เช่าส่งมอบทรัพย์สินคืนในสภาพเรียบร้อย หากมีความเสียหายเกินกว่าการใช้งานตามปกติ ผู้ให้เช่ามีสิทธิหักค่าเสียหายตามจริงพร้อมแสดงหลักฐาน"
            if is_ocpb
            else "3. เงินประกันความเสียหาย: เงินประกันความเสียหายมีไว้เพื่อเป็นประกันการปฏิบัติตามสัญญาและค่าเสียหายที่เกิดจากการใช้ทรัพย์สินของผู้เช่า ผู้ให้เช่าจะคืนเงินประกันหลังหักค่าใช้จ่ายค้างชำระและค่าซ่อมแซมตามจริงเมื่อสิ้นสุดสัญญา"
        ),
        "4. การดูแลรักษาทรัพย์สิน: ผู้เช่าต้องดูแลรักษาทรัพย์สิน เฟอร์นิเจอร์ และเครื่องใช้ไฟฟ้าให้อยู่ในสภาพดีเสมือนวิญญูชนดูแลทรัพย์สินของตนเอง ห้ามดัดแปลงต่อเติมโครงสร้างโดยไม่ได้รับอนุญาตเป็นลายลักษณ์อักษรจากผู้ให้เช่า",
        "5. การส่งมอบทรัพย์สินคืน: เมื่อครบกำหนดระยะเวลาการเช่าหรือเมื่อมีการบอกเลิกสัญญา ผู้เช่าต้องส่งมอบทรัพย์สินพร้อมกุญแจ คีย์การ์ด และอุปกรณ์ทั้งหมดคืนในสภาพเรียบร้อยตามบันทึกภาพถ่ายวันเข้าอยู่",
        "6. เอกสารแนบท้ายสัญญา: ภาคผนวก ก (เอกสารแสดงตัวตนและหลักฐานกรรมสิทธิ์) และภาคผนวก ข (ภาพถ่ายสภาพทรัพย์สิน มิเตอร์น้ำ-ไฟ และรายการทรัพย์สิน) ถือเป็นส่วนหนึ่งของสัญญาเช่าฉบับนี้และมีผลผูกพันคู่สัญญาทุกฝ่าย",
    ]
    en_clauses = [
        "1. Purpose of Lease: The Tenant agrees to lease the Premises strictly for residential purposes and shall not sublease or assign any leasehold right to third parties without the prior written consent of the Landlord.",
        f"2. Rent & Utilities: The Tenant agrees to pay the monthly rent on or before day {due_day} of each month, together with water, electricity, and applicable utility charges based on the initial meter readings stated herein.",
        (
            "3. Security Deposit (OCPB Compliant): The Landlord shall refund the security deposit immediately upon termination or within 7 days after handover in good order, less documented actual costs for damages beyond normal wear and tear."
            if is_ocpb
            else "3. Security Deposit: The security deposit secures performance of this Agreement and shall be refunded upon termination after deducting unpaid obligations and actual repair costs beyond normal wear and tear."
        ),
        "4. Care of Premises: The Tenant shall maintain the Premises, furniture, and appliances with reasonable care and shall not make structural alterations without the Landlord's prior written approval.",
        "5. Handover & Return: Upon expiration or termination, the Tenant shall return the Premises together with all keys, keycards, and inventory in good condition consistent with the check-in condition record.",
        "6. Annexes: Annex A (Identity & Ownership Documents) and Annex B (Check-in Condition, Utility Meters & Inventory) form an integral and legally binding part of this Lease Agreement.",
    ]

    terms_snapshot = contract.get("terms_snapshot") or {}
    if not isinstance(terms_snapshot, dict):
        return th_clauses, en_clauses

    def _append_pair(th_body: str, en_body: str) -> None:
        num = len(th_clauses) + 1
        th_clauses.append(f"{num}. {th_body}")
        en_clauses.append(f"{num}. {en_body}")

    # Optional Clause A: TM.30 Foreign National Residence Notification
    tm30_val = next(
        (
            terms_snapshot[k]
            for k in ("tm30_required", "include_tm30", "tm30_clause", "tm30")
            if k in terms_snapshot and _is_truthy_clause_flag(terms_snapshot[k])
        ),
        None,
    )
    if tm30_val is not None:
        custom_th = ""
        custom_en = ""
        if isinstance(tm30_val, str) and tm30_val.strip().lower() not in {"true", "yes", "1", "on"}:
            custom_th = f" ({_clean_text(tm30_val)})"
            custom_en = f" ({_clean_text(terms_snapshot.get('tm30_clause_en') or tm30_val)})"
        elif isinstance(tm30_val, dict):
            if tm30_val.get("note"):
                custom_th = f" ({_clean_text(tm30_val.get('note'))})"
            if tm30_val.get("note_en") or tm30_val.get("note"):
                custom_en = f" ({_clean_text(tm30_val.get('note_en') or tm30_val.get('note'))})"
        _append_pair(
            "การแจ้งที่พักคนต่างด้าว (ตม.30 / TM.30): กรณีผู้เช่าหรือผู้พักอาศัยเป็นคนต่างด้าว ผู้เช่าตกลงส่งมอบสำเนาหนังสือเดินทางและข้อมูลการเดินทางเข้าประเทศให้แก่ผู้ให้เช่าภายใน 24 ชั่วโมงนับแต่วันเข้าพัก เพื่อให้ผู้ให้เช่าดำเนินการแจ้งที่พักอาศัยต่อสำนักงานตรวจคนเข้าเมือง (แบบ ตม.30) ตามพระราชบัญญัติคนเข้าเมือง พ.ศ. 2522"
            + custom_th,
            "Foreign National Residence Notification (TM.30): Where the Tenant or any occupant is a foreign national, the Tenant agrees to provide passport copies and arrival details to the Landlord within 24 hours of check-in so the Landlord can file the TM.30 residence notification with the Thai Immigration Bureau under the Immigration Act B.E. 2522."
            + custom_en,
        )

    # Optional Clause B: Daily Late Payment Fee
    late_fee_raw = next(
        (
            terms_snapshot[k]
            for k in (
                "late_fee_per_day",
                "daily_late_fee",
                "late_payment_fee_per_day",
                "late_fee_daily",
                "late_fee_baht_per_day",
                "late_fee",
            )
            if k in terms_snapshot and terms_snapshot[k] not in (None, "", False)
        ),
        None,
    )
    late_fee_parsed = _format_late_fee_rate(late_fee_raw)
    if late_fee_parsed is not None:
        rate_th, rate_en = late_fee_parsed
        grace_top = terms_snapshot.get("late_fee_grace_days")
        if isinstance(grace_top, int) and grace_top > 0 and "ผ่อนผัน" not in rate_th:
            rate_th = f"{rate_th} (หลังพ้นระยะผ่อนผัน {grace_top} วัน)"
            rate_en = f"{rate_en} (after a {grace_top}-day grace period)"
        _append_pair(
            f"ค่าปรับชำระค่าเช่าล่าช้ารายวัน: หากผู้เช่าไม่ชำระค่าเช่าภายในกำหนดวันที่ {due_day} ของเดือน ผู้เช่าตกลงชำระค่าปรับล่าช้ารายวันในอัตราวันละ {rate_th} นับแต่วันถัดจากวันครบกำหนดชำระจนกว่าจะชำระครบถ้วน",
            f"Daily Late Payment Fee: If the Tenant fails to pay rent on or before day {due_day} of the month, the Tenant agrees to pay a daily late payment fee at the rate of {rate_en} starting from the day after the due date until paid in full.",
        )

    # Optional Clause C: Prohibition on Short-Term Subleasing (< 30 Days)
    short_term_val = next(
        (
            terms_snapshot[k]
            for k in (
                "no_short_term_sublease",
                "prohibit_short_term_sublease",
                "ban_short_term_rental",
                "short_term_sublease_ban",
                "no_airbnb",
            )
            if k in terms_snapshot and _is_truthy_clause_flag(terms_snapshot[k])
        ),
        None,
    )
    if short_term_val is not None:
        _append_pair(
            "ข้อห้ามการให้เช่าช่วงระยะสั้นต่ำกว่า 30 วัน: ห้ามผู้เช่านำทรัพย์สินออกให้เช่าช่วงรายวันหรือระยะสั้นต่ำกว่า 30 วัน รวมถึงการนำออกประกาศให้เช่าผ่านแพลตฟอร์มที่พักระยะสั้น (เช่น Airbnb หรือบริการลักษณะเดียวกัน) โดยเด็ดขาด หากฝ่าฝืนถือเป็นการผิดสัญญาอย่างร้ายแรงและอาจขัดต่อพระราชบัญญัติโรงแรม พ.ศ. 2547 ผู้ให้เช่ามีสิทธิบอกเลิกสัญญาและริบเงินประกันได้ทันที",
            "Prohibition on Short-Term Subleasing (Less Than 30 Days): The Tenant is strictly prohibited from subleasing or listing the Premises for daily or short-term stays of less than 30 days, including via short-term rental platforms (such as Airbnb or similar services). Any breach constitutes a material default and potential violation of the Hotel Act B.E. 2547, entitling the Landlord to terminate this Agreement immediately and forfeit the security deposit.",
        )

    # Extra custom clauses (paired if clauses_en supplied)
    extra_clauses = terms_snapshot.get("clauses")
    extra_clauses_en = terms_snapshot.get("clauses_en")
    if isinstance(extra_clauses, list):
        for idx, item in enumerate(extra_clauses):
            cleaned_th = _clean_text(item, default="")
            if not cleaned_th:
                continue
            cleaned_en = ""
            if isinstance(extra_clauses_en, list) and idx < len(extra_clauses_en):
                cleaned_en = _clean_text(extra_clauses_en[idx], default="")
            _append_pair(cleaned_th, cleaned_en or cleaned_th)

    for key, en_key, title_th, title_en in (
        ("special_terms", "special_terms_en", "ข้อตกลงเพิ่มเติม", "Special Terms"),
        ("house_rules", "house_rules_en", "ระเบียบการอยู่อาศัย", "House Rules"),
        ("notes", "notes_en", "หมายเหตุเพิ่มเติม", "Additional Notes"),
    ):
        val_th = terms_snapshot.get(key)
        val_en = terms_snapshot.get(en_key)
        if val_th not in (None, "", []) or val_en not in (None, "", []):
            joined_th = (
                "; ".join(_clean_text(v, default="") for v in val_th if v)
                if isinstance(val_th, list)
                else _clean_text(val_th, default="")
            )
            joined_en = (
                "; ".join(_clean_text(v, default="") for v in val_en if v)
                if isinstance(val_en, list)
                else _clean_text(val_en, default="")
            )
            if joined_th or joined_en:
                _append_pair(
                    f"{title_th}: {joined_th or joined_en}",
                    f"{title_en}: {joined_en or joined_th}",
                )

    return th_clauses, en_clauses


def _build_contract_clauses(contract: dict[str, Any]) -> list[str]:
    th_clauses, _ = _build_contract_clauses_paired(contract)
    return th_clauses


def _build_contract_clauses_en(contract: dict[str, Any]) -> list[str]:
    _, en_clauses = _build_contract_clauses_paired(contract)
    return en_clauses


def _build_booking_financial_rows(
    contract: dict[str, Any],
    payments: list[dict[str, Any]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return paired (TH rows, EN rows) for compact Booking Agreement summary."""
    monthly_rent = Decimal(str(contract.get("monthly_rent") or 0))
    security_deposit = Decimal(str(contract.get("security_deposit") or 0))
    advance_rent = Decimal(str(contract.get("advance_rent") or 0))
    booking_amount = Decimal(str(contract.get("booking_amount") or 0))
    b_terms = contract.get("booking_terms") or {}
    if not isinstance(b_terms, dict):
        b_terms = {}

    verified_sum = sum(
        (
            Decimal(str(p.get("amount") or 0))
            for p in payments
            if str(p.get("payment_status") or "").upper() == "VERIFIED"
        ),
        Decimal("0.00"),
    )
    effective_booking = verified_sum if verified_sum > Decimal("0") else booking_amount
    gross_movein = security_deposit + advance_rent
    net_due_on_lease = max(Decimal("0.00"), gross_movein - effective_booking)

    sign_date_raw = b_terms.get("expected_lease_sign_date") or b_terms.get("contract_sign_date")
    move_in_raw = contract.get("start_date") or b_terms.get("expected_move_in_date")
    if sign_date_raw and move_in_raw and str(sign_date_raw)[:10] != str(move_in_raw)[:10]:
        move_in_th = f"ทำสัญญา {format_thai_date(sign_date_raw)} / เข้าอยู่ {format_thai_date(move_in_raw)}"
        move_in_en = f"Lease Sign: {format_en_date(sign_date_raw)} / Move-In: {format_en_date(move_in_raw)}"
    elif move_in_raw:
        move_in_th = format_thai_date(move_in_raw)
        move_in_en = format_en_date(move_in_raw)
    elif sign_date_raw:
        move_in_th = format_thai_date(sign_date_raw)
        move_in_en = format_en_date(sign_date_raw)
    else:
        move_in_th = "ตามกำหนดวันทำสัญญาเช่า"
        move_in_en = "To be confirmed upon lease signing"

    expires_th = format_thai_datetime(contract.get("booking_expires_at")) if contract.get("booking_expires_at") else "-"
    expires_en = format_en_datetime(contract.get("booking_expires_at")) if contract.get("booking_expires_at") else "-"

    th_rows = [
        ("ยอดเงินจองที่ชำระ", format_baht(effective_booking)),
        ("วันกำหนดทำสัญญา / เข้าอยู่", move_in_th),
        ("วันหมดอายุใบจอง", expires_th),
        ("ค่าเช่ารายเดือน (ตกลงไว้)", format_baht(monthly_rent)),
        ("ยอดรวมวันทำสัญญา (ประกัน+ล่วงหน้า)", format_baht(gross_movein)),
        ("คงเหลือชำระวันทำสัญญา (หักเงินจองแล้ว)", format_baht(net_due_on_lease)),
    ]
    en_rows = [
        ("Booking Deposit Amount", format_thb_en(effective_booking)),
        ("Target Lease Sign / Move-In", move_in_en),
        ("Booking Expiry Date", expires_en),
        ("Agreed Monthly Rent", format_thb_en(monthly_rent)),
        ("Gross Move-In (Deposit + Advance)", format_thb_en(gross_movein)),
        ("Net Balance Due on Lease Signing", format_thb_en(net_due_on_lease)),
    ]
    return th_rows, en_rows


def _build_booking_clauses(contract: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return paired (TH clauses, EN clauses) for concise 1-2 page Booking Agreement."""
    b_terms = contract.get("booking_terms") or {}
    if not isinstance(b_terms, dict):
        b_terms = {}

    th_clauses = [
        "1. การจองสิทธิ์การเช่า: ผู้ให้เช่าตกลงสงวนสิทธิ์ทรัพย์สินตามใบจองนี้ให้แก่ผู้จอง และงดเสนอให้เช่าแก่บุคคลอื่นตลอดอายุใบจอง โดยเงินจองที่ชำระแล้วจะนำไปหักเป็นส่วนหนึ่งของยอดชำระ ณ วันทำสัญญาเช่าฉบับเต็มโดยอัตโนมัติ",
        "2. เงื่อนไขการคืนและริบเงินจอง: หากผู้จองเปลี่ยนใจหรือไม่มาทำสัญญาเช่าภายในวันหมดอายุใบจองโดยมิใช่ความผิดของผู้ให้เช่า ผู้ให้เช่ามีสิทธิริบเงินจองทั้งหมด แต่หากผู้ให้เช่าไม่สามารถส่งมอบทรัพย์สินได้ตามตกลง ผู้ให้เช่าต้องคืนเงินจองเต็มจำนวนให้แก่ผู้จอง",
    ]
    en_clauses = [
        "1. Reservation & Automatic Credit: The Landlord reserves the Premises exclusively for the Tenant during the booking validity period. The verified booking deposit shall be automatically credited toward the move-in balance upon lease execution.",
        "2. Refund & Forfeiture Policy: If the Tenant cancels or fails to execute the lease by the expiry date without Landlord fault, the booking deposit is forfeited. If the Landlord fails to deliver the Premises as agreed, the Landlord shall refund the booking deposit in full.",
    ]

    refund_th = _clean_text(b_terms.get("refund_policy") or b_terms.get("forfeiture_policy"), default="")
    refund_en = _clean_text(
        b_terms.get("refund_policy_en")
        or b_terms.get("forfeiture_policy_en")
        or refund_th,
        default="",
    )
    special_th = _clean_text(b_terms.get("special_conditions"), default="")
    special_en = _clean_text(b_terms.get("special_conditions_en") or special_th, default="")

    if refund_th:
        idx = len(th_clauses) + 1
        th_clauses.append(f"{idx}. เงื่อนไขคืน/ริบเงินจองเพิ่มเติม: {refund_th}")
        en_clauses.append(f"{idx}. Additional Refund/Forfeiture Terms: {refund_en or refund_th}")
    if special_th and special_th != refund_th:
        idx = len(th_clauses) + 1
        th_clauses.append(f"{idx}. เงื่อนไขเพิ่มเติม: {special_th}")
        en_clauses.append(f"{idx}. Additional Conditions: {special_en or special_th}")

    return th_clauses, en_clauses


def _pair_kv_rows(
    th_rows: list[tuple[str, str]],
    en_rows: list[tuple[str, str]],
) -> list[tuple[str, str, str, str]]:
    max_len = max(len(th_rows), len(en_rows))
    paired: list[tuple[str, str, str, str]] = []
    for idx in range(max_len):
        th_l, th_v = th_rows[idx] if idx < len(th_rows) else ("-", "-")
        en_l, en_v = en_rows[idx] if idx < len(en_rows) else ("-", "-")
        paired.append((th_l, th_v, en_l, en_v))
    return paired


def _pair_clauses(th_list: list[str], en_list: list[str]) -> list[tuple[str, str]]:
    max_len = max(len(th_list), len(en_list))
    return [
        (
            th_list[idx] if idx < len(th_list) else "-",
            en_list[idx] if idx < len(en_list) else "-",
        )
        for idx in range(max_len)
    ]


def _render_booking_pdf_body(
    pdf: ContractPDF,
    *,
    contract_code: str,
    contract: dict[str, Any],
    prop: dict[str, Any],
    ordered_parties: list[dict[str, Any]],
    payments: list[dict[str, Any]],
) -> None:
    """Render compact 1-2 page Booking Agreement with verified payment table & embedded transfer slip."""
    lang = pdf.language_mode
    prop_type = str(prop.get("property_type") or "CONDO").upper()
    prop_th = PROPERTY_TYPE_LABELS.get(prop_type, prop_type)
    prop_en = PROPERTY_TYPE_LABELS_EN.get(prop_type, prop_type)

    # Compact Document Title
    pdf.set_font("Sarabun", "B", 14.0 if lang == "TH_EN" else 15.0)
    pdf.set_text_color(15, 23, 42)
    if lang == "EN":
        title = "RESIDENTIAL LEASE BOOKING AGREEMENT"
        subtitle = f"Property Type: {prop_en}   |   Booking No.: {contract_code}"
        date_line = f"Issued on {format_en_date(contract.get('created_at') or date.today())}"
    elif lang == "TH_EN":
        title = "ใบจองเช่าที่พักอาศัย / RESIDENTIAL LEASE BOOKING AGREEMENT"
        subtitle = f"{prop_th}  |  {prop_en}  |  {contract_code}"
        date_line = (
            f"จัดทำเมื่อวันที่ {format_thai_date(contract.get('created_at') or date.today())} "
            f"/ Issued {format_en_date(contract.get('created_at') or date.today())}"
        )
    else:
        title = "ใบจองเช่าที่พักอาศัย (เอกสารยืนยันการรับเงินจอง)"
        subtitle = f"ประเภททรัพย์สิน: {prop_th}   |   เลขที่ใบจอง: {contract_code}"
        date_line = f"จัดทำเมื่อวันที่ {format_thai_date(contract.get('created_at') or date.today())}"

    pdf.cell(CONTENT_WIDTH, 7.0, title, align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Sarabun", "", 8.6)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(CONTENT_WIDTH, 4.8, subtitle, align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Sarabun", "", 8.2)
    pdf.cell(CONTENT_WIDTH, 4.4, date_line, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(0.8)
    pdf.set_text_color(15, 23, 42)

    # Section 1: Parties + Full Compact Property Summary (TH/EN)
    party_rows_th: list[tuple[str, str]] = []
    party_rows_en: list[tuple[str, str]] = []
    for party in ordered_parties:
        role_code = str(party.get("role") or "").upper()
        name_th = _clean_text(party.get("signer_name"), default="-")
        name_en = _clean_text(party.get("signer_name_en") or party.get("signer_name"), default="-")
        email = _clean_text(party.get("signer_email"), default="-")
        phone = _clean_text(party.get("signer_phone"), default="-")
        party_rows_th.append((PARTY_ROLE_LABELS.get(role_code, role_code), f"{name_th} | {email} | {phone}"))
        party_rows_en.append((PARTY_ROLE_LABELS_EN.get(role_code, role_code), f"{name_en} | {email} | {phone}"))
    if not party_rows_th:
        party_rows_th.append(("คู่สัญญา", "-"))
        party_rows_en.append(("Parties", "-"))

    prop_rows_th, prop_rows_en = _build_booking_property_rows(prop)
    fin_rows_th, fin_rows_en = _build_booking_financial_rows(contract, payments)
    clauses_th, clauses_en = _build_booking_clauses(contract)

    if lang == "TH_EN":
        pdf.draw_bilingual_heading("1. คู่สัญญาและรายละเอียดทรัพย์สินที่จอง", "1. Parties & Reserved Property")
        pdf.draw_bilingual_kv_table(_pair_kv_rows(party_rows_th + prop_rows_th, party_rows_en + prop_rows_en), row_line_height=4.0)

        pdf.draw_bilingual_heading("2. รายละเอียดเงินจองและกำหนดการ", "2. Booking Deposit & Schedule")
        pdf.draw_bilingual_kv_table(_pair_kv_rows(fin_rows_th, fin_rows_en), row_line_height=4.0)

        pdf.draw_bilingual_heading("3. เงื่อนไขการจองและการคืน/ริบเงินจอง", "3. Booking Conditions & Refund Policy")
        pdf.draw_bilingual_clauses(_pair_clauses(clauses_th, clauses_en), line_height=4.1)
    elif lang == "EN":
        pdf.draw_section_heading("1. Parties & Reserved Property")
        pdf.draw_kv_table(party_rows_en + prop_rows_en, label_width=52.0, row_line_height=4.4)

        pdf.draw_section_heading("2. Booking Deposit & Schedule")
        pdf.draw_kv_table(fin_rows_en, label_width=62.0, row_line_height=4.4)

        pdf.draw_section_heading("3. Booking Conditions & Refund Policy")
        pdf.set_font("Sarabun", "", 8.8)
        for clause in clauses_en:
            lines = pdf.multi_cell(CONTENT_WIDTH - 2.0, 4.5, clause, wrapmode="WORD", dry_run=True, output=MethodReturnValue.LINES)
            pdf.ensure_space(len(lines) * 4.5 + 2.0)
            pdf.set_x(PAGE_MARGIN_L + 1.0)
            pdf.multi_cell(CONTENT_WIDTH - 2.0, 4.5, clause, wrapmode="WORD")
            pdf.ln(0.6)
    else:
        pdf.draw_section_heading("1. ข้อมูลคู่สัญญาและทรัพย์สินที่จอง")
        pdf.draw_kv_table(party_rows_th + prop_rows_th, label_width=52.0, row_line_height=4.4)

        pdf.draw_section_heading("2. รายละเอียดเงินจองและกำหนดการ")
        pdf.draw_kv_table(fin_rows_th, label_width=64.0, row_line_height=4.4)

        pdf.draw_section_heading("3. เงื่อนไขการจองและการคืน/ริบเงินจอง")
        pdf.set_font("Sarabun", "", 8.8)
        for clause in clauses_th:
            lines = pdf.multi_cell(CONTENT_WIDTH - 2.0, 4.5, clause, wrapmode="CHAR", dry_run=True, output=MethodReturnValue.LINES)
            pdf.ensure_space(len(lines) * 4.5 + 2.0)
            pdf.set_x(PAGE_MARGIN_L + 1.0)
            pdf.multi_cell(CONTENT_WIDTH - 2.0, 4.5, clause, wrapmode="CHAR")
            pdf.ln(0.6)

    # Section 4: Payment Proof & Embedded Watermarked Transfer Slip (aspect-ratio preserved)
    pdf.draw_booking_payment_slip_section(payments, section_number=4)

    # Mandatory Prevailing Language Clause at end of TH_EN booking agreement
    if lang == "TH_EN":
        pdf.draw_prevailing_language_banner()

    # Section 5: Compact 2-Column E-Signature Cards with Audit Trail
    pdf.draw_signature_section(ordered_parties, section_number=5, compact=True)


def _render_pdf_pass(
    *,
    output_raw_pdf: Path,
    contract: dict[str, Any],
    prop: dict[str, Any],
    parties: list[dict[str, Any]],
    annex_a: list[dict[str, Any]],
    annex_b: list[dict[str, Any]],
    payments: list[dict[str, Any]],
    regular_font_path: Path,
    bold_font_path: Path,
) -> tuple[int, int]:
    """Render complete Lease or Booking PDF (TH / EN / TH_EN) + Annexes into `output_raw_pdf`."""
    contract_code = _clean_text(
        contract.get("contract_no")
        or contract.get("contract_code")
        or str(contract.get("id") or "")[:8].upper(),
        default="CONTRACT",
    )
    doc_type = str(contract.get("document_type") or "LEASE").upper()
    lang = str(contract.get("language_mode") or "TH").upper()
    if lang not in {"TH", "EN", "TH_EN"}:
        lang = "TH"

    prop_type = str(prop.get("property_type") or "CONDO").upper()
    prop_label_th = PROPERTY_TYPE_LABELS.get(prop_type, prop_type)
    prop_label_en = PROPERTY_TYPE_LABELS_EN.get(prop_type, prop_type)
    ordered_parties = sort_parties(parties)

    pdf = ContractPDF(
        contract_code=contract_code,
        regular_font_path=regular_font_path,
        bold_font_path=bold_font_path,
        document_type=doc_type,
        language_mode=lang,
    )
    pdf.add_page()

    if doc_type == "BOOKING":
        _render_booking_pdf_body(
            pdf,
            contract_code=contract_code,
            contract=contract,
            prop=prop,
            ordered_parties=ordered_parties,
            payments=payments,
        )
        # Keep booking PDF compact (1-2 pages); only append annexes if explicitly attached
        annex_a_pages = pdf.render_annex_a(annex_a) if annex_a else 0
        annex_b_pages = pdf.render_annex_b(annex_b) if annex_b else 0
        pdf.output(str(output_raw_pdf))
        return annex_a_pages, annex_b_pages

    # ------------------------------------------------------------------
    # LEASE Document Header Title (TH / EN / TH_EN)
    # ------------------------------------------------------------------
    pdf.set_font("Sarabun", "B", 15.0 if lang == "TH_EN" else 16.0)
    pdf.set_text_color(15, 23, 42)  # Slate 900
    if lang == "EN":
        title_str = "RESIDENTIAL LEASE AGREEMENT"
        sub_str = f"Property Type: {prop_label_en}   |   Contract No.: {contract_code}"
        date_str = f"Date of Execution: {format_en_date(contract.get('created_at') or date.today())}"
    elif lang == "TH_EN":
        title_str = "สัญญาเช่าที่พักอาศัย / RESIDENTIAL LEASE AGREEMENT"
        sub_str = f"{prop_label_th}  |  {prop_label_en}  |  {contract_code}"
        date_str = (
            f"จัดทำเมื่อวันที่ {format_thai_date(contract.get('created_at') or date.today())} "
            f"/ Executed on {format_en_date(contract.get('created_at') or date.today())}"
        )
    else:
        title_str = "สัญญาเช่าที่พักอาศัย"
        sub_str = f"ประเภททรัพย์สิน: {prop_label_th}   |   เลขที่สัญญา: {contract_code}"
        date_str = f"จัดทำเมื่อวันที่ {format_thai_date(contract.get('created_at') or date.today())}"

    pdf.cell(
        CONTENT_WIDTH,
        9.0,
        title_str,
        align="C",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )

    pdf.set_font("Sarabun", "", 9.2 if lang == "TH_EN" else 9.8)
    pdf.set_text_color(71, 85, 105)  # Slate 600
    pdf.cell(
        CONTENT_WIDTH,
        5.8,
        sub_str,
        align="C",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )

    pdf.set_font("Sarabun", "", 8.8)
    pdf.cell(
        CONTENT_WIDTH,
        5.2,
        date_str,
        align="R",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.ln(1.5)
    pdf.set_text_color(15, 23, 42)

    # OCPB Statutory Banner (when is_business_operator = TRUE)
    if bool(contract.get("is_business_operator")):
        pdf.draw_ocpb_banner(contract)

    # Prepare party rows (preferring signer_name_en for English column)
    party_rows_th: list[tuple[str, str]] = []
    party_rows_en: list[tuple[str, str]] = []
    for party in ordered_parties:
        role_code = str(party.get("role") or "").upper()
        name_th = _clean_text(party.get("signer_name"), default="-")
        name_en = _clean_text(party.get("signer_name_en") or party.get("signer_name"), default="-")
        email = _clean_text(party.get("signer_email"), default="-")
        phone = _clean_text(party.get("signer_phone"), default="-")
        party_rows_th.append(
            (PARTY_ROLE_LABELS.get(role_code, role_code), f"{name_th}   |   อีเมล: {email}   |   โทร: {phone}")
        )
        party_rows_en.append(
            (PARTY_ROLE_LABELS_EN.get(role_code, role_code), f"{name_en}   |   Email: {email}   |   Tel: {phone}")
        )
    if not party_rows_th:
        party_rows_th.append(("คู่สัญญา", "-"))
        party_rows_en.append(("Parties", "-"))

    if lang == "TH_EN":
        # Parallel 2-column bilingual layout (85 mm TH + 4 mm gap + 85 mm EN)
        pdf.draw_bilingual_heading("1. ข้อมูลคู่สัญญา", "1. Contracting Parties")
        pdf.draw_bilingual_kv_table(_pair_kv_rows(party_rows_th, party_rows_en))

        pdf.draw_bilingual_heading("2. รายละเอียดทรัพย์สินที่เช่า", "2. Leased Premises Details")
        pdf.draw_bilingual_kv_table(
            _pair_kv_rows(_build_property_rows(prop), _build_property_rows_en(prop))
        )

        pdf.draw_bilingual_heading(
            "3. อัตราค่าเช่า เงินประกัน และมิเตอร์ตั้งต้น",
            "3. Rent, Security Deposit & Initial Meters",
        )
        pdf.draw_bilingual_kv_table(
            _pair_kv_rows(
                _build_financial_and_meter_rows(contract),
                _build_financial_and_meter_rows_en(contract),
            )
        )

        pdf.draw_bilingual_heading("4. ข้อตกลงและเงื่อนไขแห่งสัญญา", "4. Terms and Conditions")
        th_clauses, en_clauses = _build_contract_clauses_paired(contract)
        pdf.draw_bilingual_clauses(_pair_clauses(th_clauses, en_clauses))

        # Mandatory Prevailing Language Clause at end of TH_EN contract (right before signatures)
        pdf.draw_prevailing_language_banner()

    elif lang == "EN":
        pdf.draw_section_heading("1. Contracting Parties")
        pdf.draw_kv_table(party_rows_en, label_width=40.0)

        pdf.draw_section_heading("2. Leased Premises Details")
        pdf.draw_kv_table(_build_property_rows_en(prop), label_width=54.0)

        pdf.draw_section_heading("3. Rent, Security Deposit & Initial Utility Meters")
        pdf.draw_kv_table(_build_financial_and_meter_rows_en(contract), label_width=62.0)

        pdf.draw_section_heading("4. Terms and Conditions")
        pdf.set_font("Sarabun", "", 9.3)
        pdf.set_text_color(15, 23, 42)
        for clause in _build_contract_clauses_en(contract):
            lines = pdf.multi_cell(
                CONTENT_WIDTH - 2.0,
                5.2,
                clause,
                wrapmode="WORD",
                dry_run=True,
                output=MethodReturnValue.LINES,
            )
            pdf.ensure_space(len(lines) * 5.2 + 2.5)
            pdf.set_x(PAGE_MARGIN_L + 1.0)
            pdf.multi_cell(CONTENT_WIDTH - 2.0, 5.2, clause, wrapmode="WORD")
            pdf.ln(1.2)
    else:
        # Section 1: Parties
        pdf.draw_section_heading("1. ข้อมูลคู่สัญญา")
        pdf.draw_kv_table(party_rows_th, label_width=40.0)

        # Section 2: Property Details (separated by CONDO / HOUSE / TOWNHOME)
        pdf.draw_section_heading("2. รายละเอียดทรัพย์สินที่เช่า")
        pdf.draw_kv_table(_build_property_rows(prop), label_width=54.0)

        # Section 3: Rent, Deposit & Initial Meters
        pdf.draw_section_heading("3. อัตราค่าเช่า เงินประกัน และเลขมิเตอร์ตั้งต้น")
        pdf.draw_kv_table(_build_financial_and_meter_rows(contract), label_width=62.0)

        # Section 4: Terms & Clauses
        pdf.draw_section_heading("4. ข้อตกลงและเงื่อนไขแห่งสัญญา")
        pdf.set_font("Sarabun", "", 9.3)
        pdf.set_text_color(15, 23, 42)
        for clause in _build_contract_clauses(contract):
            lines = pdf.multi_cell(
                CONTENT_WIDTH - 2.0,
                5.2,
                clause,
                wrapmode="CHAR",
                dry_run=True,
                output=MethodReturnValue.LINES,
            )
            pdf.ensure_space(len(lines) * 5.2 + 2.5)
            pdf.set_x(PAGE_MARGIN_L + 1.0)
            pdf.multi_cell(CONTENT_WIDTH - 2.0, 5.2, clause, wrapmode="CHAR")
            pdf.ln(1.2)

    # Section 5: 2-Column Signature Section
    pdf.draw_signature_section(ordered_parties, section_number=5)

    # Annex A: IDENTITY_OWNERSHIP (2 images per page, forced new page)
    annex_a_pages = pdf.render_annex_a(annex_a)

    # Annex B: CHECKIN_CONDITION + INVENTORY (4 images per page, forced new page)
    annex_b_pages = pdf.render_annex_b(annex_b)

    pdf.output(str(output_raw_pdf))
    return annex_a_pages, annex_b_pages


def _optimize_pdf_with_pymupdf(
    raw_pdf_path: Path,
    final_pdf_path: Path,
    *,
    contract_code: str,
    property_type: str,
    document_type: str = "LEASE",
    language_mode: str = "TH",
) -> int:
    """Embed PDF metadata, run PyMuPDF garbage-collect/deflate/clean, and count pages."""
    doc = fitz.open(str(raw_pdf_path))
    try:
        title_prefix = (
            "ใบจองเช่าที่พักอาศัย"
            if document_type == "BOOKING"
            else "สัญญาเช่าที่พักอาศัย"
        )
        subject_prefix = (
            "Residential Lease Booking Agreement"
            if document_type == "BOOKING"
            else "Residential Lease Contract"
        )
        doc.set_metadata(
            {
                "title": f"{title_prefix} เลขที่ {contract_code}",
                "author": "lease-contract-platform",
                "subject": f"{subject_prefix} ({property_type}, {language_mode}) - {contract_code}",
                "keywords": f"lease,{document_type.lower()},{language_mode.lower()},{contract_code},{property_type}",
                "creator": "lease-contract-platform (fpdf2 + uharfbuzz + PyMuPDF)",
            }
        )
        total_pages = int(doc.page_count)
        doc.save(
            str(final_pdf_path),
            garbage=4,
            deflate=True,
            clean=True,
        )
        return total_pages
    finally:
        doc.close()


def _recompress_image_in_place(image_path: Path, *, max_long_edge: int, quality: int) -> None:
    """Downscale and re-encode a temporary image in `work_dir` to reduce PDF footprint."""
    if not image_path.is_file():
        return
    with Image.open(image_path) as img:
        rgb = img.convert("RGB") if img.mode != "RGB" else img.copy()
    try:
        if max(rgb.width, rgb.height) > max_long_edge:
            rgb.thumbnail((max_long_edge, max_long_edge), Image.Resampling.LANCZOS)
        tmp_out = image_path.with_suffix(".recomp.jpg")
        rgb.save(
            tmp_out,
            format="JPEG",
            quality=quality,
            optimize=True,
            progressive=True,
            subsampling="4:2:0",
        )
    finally:
        rgb.close()
    tmp_out.replace(image_path)


def compute_file_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file using 64 KB streaming chunks."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_contract_pdf(
    *,
    work_dir: Path,
    contract: dict[str, Any],
    prop: dict[str, Any],
    parties: list[dict[str, Any]],
    attachments: list[dict[str, Any]],
    payments: list[dict[str, Any]] | None = None,
    max_pdf_bytes: int | None = None,
    font_dir: str | Path | None = None,
    settings: Settings | None = None,
) -> BuiltPdfResult:
    """Build, optimize, size-control (<= 18 MB), and SHA-256 hash a Lease or Booking PDF.

    Supports `language_mode` in {'TH', 'EN', 'TH_EN'} and `document_type` in {'LEASE', 'BOOKING'}.
    All intermediate files are created strictly inside `work_dir` (caller's
    `tempfile.TemporaryDirectory`) and `gc.collect()` is always executed before return.
    """
    cfg = settings or get_settings()
    size_limit = max_pdf_bytes if max_pdf_bytes is not None else cfg.max_pdf_bytes
    work_path = Path(work_dir)
    work_path.mkdir(parents=True, exist_ok=True)

    regular_font, bold_font = _resolve_sarabun_fonts(font_dir=font_dir, settings=cfg)

    contract_code = _clean_text(
        contract.get("contract_no")
        or contract.get("contract_code")
        or str(contract.get("id") or "")[:8].upper(),
        default="CONTRACT",
    )
    prop_type = str(prop.get("property_type") or "CONDO").upper()
    doc_type = str(contract.get("document_type") or "LEASE").upper()
    lang_mode = str(contract.get("language_mode") or "TH").upper()

    # Path traversal guard: validate every signature path strictly inside `work_dir`
    validated_parties: list[dict[str, Any]] = []
    for party in parties:
        sig_raw = party.get("local_signature_path")
        if sig_raw:
            sig_resolved = _ensure_within_work_dir(Path(str(sig_raw)), work_path)
            validated_parties.append({**party, "local_signature_path": str(sig_resolved)})
        else:
            validated_parties.append(dict(party))

    # Path traversal guard: validate every payment slip path strictly inside `work_dir`
    validated_payments: list[dict[str, Any]] = []
    for pay in (payments or []):
        slip_raw = pay.get("local_slip_path")
        if slip_raw:
            slip_resolved = _ensure_within_work_dir(Path(str(slip_raw)), work_path)
            validated_payments.append({**pay, "local_slip_path": str(slip_resolved)})
        else:
            validated_payments.append(dict(pay))

    # Split non-purged attachments into Annex A (IDENTITY_OWNERSHIP) and Annex B (CHECKIN + INVENTORY)
    # and validate every attachment path strictly inside `work_dir`
    annex_a: list[dict[str, Any]] = []
    annex_b: list[dict[str, Any]] = []
    for att in attachments:
        if att.get("is_purged"):
            continue
        raw_local_path = att.get("local_path")
        if not raw_local_path:
            continue
        resolved_att_path = _ensure_within_work_dir(Path(str(raw_local_path)), work_path)
        validated_att = {**att, "local_path": str(resolved_att_path)}
        cat = str(att.get("category") or "").upper()
        if cat == "IDENTITY_OWNERSHIP":
            annex_a.append(validated_att)
        elif cat in {"CHECKIN_CONDITION", "INVENTORY"}:
            annex_b.append(validated_att)

    annex_a = sort_annex_a_attachments(annex_a)
    annex_b = sort_annex_b_attachments(annex_b)

    raw_pdf_path = work_path / f"{contract_code}_raw.pdf"
    final_pdf_path = work_path / f"{contract_code}.pdf"

    try:
        compression_pass = 0
        annex_a_pages = 0
        annex_b_pages = 0
        total_pages = 0

        for current_pass in (0, 1, 2):
            compression_pass = current_pass

            if current_pass == 1:
                logger.info(
                    "Contract %s PDF exceeded %d bytes; running Pass 1 compression "
                    "(Annex B -> %dpx @ Q%d).",
                    contract_code,
                    size_limit,
                    PASS1_ANNEX_B_MAX_PX,
                    PASS1_ANNEX_B_QUALITY,
                )
                for att in annex_b:
                    _recompress_image_in_place(
                        Path(str(att["local_path"])),
                        max_long_edge=PASS1_ANNEX_B_MAX_PX,
                        quality=PASS1_ANNEX_B_QUALITY,
                    )
                gc.collect()
            elif current_pass == 2:
                logger.info(
                    "Contract %s PDF still exceeded %d bytes; running Pass 2 fallback compression "
                    "(Annex B -> %dpx @ Q%d, Annex A -> %dpx @ Q%d).",
                    contract_code,
                    size_limit,
                    PASS2_ANNEX_B_MAX_PX,
                    PASS2_ANNEX_B_QUALITY,
                    PASS2_ANNEX_A_MAX_PX,
                    PASS2_ANNEX_A_QUALITY,
                )
                for att in annex_b:
                    _recompress_image_in_place(
                        Path(str(att["local_path"])),
                        max_long_edge=PASS2_ANNEX_B_MAX_PX,
                        quality=PASS2_ANNEX_B_QUALITY,
                    )
                for att in annex_a:
                    _recompress_image_in_place(
                        Path(str(att["local_path"])),
                        max_long_edge=PASS2_ANNEX_A_MAX_PX,
                        quality=PASS2_ANNEX_A_QUALITY,
                    )
                for pay in validated_payments:
                    if pay.get("local_slip_path"):
                        _recompress_image_in_place(
                            Path(str(pay["local_slip_path"])),
                            max_long_edge=PASS2_ANNEX_A_MAX_PX,
                            quality=PASS2_ANNEX_A_QUALITY,
                        )
                gc.collect()

            annex_a_pages, annex_b_pages = _render_pdf_pass(
                output_raw_pdf=raw_pdf_path,
                contract=contract,
                prop=prop,
                parties=validated_parties,
                annex_a=annex_a,
                annex_b=annex_b,
                payments=validated_payments,
                regular_font_path=regular_font,
                bold_font_path=bold_font,
            )
            total_pages = _optimize_pdf_with_pymupdf(
                raw_pdf_path,
                final_pdf_path,
                contract_code=contract_code,
                property_type=prop_type,
                document_type=doc_type,
                language_mode=lang_mode,
            )
            if raw_pdf_path.is_file():
                raw_pdf_path.unlink(missing_ok=True)

            final_size = final_pdf_path.stat().st_size
            if final_size <= size_limit:
                break
        else:
            final_size = final_pdf_path.stat().st_size
            if final_size > size_limit:
                raise PdfBuildError(
                    f"ไฟล์ PDF มีขนาด {final_size / (1024 * 1024):.2f} MB "
                    f"เกินขีดจำกัด {size_limit / (1024 * 1024):.0f} MB แม้ผ่านการบีบอัดแล้ว"
                )

        # Verify expected page math sanity
        expected_annex_a = math.ceil(len(annex_a) / 2) if annex_a else 0
        expected_annex_b = math.ceil(len(annex_b) / 4) if annex_b else 0
        if annex_a_pages != expected_annex_a or annex_b_pages != expected_annex_b:
            logger.warning(
                "Annex page count mismatch for %s: A=%d (expected %d), B=%d (expected %d)",
                contract_code,
                annex_a_pages,
                expected_annex_a,
                annex_b_pages,
                expected_annex_b,
            )

        sha256_hex = compute_file_sha256(final_pdf_path)
        return BuiltPdfResult(
            pdf_path=final_pdf_path,
            file_size_bytes=final_pdf_path.stat().st_size,
            sha256=sha256_hex,
            total_pages=total_pages,
            compression_pass=compression_pass,
            annex_a_pages=annex_a_pages,
            annex_b_pages=annex_b_pages,
        )
    finally:
        if raw_pdf_path.is_file():
            raw_pdf_path.unlink(missing_ok=True)
        gc.collect()
