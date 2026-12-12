"""Server-side EMVCo PromptPay QR payload & PNG generator (Zero-Cost, No Gateway).

Implements the Bank of Thailand / EMVCo Merchant-Presented QR Code standard:
- Supports Thai mobile numbers (10 digits starting with 0, or 66XXXXXXXXX),
  13-digit National ID / Tax ID, and 15-digit e-Wallet ID.
- Locks the exact transaction amount server-side (Tag 54 + Point of Initiation 12)
  so payers cannot alter the booking fee in their banking app.
- Computes CRC16-CCITT-FALSE (polynomial 0x1021, initial value 0xFFFF) for Tag 63.
- Generates QR code PNG strictly in RAM (BytesIO) and closes images immediately
  to stay within Render Free 512 MB RAM guardrails.
"""

from __future__ import annotations

import base64
import io
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import qrcode
from qrcode.constants import ERROR_CORRECT_M

from app.errors import AppError

PROMPTPAY_AID = "A000000677010111"
THB_CURRENCY_CODE = "764"
COUNTRY_CODE_TH = "TH"


def _tlv(tag: str, value: str) -> str:
    """Encode an EMVCo Tag-Length-Value segment."""
    if len(value) > 99:
        raise ValueError(f"EMVCo TLV value for tag '{tag}' exceeds 99 characters.")
    return f"{tag}{len(value):02d}{value}"


def crc16_ccitt_false(payload: str) -> str:
    """Compute 4-character uppercase hex CRC16-CCITT (poly 0x1021, init 0xFFFF)."""
    crc = 0xFFFF
    for byte in payload.encode("ascii"):
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def normalize_promptpay_target(raw_target: str) -> tuple[str, str, str]:
    """Validate and classify a PromptPay target into (sub_tag, encoded_value, normalized_digits).

    Returns:
        - sub_tag: '01' (mobile), '02' (national/tax ID), or '03' (e-Wallet)
        - encoded_value: EMVCo-formatted recipient identifier
        - normalized_digits: canonical digits for display/masking
    """
    digits = re.sub(r"\D+", "", (raw_target or "").strip())
    if not digits:
        raise AppError(
            status_code=422,
            error_code="INVALID_PROMPTPAY_TARGET",
            detail="กรุณาระบุหมายเลขพร้อมเพย์ (เบอร์มือถือ 10 หลัก, เลขบัตรประชาชน/ผู้เสียภาษี 13 หลัก หรือ e-Wallet 15 หลัก)",
        )

    # International Thai mobile format: +66XXXXXXXXX (11 digits) or 0066XXXXXXXXX (13 digits)
    if len(digits) == 11 and digits.startswith("66"):
        local_mobile = "0" + digits[2:]
        return "01", f"0066{digits[2:]}", local_mobile
    if len(digits) == 13 and digits.startswith("0066"):
        local_mobile = "0" + digits[4:]
        return "01", digits, local_mobile

    # Local Thai mobile number: 10 digits starting with 0
    if len(digits) == 10 and digits.startswith("0"):
        return "01", f"0066{digits[1:]}", digits

    # Thai National ID / Tax ID: 13 digits
    if len(digits) == 13:
        return "02", digits, digits

    # e-Wallet ID: 15 digits
    if len(digits) == 15:
        return "03", digits, digits

    raise AppError(
        status_code=422,
        error_code="INVALID_PROMPTPAY_TARGET",
        detail=(
            "รูปแบบหมายเลขพร้อมเพย์ไม่ถูกต้อง "
            "(รองรับเบอร์มือถือ 10 หลัก, เลขประจำตัวประชาชน/ผู้เสียภาษี 13 หลัก หรือ e-Wallet 15 หลัก)"
        ),
    )


def mask_promptpay_target(raw_target: str) -> str:
    """Return a privacy-friendly masked representation of a PromptPay target."""
    digits = re.sub(r"\D+", "", (raw_target or "").strip())
    if len(digits) == 11 and digits.startswith("66"):
        digits = "0" + digits[2:]
    elif len(digits) == 13 and digits.startswith("0066"):
        digits = "0" + digits[4:]

    if len(digits) == 10:
        return f"{digits[:3]}-XXX-{digits[-4:]}"
    if len(digits) == 13:
        return f"{digits[0]}-XXXX-XXXXX-{digits[-3:-1]}-{digits[-1]}"
    if len(digits) == 15:
        return f"{digits[:3]}-XXXXXXXX-{digits[-4:]}"
    return "XXXX"


