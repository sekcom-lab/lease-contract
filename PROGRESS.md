# PROGRESS — lease-contract-platform (2-Chat Shortcut Plan)

สถานะการพัฒนาโปรเจกต์ **lease-contract-platform** (สถาปัตยกรรมฉบับเบาสุด 0 บาท/เดือน: Single FastAPI Container บน Render Free 512 MB RAM + Neon PostgreSQL `lease_db` + Private Storage + Scoped Signing Link แทน OTP)

---

## Chat 1: Backend + Database + Docs + Docker/Render

> กฎควบคุม: **ห้ามแก้ไข `static/index.html` ในแชตที่ 1**

- [x] **1. เอกสารควบคุม**
  - [x] `MASTER_RULES.md` — สรุปกฎเหล็กฉบับเบาสุด (RAM 512 MB, Zero Public Files, Scoped Link แทน OTP, ตัด OTP/Resend/Redis/Celery/MinIO/GitHub Actions, Immutability Lock, 50-Photo Quota, No Double-Booking, OCPB 3 เดือน, Manual PDPA Purge, Database URL Hygiene)
  - [x] `PROGRESS.md` — เช็กลิสต์แบ่ง Chat 1 และ Chat 2
- [x] **2. ฐานข้อมูล Neon PostgreSQL (`lease_db`)**
  - [x] `sql/01_schema.sql` — 10 ENUMs, **8 ตาราง** (`users`, `properties`, `contracts`, `contract_parties`, `contract_attachments`, `contract_payments`, `pdpa_consents`, `contract_audit_logs` — ไม่มี `signing_otps`), Constraints (`chk_valid_lease_dates`, `chk_booking_requires_amount`, `chk_ocpb_deposit_limit`) และ Partial Unique Index `idx_unique_active_booking_per_property`
  - [x] `sql/02_triggers.sql` — 5 Integrity Triggers (`trg_auto_lock_contract_on_sign`, `trg_guard_locked_contract`, `trg_guard_contract_attachments`, `trg_guard_locked_contract_parties`, `trg_guard_locked_contract_payments`)
  - [x] `scripts/apply_sql.py` — รัน `01_schema.sql` + `02_triggers.sql` พร้อม URL Hygiene, บังคับ `sslmode=require`, และตรวจสอบ 10 ENUMs / 8 ตาราง / 5 Triggers
- [x] **3. Core Modules (`app/`)**
  - [x] `app/config.py` & `app/db.py` & `app/errors.py` — Database URL Hygiene + `sslmode=require` + Fail-Fast Guards (ไม่มี OTP/Resend/Cron config)
  - [x] `app/storage.py` — Private Storage Adapter (`supabase` via `httpx`, `r2` via `boto3` S3v4, `local` `.local_storage/` + signed token, TTL ≤ 600s)
  - [x] `app/promptpay.py` — PromptPay EMVCo Payload (`CRC16-CCITT`) ล็อกยอดฝั่ง Server + QR PNG Base64 ด้วย `qrcode`
  - [x] `app/image_processor.py` — `pillow-heif`, `MAX_IMAGE_PIXELS=45_000_000`, Magic Bytes (JPG/PNG/WebP/HEIC, ≤ 10 MB), EXIF transpose, sRGB, ล้าง EXIF/GPS, ย่อ ≤ 1,600 px, ลายน้ำ `Sarabun` (`RAQM`) ครบ 3 แบบ (`IDENTITY_OWNERSHIP`, `CHECKIN_CONDITION`/`INVENTORY`, `PAYMENT_SLIP`)
  - [x] `app/pdf_builder.py` — `fpdf2` + `uharfbuzz` + `PyMuPDF`, 3 โหมดภาษา (`TH`, `EN`, `TH_EN` คู่ขนาน 85mm/85mm + Prevailing Language Clause), โหมด `BOOKING` (1–2 หน้า + ฝังสลิป) และ `LEASE` (แถบ สคบ., หักยอดจอง, ลายเซ็น 2 ฝ่าย, ภาคผนวก ก 2 รูป/หน้า, ภาคผนวก ข 4 รูป/หน้า มิเตอร์หน้าแรก), Adaptive Compression ≤ 18 MB, เลขหน้าต่อเนื่อง, SHA-256, `gc.collect()`
