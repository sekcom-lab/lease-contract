# ARCHITECTURE — lease-contract-platform

สถาปัตยกรรมระบบแบบ **100% Free Tier (0 บาท/เดือน)** ออกแบบให้ทำงานเสถียรภายใต้ข้อจำกัด RAM 512 MB โดยไม่ใช้ Redis, Celery, MinIO, Caddy, VPS หรือ Payment Gateway เสียเงิน

---

## 1. System Architecture Diagram

```mermaid
flowchart LR
    User["ผู้ให้เช่า / ผู้เช่า / ลูกค้าจอง\n(Mobile & Desktop Browser / PWA)"]

    subgraph Vercel["Vercel (Free Tier)"]
        Web["Next.js App Router\nTypeScript + Tailwind + PWA\n(web/)"]
    end

    subgraph Render["Render Free (512 MB RAM, 1 Container)"]
        API["FastAPI (Python 3.12)\nUvicorn --workers 1\n---\n• Auth (JWT + Guest Token) & OCPB\n• Booking + PromptPay EMVCo QR (qrcode)\n• Image Pipeline (Pillow + heif + magic)\n• Bilingual PDF (fpdf2 + uharfbuzz + PyMuPDF)\n• asyncio.Semaphore(1) + BackgroundTasks"]
    end

    subgraph Data["Managed Free-Tier Services"]
        Neon[("Neon PostgreSQL (9 Tables)\npsycopg v3 | sslmode=require\n---\n• users, properties, contracts\n• contract_parties, contract_attachments\n• contract_payments, signing_otps\n• pdpa_consents, contract_audit_logs\n• Advisory Lock + Partial Unique Index\n• Triggers P0001 / P0002 / P0003 / P0004")]
        Storage[("Private Object Storage\nSTORAGE_PROVIDER:\n• supabase (httpx REST API)\n• r2 (boto3 S3 API)\nPrivate Bucket + 10m Signed URL")]
        Resend["Resend Email API\n(OTP & Signing Notifications)"]
    end

    subgraph GHA["GitHub Actions (Cron)"]
        Purge["02:00 ICT (19:00 UTC)\nPDPA Purge Job\n(HTTP POST + Cron Secret)"]
        Backup["03:00 ICT (20:00 UTC)\nNeon Encrypted pg_dump Backup"]
    end

    User -->|HTTPS| Web
    Web -->|HTTPS REST API + JWT / Guest Token| API
    User -.->|"Signed URL (10m, no-store)"| Storage

    API -->|SQL / Advisory Lock| Neon
    API -->|Upload / Delete / Sign URL| Storage
    API -->|HTTPS API| Resend

    Purge -->|HTTPS POST| API
    Backup -->|pg_dump sslmode=require| Neon
```

---

## 2. บทบาทของแต่ละส่วนประกอบ (Component Responsibilities)

| ส่วนประกอบ | เทคโนโลยี / ผู้ให้บริการ | หน้าที่หลัก | เหตุผลที่เลือก (Free Tier Fit) |
| :--- | :--- | :--- | :--- |
| **Frontend / PWA** | Next.js App Router + TypeScript + Tailwind + PWA บน **Vercel** | UI ใบจอง, สัญญา 2 ภาษา, สแกน PromptPay QR/แนบสลิป, อัปโหลดรูป, เซ็น OTP, ติดตั้งลงมือถือ | โฮสต์ฟรี มี CDN และ HTTPS อัตโนมัติ ไม่กิน RAM ฝั่ง Backend |
| **Backend + Media + PDF** | FastAPI (Python 3.12) บน **Render Free** (Single Docker Container) | REST API, PromptPay EMVCo QR (`qrcode`), ล้าง EXIF/ประทับลายน้ำ-วันเวลา, สร้าง PDF `TH`/`EN`/`TH_EN` | รวมทุกอย่างใน Container เดียว ต้นทุน 0 บาท/เดือน |
| **Database & Locks** | **Neon PostgreSQL** (`psycopg` v3, `sslmode=require`, 9 ตาราง) | เก็บสัญญา, ใบจอง, การชำระเงิน/สลิป, PDPA consent, OTP hash (`signing_otps`), Advisory Lock, Partial Unique Index กันจองซ้อน และ Triggers `P0001`–`P0004` | แทนที่ Redis ด้วยตาราง DB + Advisory Lock บน Serverless Postgres ฟรี |
| **Private Storage** | **Supabase Storage** (`httpx`) หรือ **Cloudflare R2** (`boto3`) สลับผ่าน `STORAGE_PROVIDER` | เก็บรูปแนบ สลิปโอนเงิน และ PDF แบบ Private + ออก Signed URL อายุ 10 นาที | ไม่ต้องรัน MinIO; Supabase ไม่ต้องผูกบัตรเครดิต ส่วน R2 รองรับขยายตัว Egress 0 บาท |
| **Email / OTP** | **Resend** | ส่งรหัส OTP ยืนยันการลงนามและแจ้งเตือนคู่สัญญา | เรียก REST API ผ่าน `httpx` ได้โดยตรง ไม่ต้องตั้ง SMTP server |
| **Scheduled Jobs** | **GitHub Actions** | 02:00 ICT ยิง PDPA Purge, 03:00 ICT รัน `pg_dump` สำรอง Neon | แทน Celery Beat ได้สมบูรณ์โดยไม่กิน RAM บน Render |