def generate_promptpay_payload(
    target: str,
    amount: Decimal | float | int | str | None = None,
) -> str:
    """Build an EMVCo-compliant PromptPay QR payload string (static or server-locked dynamic).

    Follows Bank of Thailand / EMVCo Merchant-Presented QR standard:
    - Tag 00: Payload Format Indicator ('01')
    - Tag 01: Point of Initiation ('12' dynamic when amount is provided, '11' static otherwise)
    - Tag 29: Merchant Account Info (AID 'A000000677010111' + subtag '01' mobile / '02' tax ID / '03' e-Wallet)
    - Tag 53: Transaction Currency ('764' = THB)
    - Tag 54: Transaction Amount (2 decimal places, omitted if amount is None)
    - Tag 58: Country Code ('TH')
    - Tag 63: CRC16-CCITT (poly=0x1021, init=0xFFFF) appended after '6304'
    """
    sub_tag, encoded_target, _normalized = normalize_promptpay_target(target)

    amount_str: str | None = None
    if amount is not None:
        try:
            dec = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError) as exc:
            raise AppError(
                status_code=422,
                error_code="INVALID_PAYMENT_AMOUNT",
                detail="จำนวนเงินสำหรับสร้าง PromptPay QR ไม่ถูกต้อง",
            ) from exc
        if dec <= Decimal("0"):
            raise AppError(
                status_code=422,
                error_code="INVALID_PAYMENT_AMOUNT",
                detail="จำนวนเงินสำหรับสร้าง PromptPay QR ต้องมากกว่า 0 บาท",
            )
        amount_str = f"{dec:.2f}"

    merchant_account_info = _tlv("00", PROMPTPAY_AID) + _tlv(sub_tag, encoded_target)

    parts = [
        _tlv("00", "01"),  # Payload Format Indicator
        _tlv("01", "12" if amount_str is not None else "11"),  # 12 = Dynamic/locked amount, 11 = Static
        _tlv("29", merchant_account_info),  # PromptPay Merchant Account Info
        _tlv("53", THB_CURRENCY_CODE),  # THB (764)
    ]
    if amount_str is not None:
        parts.append(_tlv("54", amount_str))
    parts.append(_tlv("58", COUNTRY_CODE_TH))

    payload_without_crc = "".join(parts) + "6304"
    checksum = crc16_ccitt_false(payload_without_crc)
    return payload_without_crc + checksum


def build_promptpay_emvco_payload(
    target: str,
    *,
    amount: Decimal | float | int | str | None = None,
) -> str:
    """Alias for generate_promptpay_payload (keyword-only amount for backwards compatibility)."""
    return generate_promptpay_payload(target, amount)


def render_promptpay_qr_png_bytes(
    emvco_payload: str,
    *,
    box_size: int = 8,
    border: int = 2,
) -> bytes:
    """Render an EMVCo payload into a crisp PNG QR code purely in memory."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(emvco_payload)
    qr.make(fit=True)

    pil_img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
    buf = io.BytesIO()
    try:
        pil_img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        if hasattr(pil_img, "close"):
            try:
                pil_img.close()
            except Exception:
                pass
        buf.close()


def generate_promptpay_qr_png(
    target: str,
    amount: Decimal | float | int | str | None = None,
    *,
    box_size: int = 8,
    border: int = 2,
) -> bytes:
    """Generate a PromptPay EMVCo QR code as PNG bytes purely in RAM (0 THB, no gateway)."""
    payload = generate_promptpay_payload(target, amount)
    return render_promptpay_qr_png_bytes(payload, box_size=box_size, border=border)


def generate_promptpay_qr_data_url(
    target: str,
    *,
    amount: Decimal | float | int | str | None = None,
) -> tuple[str, str]:
    """Return (emvco_payload, 'data:image/png;base64,...') for server-locked PromptPay QR."""
    payload = generate_promptpay_payload(target, amount)
    png_bytes = render_promptpay_qr_png_bytes(payload)
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return payload, f"data:image/png;base64,{b64}"