- [x] **4. FastAPI Server (`app/main.py`, `app/auth.py`, `app/schemas.py`)**
  - [x] Auth: `POST /api/v1/auth/register`, `POST /api/v1/auth/login` (`PBKDF2-HMAC` + JWT), `GET /api/v1/auth/me`
  - [x] Scoped Signing Link: `POST /api/v1/contracts/{id}/parties/{party_id}/invite-link` (เฉพาะเจ้าของ, JWT 7 วัน ผูก `contract_id`, `party_id`, `role`, `scope="SIGN_PARTY"`, คืน `/?sign_token=...`)
  - [x] Core Endpoints: `GET /health`, Properties CRUD, Contracts CRUD + `/parties`, `/submit`, `/void`, `/expire`
  - [x] Booking Payments: `POST/GET /payments`, `GET /payments/{pid}/qr`, `POST /payments/{pid}/slip`, `GET /payments/{pid}/slip/signed-url`, `POST /payments/{pid}/verify` (เฉพาะ `LANDLORD`/`AGENT`)
  - [x] `POST /api/v1/contracts/{booking_id}/convert-to-lease` (Transaction เดียว: สร้าง `RC-YYYY-XXXXXX`, คัดลอกห้อง/ภาษา/คู่สัญญา, หักยอดจอง, ตรวจ สคบ. 3 เดือน, ปิดใบจองเป็น `ENDED`)
  - [x] Attachments & Manual PDPA: `POST /consents`, `POST /attachments`, `PATCH /attachments/reorder`, `DELETE /attachments/{att_id}`, `POST /attachments/signed-urls`, **`POST /api/v1/contracts/{id}/purge-identity`** (เฉพาะเจ้าของ เมื่อสถานะ `ENDED`/`VOID`/`EXPIRED`/`FORFEITED` ลบไฟล์จาก Storage + `is_purged=TRUE, purged_at=NOW()` + Audit Log `PDPA_IDENTITY_PURGED`)
  - [x] Direct Atomic E-Sign (ไม่มี OTP): `POST /api/v1/contracts/{id}/sign` (`signature_image_base64`, `accepted_terms: true`, `FOR UPDATE`, ตรวจลำดับคิว, กฎตรวจสลิปใบจอง, `SCOPED_LINK_ESIGN`/`ACCOUNT_ESIGN`, สั่ง Background PDF หลัง `conn.commit()` เท่านั้น)
  - [x] PDF & Audit: `GET /pdf/status`, `GET /pdf/signed-url`, `POST /pdf/retry`, `GET /audit-logs`
  - [x] Same-Origin Static Mount: Mount `/static` และเสิร์ฟ `static/index.html` ที่ `/` (ไม่แก้ `static/index.html`)
- [x] **5. Infrastructure**
  - [x] `requirements.txt`
  - [x] `Dockerfile` (`python:3.12-slim-bookworm`, `libmagic1`, `libheif1`, `libraqm0`, `libfribidi0`, `libharfbuzz0b`, `Sarabun-Regular/Bold.ttf`, build-time check `raqm`/`uharfbuzz`/`qrcode`, non-root `appuser`, `uvicorn --workers 1 --proxy-headers --forwarded-allow-ips=*`)
  - [x] `render.yaml`, `.env.example`, `.gitignore`
- [x] **6. Verification (Chat 1 Gate)**
  - [x] รัน `scripts/apply_sql.py --dry-run` ผ่าน (ยังไม่มีไฟล์ `.env` ในเครื่อง — พร้อมรัน `python scripts/apply_sql.py` ขึ้น Neon `lease_db` ทันทีเมื่อใส่ `DATABASE_URL` ใน `.env`)
  - [x] ทดสอบสร้าง PDF ตัวอย่างทั้ง `BOOKING` (`out_booking_th_en.pdf`, 2 หน้า, 0.08 MB) และ `LEASE` (`out_lease_th_en.pdf`, 7 หน้า, Annex A=2, Annex B=2, 0.53 MB) โหมด `TH_EN` ผ่านครบ
  - [x] ทดสอบ Backend Endpoints (`python -m pytest tests/test_chat1_backend.py -v`: 4/4 PASSED — Auth, 7-day Scoped Signing Link, Direct Atomic E-Sign ไม่มี OTP, Booking Payment Guard, Convert-to-Lease, Manual PDPA Purge, Local Private Storage)
  - [x] ยืนยันว่า `static/index.html` ไม่ถูกแก้ไขในแชตนี้ (SHA-256 ตรงเดิม 100%)

---

## Chat 2: Wire Frontend PWA (`static/index.html`) + Deploy Render Free

- [x] **1. PWA ที่ปลอดภัยต่อข้อมูล PDPA**
  - [x] `static/manifest.json` — ตั้งชื่อ `LeaseFlow TH`, `display: "standalone"`, ไอคอน `/static/icon-192.png` (192x192 PNG) และ `/static/icon-512.png` (512x512 PNG), ตัดคำว่า OTP ออกทั้งหมด
  - [x] `static/sw.js` — อัปเดตเป็น `leaseflow-shell-v2`, **ห้ามแคช** ทุก Request ที่ขึ้นต้นด้วย `/api/`, มี `X-Amz-Signature=`, `token=`, `sign_token=`, `signer_token=`, `.pdf`, หรือ Header `Authorization` / `X-Signer-Token`
  - [x] `static/index.html` — เชื่อม `<link rel="manifest">`, Apple Web App Meta Tags, และ Service Worker Registration (`/sw.js`)
