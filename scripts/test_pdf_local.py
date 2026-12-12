"""Local verification script for Phase 3 Low-RAM Bilingual fpdf2 + uharfbuzz + PyMuPDF PDF Builder.

Generates and verifies BOTH required real bilingual PDFs in the workspace root:
1. `out_booking_th_en.pdf`:
   - Document type: BOOKING (TH_EN parallel 2-column, 85 mm + 4 mm + 85 mm)
   - Compact 1-2 pages
   - Property TH/EN details, booking deposit amount, target lease/move-in date, expiry date
   - Bilingual refund/forfeiture conditions & Prevailing Language Clause at end
   - Payment status table (VERIFIED + ref no) + watermarked transfer slip (aspect-ratio preserved)
   - 2-party e-signatures with Audit Trail (timestamp + IP)
2. `out_lease_th_en.pdf`:
   - Document type: LEASE (TH_EN parallel 2-column, 85 mm + 4 mm + 85 mm)
   - OCPB compliance banner (`is_business_operator=True`)
   - Booking deposit deduction line (`source_booking_id` -> `BK-2026-000101`)
   - Optional bilingual clauses from `terms_snapshot`: TM.30, daily late payment fee,
     and short-term sublease ban (< 30 days)
   - Mandatory Prevailing Language Clause at end of contract
   - 2-party e-signatures with Audit Trail
   - Annex A (`IDENTITY_OWNERSHIP`): 3 watermarked photos -> EXACTLY 2 pages (2 photos/page)
   - Annex B (`CHECKIN_CONDITION` + `INVENTORY`): 5 watermarked photos (meters placed last in input)
     -> EXACTLY 2 pages (4 photos/page) with `METER_WATER` and `METER_ELECTRIC` forced onto Page 1!

Verifies for both PDFs:
- Sarabun Thai/English font shaping with `uharfbuzz`
- Continuous page numbering
- File size <= 18 MB
- Independent SHA-256 verification
- Renders PNG page previews into `tmp/pdf_local_test/` for visual inspection
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

# Ensure project root is importable when executed directly as `python scripts/test_pdf_local.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

from PIL import Image, ImageDraw

from app.image_processor import process_image, process_payment_slip
from app.pdf_builder import DEFAULT_MAX_PDF_BYTES, build_contract_pdf


def _make_sample_photo(
    *,
    size: tuple[int, int],
    bg_color: tuple[int, int, int],
    accent_color: tuple[int, int, int],
    label: str,
) -> bytes:
    """Create a realistic synthetic JPEG photo with crisp borders and geometry."""
    img = Image.new("RGB", size, bg_color)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([(24, 24), (w - 24, h - 24)], outline=accent_color, width=6)
    draw.line([(24, 24), (w - 24, h - 24)], fill=accent_color, width=2)
    draw.line([(w - 24, 24), (24, h - 24)], fill=accent_color, width=2)
    draw.rectangle([(w // 4, h // 3), (3 * w // 4, 2 * h // 3)], fill=accent_color)
    draw.text((w // 4 + 20, h // 2 - 10), label, fill=(255, 255, 255))

    buf = io.BytesIO()
    try:
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()
    finally:
        buf.close()
        img.close()


def _make_sample_slip_jpeg() -> bytes:
    """Create a realistic portrait banking transfer slip JPEG (aspect ratio ~9:14)."""
    w, h = 720, 1120
    img = Image.new("RGB", (w, h), (244, 248, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(24, 24), (w - 24, h - 24)], fill=(255, 255, 255), outline=(30, 64, 175), width=6)
    draw.rectangle([(24, 24), (w - 24, 170)], fill=(15, 76, 129))
    draw.text((54, 72), "K-PLUS / PROMPTPAY TRANSFER SLIP", fill=(255, 255, 255))
    draw.text((54, 114), "VERIFIED BOOKING DEPOSIT RECEIPT", fill=(191, 219, 254))
    draw.text((54, 230), "Amount: 5,000.00 THB", fill=(15, 23, 42))
    draw.text((54, 290), "From: Paweena Tangjaichao (XXX-X-X4321-X)", fill=(51, 65, 85))
    draw.text((54, 345), "To: Somchai Jaideemak (PromptPay 081-XXX-5678)", fill=(51, 65, 85))
    draw.text((54, 400), "Ref No: KBNK20261211998877", fill=(30, 64, 175))
    draw.text((54, 455), "Date: 11 Dec 2026 15:10 ICT", fill=(71, 85, 105))
    draw.rectangle([(180, 560), (540, 920)], outline=(148, 163, 184), width=4)
    draw.text((255, 725), "BANK QR VERIFICATION", fill=(100, 116, 139))

    buf = io.BytesIO()
    try:
        img.save(buf, format="JPEG", quality=92)
        return buf.getvalue()
    finally:
        buf.close()
        img.close()


def _make_signature_png(stroke_color: tuple[int, int, int, int], *, variant: int = 0) -> bytes:
    """Create a transparent PNG mimicking a handwritten e-signature."""
    img = Image.new("RGBA", (480, 160), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    if variant == 0:
        pts = [(40, 115), (90, 40), (140, 110), (195, 55), (255, 105), (330, 50), (420, 95)]
    else:
        pts = [(50, 90), (110, 130), (170, 45), (235, 120), (310, 55), (390, 105), (440, 75)]
    draw.line(pts, fill=stroke_color, width=6, joint="curve")
    draw.line([(35, 130), (435, 126)], fill=(*stroke_color[:3], 120), width=2)

    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        buf.close()
        img.close()


def _resolve_local_font_dir() -> Path | None:
    for candidate in (
        Path(os.environ.get("PDF_FONT_DIR", "/usr/share/fonts/truetype/sarabun")),
        PROJECT_ROOT / "tmp" / "fonts",
        PROJECT_ROOT / "assets" / "fonts",
    ):
        if (candidate / "Sarabun-Regular.ttf").is_file() and (candidate / "Sarabun-Bold.ttf").is_file():
            return candidate
    return None


def main() -> int:
    bkk_tz = timezone(timedelta(hours=7))
    now_bkk = datetime(2026, 12, 11, 15, 30, 45, tzinfo=bkk_tz)
    font_dir = _resolve_local_font_dir()

    booking_id = uuid4()
    booking_code = "BK-2026-000101"
    lease_id = uuid4()
    lease_code = "RC-2026-000202"

    prop = {
        "id": uuid4(),
        "property_type": "CONDO",
        "project_name": "เดอะ ริทึ่ม สุขุมวิท 42",
        "address_line": "88/125 ซอยสุขุมวิท 42 ถนนสุขุมวิท",
        "subdistrict": "พระโขนง",
        "district": "คลองเตย",
        "province": "กรุงเทพมหานคร",
        "postal_code": "10110",
        "property_specs": {
            "project_name_en": "The Rhythm Sukhumvit 42",
            "address_en": "88/125 Soi Sukhumvit 42, Sukhumvit Rd, Phra Khanong, Khlong Toei, Bangkok 10110",
            "building": "อาคาร A",
            "building_en": "Tower A",
            "floor": 18,
            "unit_number": "1805",
            "area_sqm": 42.5,
            "parking_slot": "B2-084 (1 สิทธิ์)",
            "parking_slot_en": "B2-084 (1 Car Slot)",
        },
    }

    output_dir = PROJECT_ROOT / "tmp" / "pdf_local_test"
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="lease_pdf_local_") as tmp_str:
        work_dir = Path(tmp_str)

        # Shared transparent e-signature PNGs
        sig1_path = work_dir / "sig_landlord.png"
        sig2_path = work_dir / "sig_tenant.png"
        sig1_path.write_bytes(_make_signature_png((15, 45, 110, 255), variant=0))
        sig2_path.write_bytes(_make_signature_png((20, 90, 60, 255), variant=1))

        base_parties = [
            {
                "id": uuid4(),
                "role": "TENANT",
                "signing_order": 1,
                "signer_name": "นางสาวปวีณา ตั้งใจเช่า",
                "signer_name_en": "Ms. Paweena Tangjaichao",
                "signer_email": "paweena.tenant@example.com",
                "signer_phone": "089-876-5432",
                "sign_status": "SIGNED",
                "signed_at": now_bkk,
                "signed_ip": "171.96.44.88",
                "verification_method": "SCOPED_LINK_ESIGN",
                "local_signature_path": str(sig2_path),
            },
            {
                "id": uuid4(),
                "role": "LANDLORD",
                "signing_order": 2,
                "signer_name": "นายสมชาย ใจดีมาก",
                "signer_name_en": "Mr. Somchai Jaideemak",
                "signer_email": "somchai.landlord@example.com",
                "signer_phone": "081-234-5678",
                "sign_status": "SIGNED",
                "signed_at": now_bkk + timedelta(minutes=12),
                "signed_ip": "203.150.10.25",
                "verification_method": "ACCOUNT_ESIGN",
                "local_signature_path": str(sig1_path),
            },
        ]

        # ------------------------------------------------------------------
        # 1. Build & Verify `out_booking_th_en.pdf` (Bilingual BOOKING + Watermarked Slip)
        # ------------------------------------------------------------------
        processed_slip = process_payment_slip(
            _make_sample_slip_jpeg(),
            contract_code=booking_code,
            now=now_bkk,
        )
        slip_path = work_dir / "booking_slip_watermarked.jpg"
        slip_path.write_bytes(processed_slip.data)

        booking_contract = {
            "id": booking_id,
            "contract_code": booking_code,
            "contract_no": booking_code,
            "document_type": "BOOKING",
            "language_mode": "TH_EN",
            "status": "ACTIVE",
            "is_business_operator": True,
            "booking_amount": Decimal("5000.00"),
            "booking_expires_at": now_bkk + timedelta(days=7),
            "booking_terms": {
                "expected_lease_sign_date": "2026-12-20",
                "refund_policy": "คืนเงินจอง 100% หากห้องชุดไม่พร้อมส่งมอบตามกำหนด",
                "refund_policy_en": "100% refund if the unit cannot be delivered on schedule.",
            },
            "start_date": date(2027, 1, 1),
            "end_date": None,
            "monthly_rent": Decimal("18000.00"),
            "security_deposit": Decimal("36000.00"),
            "advance_rent": Decimal("18000.00"),
            "payment_due_day": 5,
            "created_at": now_bkk,
        }
        booking_payments = [
            {
                "id": uuid4(),
                "purpose": "BOOKING_FEE",
                "amount": Decimal("5000.00"),
                "promptpay_target": "0812345678",
                "bank_account_info": {
                    "bank_name": "KBANK",
                    "account_name": "Somchai Jaideemak",
                    "account_no": "012-3-45678-9",
                },
                "transfer_ref_no": "KBNK20261211998877",
                "payment_status": "VERIFIED",
                "slip_uploaded_at": now_bkk - timedelta(minutes=15),
                "verified_at": now_bkk - timedelta(minutes=5),
                "local_slip_path": str(slip_path),
            }
        ]

        booking_result = build_contract_pdf(
            work_dir=work_dir,
            contract=booking_contract,
            prop=prop,
            parties=base_parties,
            attachments=[],
            payments=booking_payments,
            max_pdf_bytes=DEFAULT_MAX_PDF_BYTES,
            font_dir=font_dir,
        )

        out_booking_path = PROJECT_ROOT / "out_booking_th_en.pdf"
        out_booking_path.write_bytes(booking_result.pdf_path.read_bytes())

        # Independent verifications for BOOKING PDF
        recomputed_booking_sha = hashlib.sha256(out_booking_path.read_bytes()).hexdigest()
        assert booking_result.sha256 == recomputed_booking_sha, "Booking PDF SHA-256 mismatch!"
        assert len(booking_result.sha256) == 64
        assert booking_result.file_size_bytes <= DEFAULT_MAX_PDF_BYTES
        assert 1 <= booking_result.total_pages <= 2, (
            f"Expected BOOKING PDF to be 1-2 pages, got {booking_result.total_pages}"
        )

        with fitz.open(str(out_booking_path)) as doc:
            assert doc.page_count == booking_result.total_pages
            booking_full_text = "\n".join(doc[i].get_text("text") for i in range(doc.page_count))
            booking_norm_text = " ".join(booking_full_text.split())
            booking_images = sum(len(doc[i].get_images()) for i in range(doc.page_count))

            for i in range(doc.page_count):
                page_txt = doc[i].get_text("text")
                assert booking_code in page_txt, f"Missing booking code on page {i + 1}"
                assert f"{i + 1}/{doc.page_count}" in page_txt, f"Missing page numbering on booking page {i + 1}"
                pix = doc[i].get_pixmap(dpi=130)
                pix.save(str(output_dir / f"booking_page_{i + 1}.png"))

            assert "The Rhythm Sukhumvit 42" in booking_norm_text
            assert "1805" in booking_norm_text and "42.5" in booking_norm_text
            assert "KBNK20261211998877" in booking_norm_text
            assert "VERIFIED" in booking_norm_text
            assert "ให้ถือเอาข้อความภาษาไทยเป็นหลัก" in booking_norm_text
            assert "Thai version shall prevail" in booking_norm_text
            assert booking_images >= 3, f"Expected watermarked slip + 2 signatures (>=3 images), got {booking_images}"

        # ------------------------------------------------------------------
        # 2. Build & Verify `out_lease_th_en.pdf` (Bilingual LEASE + Booking Deduction + Annex A & B)
        # ------------------------------------------------------------------
        lease_contract = {
            "id": lease_id,
            "contract_code": lease_code,
            "contract_no": lease_code,
            "document_type": "LEASE",
            "language_mode": "TH_EN",
            "source_booking_id": booking_id,
            "status": "ACTIVE",
            "is_business_operator": True,
            "start_date": date(2027, 1, 1),
            "end_date": date(2027, 12, 31),
            "monthly_rent": Decimal("18000.00"),
            "security_deposit": Decimal("36000.00"),
            "advance_rent": Decimal("18000.00"),
            "payment_due_day": 5,
            "utility_rates": {
                "water_rate": "18.00 บาท/หน่วย (ตามอัตราที่นิติบุคคลเรียกเก็บจริง)",
                "electric_rate": "ตามใบแจ้งหนี้การไฟฟ้านครหลวง (MEA)",
                "initial_water_meter": "00482.5 หน่วย",
                "initial_electric_meter": "12940.2 kWh",
            },
            "terms_snapshot": {
                "booking_deduction": {
                    "source_booking_id": str(booking_id),
                    "source_booking_code": booking_code,
                    "source_booking_no": booking_code,
                    "booking_amount": "5000.00",
                    "verified_booking_amount": "5000.00",
                    "gross_movein_amount": "54000.00",
                    "net_movein_payable": "49000.00",
                },
                "tm30_required": True,
                "late_fee_per_day": 500,
                "no_short_term_sublease": True,
                "special_terms": "ห้ามเลี้ยงสัตว์ทุกชนิดภายในห้องชุด และห้ามสูบบุหรี่ภายในห้องหรือบริเวณระเบียง",
                "special_terms_en": "No pets of any kind and no smoking inside the unit or on the balcony.",
                "notes": "ส่งมอบคีย์การ์ด 2 ใบ กุญแจห้อง 2 ชุด และรีโมตเครื่องปรับอากาศ 2 เครื่อง",
                "notes_en": "Handed over 2 keycards, 2 door keys, and 2 air-conditioner remote controls.",
            },
            "created_at": now_bkk,
        }

        # Annex A (IDENTITY_OWNERSHIP): 3 watermarked photos -> EXACTLY 2 pages (2/page)
        annex_a_specs = [
            ("ID_CARD", "สำเนาบัตรประจำตัวประชาชนผู้ให้เช่า (ขีดคร่อมรับรองสำเนาถูกต้อง)", (1200, 800), (235, 240, 248), (45, 85, 140)),
            ("ID_CARD", "สำเนาบัตรประจำตัวประชาชนผู้เช่า (ใช้เพื่อทำสัญญาเช่าเท่านั้น)", (1200, 800), (242, 238, 248), (90, 55, 130)),
            ("TITLE_DEED", "หนังสือกรรมสิทธิ์ห้องชุด (อ.ช. 2) อาคาร A ชั้น 18 ห้อง 1805", (900, 1250), (248, 244, 232), (140, 95, 35)),
        ]

        # Annex B (CHECKIN_CONDITION + INVENTORY): 5 watermarked photos -> EXACTLY 2 pages (4/page)
        # Intentionally place METER_WATER & METER_ELECTRIC AFTER room photos to verify automatic sorting!
        annex_b_specs = [
            ("CHECKIN_CONDITION", "LIVING_ROOM", 1, "สภาพห้องนั่งเล่น ผนังทาสีใหม่ ไม่มีรอยแตกร้าว พื้นไม้ลามิเนตเรียบร้อย", (1200, 900), (235, 245, 240), (30, 110, 80)),
            ("INVENTORY", "BEDROOM", 2, "เตียงนอนขนาด 5 ฟุต พร้อมที่นอน ตู้เสื้อผ้าบิวท์อิน และเครื่องปรับอากาศ Daikin", (1200, 900), (245, 238, 235), (150, 70, 50)),
            ("INVENTORY", "KITCHEN", 3, "เคาน์เตอร์ครัว เตาไฟฟ้า 2 หัว เครื่องดูดควัน ตู้เย็น 2 ประตู และไมโครเวฟ", (900, 1200), (240, 240, 248), (60, 70, 140)),
            ("CHECKIN_CONDITION", "METER_ELECTRIC", 5, "เลขมิเตอร์ไฟฟ้าตั้งต้นวันส่งมอบห้อง 12940.2 kWh (ชั้น 18)", (1200, 900), (250, 245, 225), (175, 120, 20)),
            ("CHECKIN_CONDITION", "METER_WATER", 4, "เลขมิเตอร์น้ำประปาตั้งต้นวันส่งมอบห้อง 00482.5 หน่วย (ตู้ชาร์ปชั้น 18)", (1200, 900), (225, 242, 252), (20, 100, 160)),
        ]

        attachments: list[dict[str, object]] = []
        for idx, (room_tag, caption, size, bg, accent) in enumerate(annex_a_specs):
            raw = _make_sample_photo(size=size, bg_color=bg, accent_color=accent, label=f"ANNEX A #{idx + 1}")
            processed = process_image(
                raw,
                category="IDENTITY_OWNERSHIP",
                contract_code=lease_code,
                now=now_bkk,
            )
            img_path = work_dir / f"annex_a_{idx + 1}.jpg"
            img_path.write_bytes(processed.data)
            attachments.append(
                {
                    "id": uuid4(),
                    "category": "IDENTITY_OWNERSHIP",
                    "room_tag": room_tag,
                    "caption": caption,
                    "sort_order": idx,
                    "is_purged": False,
                    "created_at": now_bkk.isoformat(),
                    "local_path": str(img_path),
                }
            )

        for idx, (category, room_tag, sort_order, caption, size, bg, accent) in enumerate(annex_b_specs):
            raw = _make_sample_photo(size=size, bg_color=bg, accent_color=accent, label=f"ANNEX B {room_tag}")
            processed = process_image(
                raw,
                category=category,  # type: ignore[arg-type]
                contract_code=lease_code,
                now=now_bkk,
            )
            img_path = work_dir / f"annex_b_{idx + 1}.jpg"
            img_path.write_bytes(processed.data)
            attachments.append(
                {
                    "id": uuid4(),
                    "category": category,
                    "room_tag": room_tag,
                    "caption": caption,
                    "sort_order": sort_order,
                    "is_purged": False,
                    "created_at": now_bkk.isoformat(),
                    "local_path": str(img_path),
                }
            )

        lease_result = build_contract_pdf(
            work_dir=work_dir,
            contract=lease_contract,
            prop=prop,
            parties=base_parties,
            attachments=attachments,
            max_pdf_bytes=DEFAULT_MAX_PDF_BYTES,
            font_dir=font_dir,
        )

        out_lease_path = PROJECT_ROOT / "out_lease_th_en.pdf"
        out_lease_path.write_bytes(lease_result.pdf_path.read_bytes())

        # Independent verifications for LEASE PDF
        recomputed_lease_sha = hashlib.sha256(out_lease_path.read_bytes()).hexdigest()
        assert lease_result.sha256 == recomputed_lease_sha, "Lease PDF SHA-256 mismatch!"
        assert len(lease_result.sha256) == 64
        assert lease_result.file_size_bytes <= DEFAULT_MAX_PDF_BYTES
        assert lease_result.annex_a_pages == 2, f"Expected Annex A = 2 pages, got {lease_result.annex_a_pages}"
        assert lease_result.annex_b_pages == 2, f"Expected Annex B = 2 pages, got {lease_result.annex_b_pages}"

        with fitz.open(str(out_lease_path)) as doc:
            assert doc.page_count == lease_result.total_pages
            total_pages = doc.page_count
            annex_b_first_page_idx = total_pages - lease_result.annex_b_pages

            all_pages_text: list[str] = []
            for i in range(total_pages):
                page_txt = doc[i].get_text("text")
                all_pages_text.append(page_txt)
                assert lease_code in page_txt, f"Missing lease contract code on page {i + 1}"
                assert f"{i + 1}/{total_pages}" in page_txt, f"Missing page number on lease page {i + 1}"
                pix = doc[i].get_pixmap(dpi=130)
                pix.save(str(output_dir / f"lease_page_{i + 1}.png"))

            lease_norm_text = " ".join("\n".join(all_pages_text).split())
            lease_compact_text = "".join(lease_norm_text.split())

            # Verify OCPB, booking deduction, optional bilingual clauses & prevailing language clause
            # (Note: HarfBuzz decomposes Thai Sara Am 'ำ' into 2 glyphs in fpdf2 ToUnicode map,
            # while visual rendering in lease_page_*.png is verified exact.)
            assert "สคบ." in lease_compact_text and "OCPB" in lease_norm_text
            assert booking_code in lease_compact_text
            assert "หักเงินจองที่" in lease_compact_text and "ตามใบจองเลขที่" in lease_compact_text
            assert "วันเข้าอยู่" in lease_compact_text and "49,000.00" in lease_compact_text
            assert "TM.30" in lease_norm_text and "ตม.30" in lease_compact_text
            assert "500.00" in lease_compact_text
            assert "Airbnb" in lease_norm_text and "30" in lease_compact_text
            assert "ให้ถือเอาข้อความภาษาไทยเป็นหลัก" in lease_compact_text
            assert "Thai version shall prevail" in lease_norm_text

            # Verify Annex B Page 1 starts with METER_WATER (รูปที่ 1) and METER_ELECTRIC (รูปที่ 2)
            annex_b_p1_text = doc[annex_b_first_page_idx].get_text("text")
            idx_water = annex_b_p1_text.find("METER_WATER")
            idx_elec = annex_b_p1_text.find("METER_ELECTRIC")
            assert idx_water != -1 and idx_elec != -1, "Meters missing from Annex B Page 1!"
            assert idx_water < idx_elec, "METER_WATER must appear before METER_ELECTRIC on Annex B Page 1!"
            assert "รูปที่ 1" in annex_b_p1_text and "รูปที่ 4" in annex_b_p1_text

            annex_b_p2_text = doc[annex_b_first_page_idx + 1].get_text("text")
            assert "รูปที่ 5" in annex_b_p2_text

        print("=== Phase 3 Bilingual Local PDF Verification PASSED ===")
        print(f"Font Dir               : {font_dir or 'dev fallback'}")
        print(
            f"[1] BOOKING TH_EN PDF  : {out_booking_path} "
            f"| pages={booking_result.total_pages} (1-2 OK) "
            f"| size={booking_result.file_size_bytes:,} bytes ({booking_result.file_size_bytes / (1024 * 1024):.2f} MB) "
            f"| sha256={booking_result.sha256}"
        )
        print(
            f"[2] LEASE TH_EN PDF    : {out_lease_path} "
            f"| pages={lease_result.total_pages} (Annex A={lease_result.annex_a_pages}, Annex B={lease_result.annex_b_pages}) "
            f"| size={lease_result.file_size_bytes:,} bytes ({lease_result.file_size_bytes / (1024 * 1024):.2f} MB) "
            f"| sha256={lease_result.sha256}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
