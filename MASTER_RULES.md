# MASTER_RULES — lease-contract-platform

กฎเหล็กควบคุมสถาปัตยกรรม ความปลอดภัย และข้อจำกัดด้านทรัพยากรของโปรเจกต์ **lease-contract-platform** (แผนทางลัด 2 แชตจบ — 0 บาท/เดือน) ทุกส่วนของโค้ดต้องบังคับใช้กฎเหล่านี้อย่างเคร่งครัด ห้ามละเมิดโดยไม่มีข้อยกเว้น

---

## 1. สถาปัตยกรรมฉบับเบาสุด (Zero-Cost Lightweight Invariants)
- **Container เดียวจบ (Single FastAPI Container):** รัน FastAPI (Python 3.12) Container เดียวบน **Render Free (512 MB RAM, `--workers 1`)** เสิร์ฟทั้ง REST API (`/api/v1/...`) และหน้าเว็บ PWA จาก **`static/index.html`** ที่ `/` (Same-Origin ไม่ต้องตั้งค่า CORS)
- **Database:** ใช้ฐานข้อมูล **`lease_db`** ใน **Neon PostgreSQL 16+** โปรเจกต์เดิม ผ่าน `psycopg` v3 และบังคับ **`sslmode=require`** เสมอ (8 ตารางหลัก + 5 Integrity Triggers)
- **ตัดส่วนเกินออกทั้งหมด (Strict Exclusions):**
  - ❌ **ห้ามสร้างระบบ OTP** และ **ห้ามสร้างตาราง `signing_otps`**
  - ❌ **ห้ามใช้ Resend / SMTP** ส่งอีเมล
  - ❌ **ห้ามใช้ Redis / Celery / MinIO** และห้ามใช้ Payment Gateway เสียเงิน
  - ❌ **ไม่ต้องสร้าง GitHub Actions** (ใช้ Manual PDPA Purge ผ่าน API ของเจ้าของแทน Cron)
- **ใช้ Scoped Signing Link แทน OTP:**
  - เจ้าของกดสร้างลิงก์เชิญเฉพาะคู่สัญญา (`POST /api/v1/contracts/{id}/parties/{party_id}/invite-link`) ได้ JWT อายุ 7 วัน ผูก `contract_id`, `party_id`, `role`, `scope="SIGN_PARTY"` คืนลิงก์ `/?sign_token=...` สำหรับส่งทาง LINE
  - ลูกค้าเปิดบนมือถือ โอนเงิน/แนบสลิป ติ๊กยอมรับเงื่อนไข (`accepted_terms: true`) และวาดลายเซ็นลงนามได้ทันที (`POST /api/v1/contracts/{id}/sign`)
  - ลิงก์ถูกล็อกสิทธิ์เฉพาะ `contract_id` + `party_id` นั้น ห้ามดูสัญญาอื่น ห้ามกด `verify` สลิปแทนเจ้าของ (`403`) และใช้เซ็นซ้ำไม่ได้หลัง `sign_status = 'SIGNED'` (`409 ALREADY_SIGNED`)
- **PromptPay EMVCo QR (0 บาท):** สร้าง Payload (`CRC16-CCITT`) ล็อกยอดเงินจองฝั่ง Server และสร้าง QR PNG Base64 ด้วย `qrcode` ล้วนใน RAM

---

## 2. RAM 512 MB Guard (Render Free Guardrails)
- รัน Uvicorn ด้วย **`--workers 1 --proxy-headers --forwarded-allow-ips=*`** เสมอ
- สร้าง PDF ด้วย **`fpdf2` + `uharfbuzz` + `PyMuPDF`** เท่านั้น (~30–50 MB/งาน) ห้ามใช้ Headless Browser (Chromium / Playwright / WeasyPrint)
- ครอบการสร้าง PDF เบื้องหลังด้วย **`asyncio.Semaphore(1)`** + **PostgreSQL Advisory Lock (`pg_try_advisory_lock`)** กันงานซ้อน
- สั่ง `background_tasks.add_task(...)` **หลัง `conn.commit()` สำเร็จเท่านั้น**
- ประมวลผล PDF ภายใน **`tempfile.TemporaryDirectory()`** และเรียก **`gc.collect()`** ทันทีหลังจบงานทุกครั้ง
- ตรวจรับและประมวลผลภาพอัปโหลดใน RAM ด้วย `pillow-heif` + `Image.MAX_IMAGE_PIXELS = 45_000_000` (≤ 10 MB, ย่อด้านยาวสุด ≤ 1,600 px) และปิดวัตถุ Pillow (`img.close()`) ทันที

---

## 3. Zero Public Files & Manual PDPA Purge
- **ห้ามเก็บไฟล์รูปภาพ สลิปโอนเงิน ลายเซ็น หรือ PDF ใน Public Bucket โดยเด็ดขาด**
- จัดเก็บผ่าน **Private Storage Adapter (`app/storage.py`)** รองรับ 3 Provider (`STORAGE_PROVIDER`):
  - `supabase`: Supabase Storage REST API ผ่าน `httpx` (ไม่ใช้ SDK หนัก, ใช้เฉพาะ `/object/authenticated/` และ `/object/sign/`)
  - `r2`: Cloudflare R2 ผ่าน `boto3` (`s3v4`, Private Bucket)
  - `local`: `.local_storage/` พร้อม Signed Token ชั่วคราวผ่าน `GET /api/v1/storage/local?token=...` สำหรับทดสอบบนเครื่อง