- [x] **2. เชื่อมหน้าเว็บ PWA ใน `static/index.html` เข้ากับ Backend API จริง (ไร้ OTP 100%)**
  - [x] Auth & Guest Signer Mode (`/?sign_token=...`): เก็บ JWT ใน `sessionStorage`, ล้าง `sign_token` ออกจาก URL Bar ทันที, ซ่อน Dashboard/ปุ่มสร้างสัญญา/ปุ่มตรวจสลิปในโหมดลูกค้า, แสดงสรุปเอกสาร 2 ภาษา
  - [x] Step 1: เชื่อม `POST /properties`, `POST/PATCH /contracts`, `POST /parties`, Live OCPB Compliance Bar (3 เดือน) และปุ่ม **"สร้างและคัดลอกลิงก์ให้ลูกค้าเซ็น (ส่งทาง LINE)"** (`POST /parties/{party_id}/invite-link`, อายุ 7 วัน = `10080` นาที) พร้อมปุ่มแชร์เข้า LINE / คัดลอก
  - [x] Step 2: Client-Side Pre-Resize ด้วย HTML5 Canvas (≤ 1,600 px, JPEG 0.85, จำกัดพร้อมกัน 2 ไฟล์), โหมด `BOOKING` (PromptPay QR จริง `/qr`, อัปโหลดสลิป `/slip`, สลิปลายน้ำ `/slip/signed-url`, เจ้าของกด `VERIFIED`/`REJECTED`), โหมด `LEASE` (โควตา `X / 50 รูป`, Modal PDPA ยิง `/consents`, อัปโหลด `/attachments`, Batch `/attachments/signed-urls` เก็บใน Memory เท่านั้น + Auto-Refresh 1 ครั้งเมื่อ `onError`, เรียงลำดับ/ลบ และ Read-Only เมื่อ `CONTRACT_LOCKED`)
  - [x] Step 3: **ตัดระบบ OTP / ช่องกรอก 6 หลัก / `debug_otp` ออกทั้งหมด**, เชื่อม `POST /submit`, แสดงลำดับคิว (`signing_order`), กล่องเตือน **Immutability Lock** สำหรับฝ่ายแรกที่เซ็น, ติ๊กยอมรับ (`accepted_terms`), กระดานวาดลายเซ็น Canvas (รองรับนิ้ว + ขยายเต็มจอแนวนอน) ส่งตรง `POST /api/v1/contracts/{id}/sign` (`signature_image_base64`), แปล Error Code 2 ภาษาครบถ้วน และ Escape HTML ทุกจุดกัน XSS
  - [x] Step 4: Poll `GET /pdf/status` ทุก 2 วินาที (มีปุ่ม Retry เมื่อ `FAILED`), ดู/ดาวน์โหลด PDF จริงจาก `/pdf/signed-url`, Web Share API, คัดลอก `SHA-256`, แท็บ `GET /audit-logs`, ปุ่ม **"แปลงใบจองเป็นสัญญาเช่าฉบับเต็ม"** (`POST /convert-to-lease` เฉพาะเจ้าของบน `BOOKING` สถานะ `ACTIVE`) และปุ่ม **"ลบไฟล์บัตร ปชช./โฉนด (PDPA)"** (`POST /purge-identity` เฉพาะเจ้าของเมื่อสถานะ `ENDED`/`VOID`/`EXPIRED`/`FORFEITED` พร้อม Modal ยืนยันก่อนลบ)
- [x] **3. Verification (Chat 2 Gate)**
  - [x] รัน Pytest (`tests/test_chat1_backend.py` + `tests/test_chat2_pwa.py`): 5/5 PASSED (ตรวจ `/`, `/static/manifest.json`, `/sw.js`, `/static/icon-192.png`, `/static/icon-512.png`, `/health` ตอบ `200`, ไม่มี `otp` หรือ `debug_otp` ค้าง)
  - [x] ทดสอบรัน Uvicorn บนเครื่อง (`--workers 1`) และทดสอบ End-to-End ผ่านเบราว์เซอร์จริง (Register -> Property -> Booking Draft -> Parties -> 7-Day LINE Invite Link -> PromptPay QR -> Submit -> Guest Signer Mode -> Direct Canvas E-Sign ไม่มี OTP -> Auto-Lock) ผ่านครบโดยมี **0 Console Errors**
- [ ] **4. Deploy ขึ้น Render Free** — ตั้งค่า Env Vars บน Render (`DATABASE_URL` ของ Neon `lease_db`, `JWT_SECRET`, `STORAGE_PROVIDER=supabase`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET=lease-private`) แล้วรัน `python scripts/apply_sql.py` ขึ้น Neon และ Deploy ผ่าน `render.yaml`