---

## 3. โครงสร้าง 9 ตารางหลักใน Neon PostgreSQL
1. `users` — บัญชีผู้ใช้งาน/ผู้ให้เช่า
2. `properties` — ทรัพย์สิน (`CONDO` / `HOUSE` / `TOWNHOME`) พร้อม `property_specs JSONB` (รองรับชื่อและที่อยู่ภาษาอังกฤษ)
3. `contracts` — เอกสารทั้ง `BOOKING` (`BK-YYYY-XXXXXX`) และ `LEASE` (`RC-YYYY-XXXXXX`), `language_mode` (`TH`/`EN`/`TH_EN`), กฎ สคบ., ข้อมูล PDF (`SHA-256`, `page_count`), และ Partial Unique Index ป้องกันจองซ้อน
4. `contract_parties` — คู่สัญญา ลำดับการลงนาม ลายมือชื่อ PNG และบันทึกการยืนยัน
5. `contract_attachments` — รูปภาพภาคผนวก 3 หมวด (`IDENTITY_OWNERSHIP`, `CHECKIN_CONDITION`, `INVENTORY`) สูงสุด 50 รูป/สัญญา
6. `contract_payments` — รายการเงินจอง/การโอน PromptPay, สลิปโอนเงิน, สถานะตรวจรับ (`PENDING` / `SLIP_UPLOADED` / `VERIFIED` / `REJECTED`) พร้อม Trigger `P0004`
7. `signing_otps` — รหัส OTP แบบ Hash พร้อมเวลาหมดอายุและจำนวนครั้งที่ลองผิด (แทน Redis)
8. `pdpa_consents` — บันทึกความยินยอม PDPA ก่อนอัปโหลดเอกสารหมวด `IDENTITY_OWNERSHIP`
9. `contract_audit_logs` — บันทึกประวัติเหตุการณ์สำคัญ (Immutable Audit Trail ปลอด PII)

---

## 4. การจัดการทรัพยากรภายใต้กรอบ 512 MB RAM (Render Free)
1. **Single Worker:** Uvicorn รันด้วย `--workers 1` ลด Base Memory เหลือ ~60–90 MB
2. **Serialized PDF Generation:** คุมด้วย `asyncio.Semaphore(1)` และสั่ง `BackgroundTasks` **หลัง `conn.commit()` เท่านั้น**
3. **Low-RAM Bilingual PDF Stack:** `fpdf2` + `uharfbuzz` + `PyMuPDF` (~30–50 MB/งาน) รองรับฟอนต์ `Sarabun` ทั้งไทยและอังกฤษ
4. **Immediate Cleanup:** ใช้ `tempfile.TemporaryDirectory()` ลบไฟล์ชั่วคราวทันที และเรียก `gc.collect()` หลังจบงานสร้าง PDF ทุกครั้ง

---

## 5. ขอบเขตความปลอดภัย (Security Boundaries)
- **Transport:** บังคับ HTTPS ตลอดเส้นทาง และบังคับ `sslmode=require` สำหรับ Neon PostgreSQL
- **Private Media Access:** ไม่มี Public Bucket/Public URL; ทุกไฟล์รูป สลิป และ PDF เข้าถึงผ่าน Signed URL อายุ 600 วินาที พร้อม `Cache-Control: no-store, private`
- **Production Guards:** Fail-fast หากเปิด `DEBUG_EXPOSE_OTP=true` ใน Production และตรวจสอบ Cron Secret Header แบบ Constant-Time (`hmac.compare_digest`)
- **Non-Root Container:** Docker image รันด้วยผู้ใช้ non-root บนพอร์ต `${PORT:-8000}`