- ทุกไฟล์เปิดดูผ่าน **Signed URL อายุสูงสุด 600 วินาที (10 นาที)** พร้อม Header **`Cache-Control: no-store, private`**
- **PDPA Consent & Manual Identity Purge:**
  - รูปหมวด `IDENTITY_OWNERSHIP` ต้องมีบันทึกความยินยอมใน `pdpa_consents` ก่อนอัปโหลด
  - เจ้าของสามารถสั่งลบไฟล์ยืนยันตัวตนด้วยตนเองผ่าน **`POST /api/v1/contracts/{id}/purge-identity`** เมื่อสัญญาอยู่สถานะ `ENDED` / `VOID` / `EXPIRED` / `FORFEITED`: ลบไฟล์จริงออกจาก Private Storage และอัปเดตเฉพาะ `is_purged = TRUE, purged_at = NOW()` ผ่านข้อยกเว้น Trigger พร้อมบันทึก `PDPA_IDENTITY_PURGED` ลง `contract_audit_logs`

---

## 4. Immutability, 50-Photo Quota, Anti-Double-Booking & OCPB 3 เดือน
บังคับทั้งระดับ **API Layer** และ **PostgreSQL Constraints / Partial Index / 5 Triggers**:
- **Immutability Lock (`P0001` / `CONTRACT_LOCKED`):**
  - `trg_auto_lock_contract_on_sign`: ตั้ง `is_locked = TRUE` และ `locked_at` ทันทีเมื่อฝ่ายแรกเซ็น
  - `trg_guard_locked_contract`: บล็อก `DELETE` และการแก้เนื้อหา/ราคา/ภาษา/ยอดจองหลังล็อก อนุญาตเฉพาะ `status`, `pdf_status`, `pdf_error_message`, ข้อมูล PDF แบบ **Write-Once** และ `updated_at`
  - `trg_guard_contract_attachments`: ล็อกแถว `contracts` ด้วย `SELECT ... FOR UPDATE`, ห้ามเพิ่ม/ลบ/แก้เมื่อล็อก เปิดข้อยกเว้นเฉพาะ `is_purged = TRUE` + `purged_at` ของหมวด `IDENTITY_OWNERSHIP`
  - `trg_guard_locked_contract_parties`: ห้ามเพิ่ม/ลบ/แก้รายชื่อหลังล็อก แต่เปิดให้ฝ่ายที่เหลือลงนามต่อได้
  - `trg_guard_locked_contract_payments`: ห้ามแก้ `amount` / `promptpay_target` / `bank_account_info` หรือ `DELETE` หลังล็อก แต่เปิดให้เจ้าของอัปเดตผลตรวจสลิป (`VERIFIED`/`REJECTED`) และลูกค้าส่งสลิปใหม่เมื่อถูก `REJECTED` (รายการที่ `VERIFIED` แล้วห้ามแก้/ลบซ้ำด้วย `P0004` / `PAYMENT_VERIFIED_IMMUTABLE`)
- **50-Photo Quota (`P0002` / `ATTACHMENT_LIMIT_REACHED`):** จำกัดสูงสุด 50 รูปต่อสัญญา ตรวจใน Trigger พร้อม `SELECT ... FOR UPDATE` กัน Race Condition
- **No Double-Booking (`409 PROPERTY_ALREADY_BOOKED`):** Partial Unique Index `idx_unique_active_booking_per_property ON contracts (property_id) WHERE document_type = 'BOOKING' AND status IN ('PENDING_SIGNATURE', 'ACTIVE')`
- **OCPB 3 เดือน (`chk_ocpb_deposit_limit` / `422 OCPB_DEPOSIT_EXCEEDED`):** เมื่อ `document_type = 'LEASE'` และ `is_business_operator = TRUE` บังคับ `(security_deposit + advance_rent) <= (monthly_rent * 3)`

---

## 5. Database URL Hygiene
- ทุกจุดที่อ่าน `DATABASE_URL` (`app/config.py`, `app/db.py`, `scripts/apply_sql.py`) ต้อง:
  - ตัดช่องว่าง, newline, เครื่องหมายคำพูดส่วนเกิน (`"`, `'`, `` ` ``) และคำนำหน้า `psql ` (กรณีคัดลอกจาก Neon Dashboard)
  - ตรวจสอบ scheme (`postgresql://` หรือ `postgres://`)
  - บังคับ **`sslmode=require`** (หรือ `verify-ca` / `verify-full`) ปฏิเสธ `sslmode=disable` ทันที

---

## 6. แผนส่งมอบ 2 แชตจบ
- **Chat 1 (Backend + DB + Docs + Docker/Render):** สร้างเอกสารควบคุม, ฐานข้อมูล 8 ตาราง + 5 Triggers + `scripts/apply_sql.py`, Core Modules (`storage`, `promptpay`, `image_processor`, `pdf_builder`), FastAPI Server ครบชุด (Scoped Link Direct E-Sign + Manual PDPA Purge + Mount `static/`) และ `Dockerfile` + `render.yaml` — **ห้ามแก้ไข `static/index.html` ในแชตที่ 1**
- **Chat 2 (Wire Frontend PWA + Deploy Render):** เชื่อมต่อ `static/index.html` เข้ากับ Backend API ทั้งหมด (Auth, Scoped Link `?sign_token=...`, Booking PromptPay QR & Slip, Convert-to-Lease, 50-Photo Attachments, Direct Canvas E-Sign ไม่มี OTP, Manual PDPA Purge, PDF Preview) และ Deploy ขึ้น Render Free + Neon `lease_db`
