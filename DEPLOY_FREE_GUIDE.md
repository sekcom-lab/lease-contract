# DEPLOY_FREE_GUIDE — คู่มือ Deploy ระบบสัญญาเช่าดิจิทัลแบบ 0 บาท/เดือน (100% Free Tier)

คู่มือฉบับสมบูรณ์สำหรับนำ **lease-contract-platform** ขึ้นใช้งานจริง (Production) โดยใช้บริการ Free Tier ทั้งหมด **5 บริการหลัก + UptimeRobot** (ไม่ใช้ Redis, Celery, MinIO, Caddy หรือ VPS ตามกฎใน `MASTER_RULES.md`)

---

## ภาพรวมบริการฟรีที่ใช้ทั้งหมด (0 บาท/เดือน)

| ลำดับ | บริการ | บทบาทในระบบ | ข้อควรระวังสำคัญ |
| :---: | :--- | :--- | :--- |
| **1** | **Neon PostgreSQL (Free)** | ฐานข้อมูลหลัก 9 ตาราง, 5 Triggers (`P0001`/`P0002`/`P0004`), Partial Unique Index กันจองซ้อน, `signing_otps`, Advisory Lock | บังคับ `?sslmode=require` เสมอ (เลือก Region **Singapore `ap-southeast-1`**) |
| **2** | **Supabase Storage** *(หรือ Cloudflare R2)* | Private Object Storage เก็บรูปภาพลายน้ำ ลายเซ็น และ PDF | **ต้องเป็น Private Bucket เท่านั้น** ห้ามเปิด Public |
| **3** | **Render Free (512 MB RAM)** | FastAPI Docker Container + Pillow + `fpdf2`/`uharfbuzz`/`PyMuPDF` | รัน `--workers 1`, ตั้ง `DEBUG_EXPOSE_OTP=false`, ตั้ง `CORS_ORIGINS` แบบเจาะจง |
| **4** | **Vercel (Hobby Free)** | Next.js App Router PWA (`web/`) ติดตั้งลงจอมือถือ iOS/Android ได้ | ตั้ง Root Directory เป็น `web` และตั้ง `NEXT_PUBLIC_API_BASE_URL` |
| **5** | **GitHub Actions + UptimeRobot** | Cron PDPA Purge (02:00 น. ไทย), Backup Neon (03:00 น. ไทย), ปิง `/health` ทุก 14 นาที | ตั้ง 4 Secrets ใน GitHub Repo + Monitor `/health` บน UptimeRobot |

> **บริการเสริมสำหรับส่งอีเมล OTP (ฟรี):** **Resend** (Free Tier ส่งได้ 3,000 อีเมล/เดือน, 100 อีเมล/วัน) ใช้กำหนด `RESEND_API_KEY` และ `EMAIL_FROM` บน Render

---

## ขั้นตอนที่ 1: สร้างฐานข้อมูล Neon PostgreSQL (Free Tier)

1. สมัครและสร้างโปรเจกต์ใหม่ที่ [https://neon.tech](https://neon.tech)
   - เลือก PostgreSQL **16** (หรือใหม่กว่า)
   - เลือก Region: **AWS Asia Pacific (Singapore) `ap-southeast-1`** เพื่อความเร็วสูงสุดในไทย
2. คัดลอก **Connection String** (เลือกแบบ Direct / Pooled ที่ลงท้ายด้วย `?sslmode=require`) เช่น:
   ```text
   postgresql://neondb_owner:PASSWORD@ep-xxxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require
   ```
3. รันสคริปต์สร้าง **9 ตาราง**, Constraints และ Database Triggers จากเครื่องของคุณครั้งเดียว:
   ```bash
   # กำหนด DATABASE_URL ในไฟล์ .env (ห้าม commit .env)
   python scripts/apply_sql.py
   ```
   ตรวจสอบว่าขึ้นข้อความสร้าง `sql/01_schema.sql` และ `sql/02_triggers.sql` สำเร็จโดยไม่มีข้อผิดพลาด

   **สิ่งที่ถูกสร้างในฐานข้อมูล:**

   | หมวด | รายการ |
   | :--- | :--- |
   | **9 ตาราง** | `users`, `properties`, `contracts` (รองรับ `document_type = BOOKING/LEASE` และ `language_mode = TH/EN/TH_EN`), `contract_parties`, `contract_attachments`, `contract_payments` (เงินจอง PromptPay + สลิป), `signing_otps`, `pdpa_consents`, `contract_audit_logs` |
   | **5 Triggers** | `trg_auto_lock_contract_on_sign` (ล็อกอัตโนมัติเมื่อฝ่ายแรกเซ็น), `trg_guard_locked_contract` (`P0001` ห้ามแก้สัญญาที่ล็อก + PDF write-once), `trg_guard_contract_attachments` (`P0001`/`P0002` โควตา 50 รูป), `trg_guard_locked_contract_parties`, `trg_guard_locked_contract_payments` (`P0004` ห้ามแก้ยอด/ลบรายการ `VERIFIED`) |
   | **Constraints/Index** | `chk_ocpb_deposit_limit` (เพดาน สคบ. 3 เดือน), Partial Unique Index `idx_unique_active_booking_per_property` (กันจองซ้อน → API `409 PROPERTY_ALREADY_BOOKED`) |

   > **อัปเกรดฐานข้อมูลเดิม (สร้างก่อนมีฟีเจอร์ใบจอง/2 ภาษา):** รันเพิ่ม `python scripts/apply_sql.py sql/03_booking_bilingual_payments.sql` (Idempotent — รันซ้ำได้ปลอดภัย)

---

## ขั้นตอนที่ 2: สร้าง Private Object Storage (เลือก 1 จาก 2 ตัวเลือก)

> **กฎเหล็กด้านความปลอดภัย (`MASTER_RULES.md`):** ห้ามเปิด Public Bucket เด็ดขาด ระบบจะเข้าถึงไฟล์ผ่าน Signed URL อายุ 10 นาทีเท่านั้น

### ตัวเลือก A: Supabase Storage (แนะนำ — ไม่ต้องผูกบัตรเครดิต)
1. สมัครและสร้างโปรเจกต์ที่ [https://supabase.com](https://supabase.com) (เลือก Region **Singapore**)
2. ไปที่ **Storage → New bucket**:
   - Name: `lease-private`
   - **Public bucket: ปิด (OFF / Private)**
3. ไปที่ **Project Settings → API** แล้วคัดลอกค่า 2 ตัว:
   - `Project URL` → ใช้เป็น `SUPABASE_URL` (เช่น `https://abcdefgh.supabase.co`)
   - `service_role` secret key → ใช้เป็น `SUPABASE_SERVICE_ROLE_KEY` (**เก็บเป็นความลับ ห้ามนำไปใส่ฝั่ง Frontend**)
4. ตั้งค่าบน Render: `STORAGE_PROVIDER=supabase` และ `SUPABASE_STORAGE_BUCKET=lease-private`

### ตัวเลือก B: Cloudflare R2 (ฟรี 10 GB/เดือน, Egress 0 บาท)
1. ไปที่ Cloudflare Dashboard → **R2 Object Storage → Create bucket**
   - Bucket name: `lease-private`
   - **ห้ามเปิด Public Development URL / Custom Public Domain**
2. ไปที่ **R2 → Manage R2 API Tokens → Create API token** (สิทธิ์ Object Read & Write เฉพาะ Bucket `lease-private`)
3. คัดลอกค่าต่อไปนี้ไปใส่บน Render:
   - `STORAGE_PROVIDER=r2`
   - `R2_ENDPOINT_URL=https://<ACCOUNT_ID>.r2.cloudflarestorage.com`
   - `R2_ACCESS_KEY_ID=<access-key-id>`
   - `R2_SECRET_ACCESS_KEY=<secret-access-key>`
   - `R2_BUCKET=lease-private`

---

## ขั้นตอนที่ 3: สมัคร Resend สำหรับส่งอีเมล OTP (Free Tier)

1. สมัครที่ [https://resend.com](https://resend.com)
2. ไปที่ **API Keys → Create API Key** แล้วคัดลอกค่า `re_...` → ใช้เป็น `RESEND_API_KEY`
3. ยืนยันโดเมนผู้ส่งใน **Domains** เพื่อตั้ง `EMAIL_FROM` (เช่น `noreply@yourdomain.com`) หรือใช้ `onboarding@resend.dev` ระหว่างทดสอบกับอีเมลเจ้าของบัญชี Resend

---

## ขั้นตอนที่ 4: Deploy Backend FastAPI บน Render Free (512 MB RAM)

1. Push โค้ดขึ้น GitHub Repository ของคุณ
2. เข้า [https://dashboard.render.com](https://dashboard.render.com) → **New → Blueprint** (อ่านจาก `render.yaml` อัตโนมัติ) หรือ **New → Web Service** (เลือก Runtime: **Docker**, Plan: **Free**, Region: **Singapore**, Health Check Path: `/health`)
3. สร้างรหัสสุ่มความยาวอย่างน้อย 32 ไบต์สำหรับ `JWT_SECRET` และ `INTERNAL_CRON_SECRET`:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
4. ตั้งค่า **Environment Variables** ใน Render ให้ครบตามตารางนี้:

| Variable | ตัวอย่างค่า / คำอธิบาย | จำเป็น |
| :--- | :--- | :---: |
| `APP_ENV` | `production` | บังคับ |
| `TZ` | `Asia/Bangkok` | บังคับ |
| `DEBUG_EXPOSE_OTP` | `false` *(ห้ามเป็น `true` ใน Production — แอปจะ fail-fast ทันที)* | บังคับ |
| `DATABASE_URL` | `postgresql://...?sslmode=require` (จาก Neon) | บังคับ |
| `JWT_SECRET` | สตริงสุ่มอย่างน้อย 32 ตัวอักษร | บังคับ |
| `INTERNAL_CRON_SECRET` *(หรือ `CRON_SECRET`)* | สตริงสุ่มสำหรับ GitHub Actions PDPA Purge — Backend อ่าน `CRON_SECRET` ก่อน แล้วจึง fallback เป็น `INTERNAL_CRON_SECRET` (ตั้งชื่อใดชื่อหนึ่งก็ได้ ค่าต้องตรงกับ GitHub Secret `CRON_SECRET`) และตรวจด้วย `hmac.compare_digest` | บังคับ |
| `CORS_ORIGINS` *(หรือ `FRONTEND_ORIGIN`)* | `https://your-app.vercel.app` — คั่นหลายโดเมนด้วย `,` *(ห้ามใส่ `*` แอปจะ fail-fast; ต้องเป็นโดเมน Vercel จริง ไม่มี `/` ท้าย)* | บังคับ |
| `STORAGE_PROVIDER` | `supabase` หรือ `r2` | บังคับ |
| `SIGNED_URL_TTL_SECONDS` | `600` (10 นาที) | บังคับ |
| `SUPABASE_URL` | `https://<ref>.supabase.co` *(เมื่อใช้ supabase)* | ตาม Provider |
| `SUPABASE_SERVICE_ROLE_KEY` | Service role key *(เมื่อใช้ supabase)* | ตาม Provider |
| `SUPABASE_STORAGE_BUCKET` | `lease-private` *(เมื่อใช้ supabase)* | ตาม Provider |
| `R2_ENDPOINT_URL` | `https://<account_id>.r2.cloudflarestorage.com` *(เมื่อใช้ r2)* | ตาม Provider |
| `R2_ACCESS_KEY_ID` | R2 Access Key *(เมื่อใช้ r2)* | ตาม Provider |
| `R2_SECRET_ACCESS_KEY` | R2 Secret Key *(เมื่อใช้ r2)* | ตาม Provider |
| `R2_BUCKET` | `lease-private` *(เมื่อใช้ r2)* | ตาม Provider |
| `RESEND_API_KEY` | `re_xxxxxxxxx` | บังคับ |
| `EMAIL_FROM` | `สัญญาเช่าดิจิทัล <noreply@yourdomain.com>` | บังคับ |
| `PDF_FONT_DIR` | `/usr/share/fonts/truetype/sarabun` (ต้องมี `Sarabun-Regular.ttf` + `Sarabun-Bold.ttf` สำหรับ PDF ไทย/อังกฤษ `TH_EN`) | บังคับ |
| `MAX_PDF_MB` | `18` (เพดานขนาด PDF — บีบอัดซ้ำอัตโนมัติหากเกิน) | ไม่บังคับ |
| `MAX_UPLOAD_MB` / `MAX_PHOTOS_PER_CONTRACT` | `2` / `50` | ไม่บังคับ |
| `OTP_TTL_SECONDS` / `OTP_MAX_ATTEMPTS` | `300` / `5` (ผิดเกิน 5 ครั้ง → `429 OTP_LOCKED`) | ไม่บังคับ |

5. หลัง Deploy เสร็จ ทดสอบเปิด `https://<your-render-service>.onrender.com/health` ต้องได้:
   ```json
   {"status":"ok","database":"connected","storage_provider":"supabase"}
   ```

---

## ขั้นตอนที่ 5: Deploy Frontend Next.js PWA บน Vercel (Free Tier)

1. เข้า [https://vercel.com](https://vercel.com) → **Add New → Project** → เลือก GitHub Repository ของคุณ
2. ตั้งค่าโปรเจกต์:
   - **Framework Preset:** `Next.js`
   - **Root Directory:** คลิก Edit แล้วเลือก **`web`** *(สำคัญมาก!)*
3. ตั้งค่า **Environment Variables** ใน Vercel:

| Variable | ค่าที่ต้องตั้ง |
| :--- | :--- |
| `NEXT_PUBLIC_API_BASE_URL` | `https://<your-render-service>.onrender.com` *(ไม่ต้องมี `/` ต่อท้าย)* |

4. กด **Deploy** แล้วคัดลอก URL จริงของ Vercel (เช่น `https://lease-contract-platform.vercel.app`)
5. **กลับไปที่ Render Dashboard** → อัปเดตตัวแปร `CORS_ORIGINS` ให้ตรงกับ URL ของ Vercel แบบเป๊ะๆ (ไม่มี `/` ต่อท้าย) แล้วกด Save / Redeploy
6. **ทดสอบติดตั้ง PWA ลงหน้าจอมือถือ (ไม่ต้องลง App Store):**
   - **iOS (Safari):** เปิด URL เว็บ → แตะปุ่ม **Share (แชร์)** → เลือก **เพิ่มไปยังหน้าจอโฮม (Add to Home Screen)**
   - **Android (Chrome):** เปิด URL เว็บ → แตะเมนู `⋮` → เลือก **ติดตั้งแอป (Install app)** หรือ **เพิ่มลงหน้าจอหลัก**

### เส้นทางหน้าจอ (S1–S6) ที่ Deploy บน Vercel

| หน้าจอ | Route | ใช้กับ |
| :--- | :--- | :--- |
| S1 Dashboard | `/` (แท็บ ใบจอง / สัญญาเช่า + การ์ด "รอฉันเซ็น / รอตรวจสลิป") | ทั้งหมด |
| S2 ฟอร์ม | `/contracts/new`, `/contracts/[id]/edit` (BOOKING/LEASE × TH/EN/TH_EN) | ทั้งหมด |
| S3 เงินจอง | `/contracts/[id]/payment` (alias `/payments`) — PromptPay QR ล็อกยอด, สลิป, VERIFIED/REJECT | BOOKING |
| S3 ภาคผนวก | `/contracts/[id]/attachments` — โควตา 50 รูป, PDPA Consent, Batch Signed URL | LEASE |
| S4 ตรวจสอบ | `/contracts/[id]/review` | ทั้งหมด |
| S5 ลงนาม | `/contracts/[id]/sign` — OTP 6 หลัก + Signature Pad | ทั้งหมด |
| S6 PDF | `/contracts/[id]/pdf` — Poll สถานะ, Preview, SHA-256, Audit Logs, Convert to Lease | ทั้งหมด |

> **ความปลอดภัยฝั่ง Frontend:** Signed URL (รูปแนบ/สลิป/PDF) เก็บใน Memory เท่านั้น (ไม่ใช้ `localStorage`/`sessionStorage`) และ Refresh เงียบอัตโนมัติเมื่อหมดอายุ; รูปจากมือถือถูกย่อเหลือ ≤ 1,600 px และ ≤ 2 MB ก่อนอัปโหลดเพื่อถนอม RAM 512 MB ของ Render Free

---

## ขั้นตอนที่ 6: ตั้งค่า GitHub Actions Secrets (PDPA Purge & Neon Backup อัตโนมัติ)

ไปที่ GitHub Repository → **Settings → Secrets and variables → Actions → New repository secret** แล้วเพิ่มครบทั้ง **4 Secrets**:

| Secret Name | ค่าที่ต้องกรอก | ใช้โดย Workflow |
| :--- | :--- | :--- |
| `API_BASE_URL` | `https://<your-render-service>.onrender.com` | `.github/workflows/pdpa-purge.yml` (02:00 น. ไทย) |
| `CRON_SECRET` | ค่าเดียวกับ `INTERNAL_CRON_SECRET` บน Render | `.github/workflows/pdpa-purge.yml` |
| `NEON_DATABASE_URL` | `postgresql://...?sslmode=require` (Connection String ของ Neon) | `.github/workflows/neon-backup.yml` (03:00 น. ไทย) |
| `BACKUP_ENCRYPTION_KEY` | รหัสผ่านยาวสุ่มสำหรับเข้ารหัสไฟล์สำรอง AES-256-CBC *(จดเก็บไว้แยกต่างหากเพื่อใช้ถอดรหัสตอนกู้คืน!)* | `.github/workflows/neon-backup.yml` |

> **ทดสอบรันด้วยตนเอง:** ไปที่แท็บ **Actions** → เลือก **PDPA Identity Purge** → กด **Run workflow** (เลือก `dry_run: true` ในครั้งแรก) และลองรัน **Neon PostgreSQL Encrypted Backup** เพื่อตรวจว่าสร้าง Artifact `.dump.enc` สำเร็จ

---

## ขั้นตอนที่ 7: ตั้งค่า UptimeRobot ฟรี ปิง `/health` ทุก 14 นาที (ลด Cold Start)

Render Free จะพัก Container (Spin Down) หากไม่มีทราฟฟิกครบ 15 นาที ทำให้ผู้ใช้คนถัดไปต้องรอ Cold Start ~30–45 วินาที (ซึ่งหน้าเว็บมีแบนเนอร์แจ้งอย่างสุภาพรองรับไว้แล้ว) สามารถลด Cold Start ได้ฟรีด้วย **UptimeRobot**:

1. สมัครบัญชีฟรีที่ [https://uptimerobot.com](https://uptimerobot.com)
2. กด **+ Add New Monitor**:
   - **Monitor Type:** `HTTP(s)`
   - **Friendly Name:** `Lease Contract API Health`
   - **URL (or IP):** `https://<your-render-service>.onrender.com/health`
   - **Monitoring Interval:** ตั้งเป็น **14 minutes** *(หรือ 5 minutes ในแผนฟรี — เพื่อไม่ให้เกินกรอบ idle 15 นาทีของ Render Free)*
   - **Keyword Monitoring (แนะนำ):** เปิดตรวจคำว่า `"status":"ok"` เพื่อแจ้งเตือนทันทีหาก DB หลุด
3. กด **Create Monitor**

> **หมายเหตุเรื่องโควตาชั่วโมงฟรีของ Render:** Render Free ให้โควตา **750 Instance Hours/เดือน** ต่อ Workspace ซึ่งเพียงพอสำหรับการรัน 1 Web Service ตลอด 24 ชั่วโมงทั้งเดือน (31 วัน × 24 ชม. = 744 ชม.) อย่างไรก็ตาม หากคุณมีหลาย Web Service บน Render Free แนะนำให้ตั้ง Maintenance Window ช่วงดึก หรือปล่อยให้เว็บใช้ Cold Start Banner ตามธรรมชาติเพื่อประหยัดโควตาชั่วโมงฟรี

---

## Checklist ตรวจความพร้อมก่อนเปิดใช้งานจริง

- [ ] `GET /health` บน Render คืน HTTP `200` พร้อม `"database": "connected"`
- [ ] `APP_ENV=production` และ `DEBUG_EXPOSE_OTP=false` บน Render
- [ ] `CORS_ORIGINS` บน Render ระบุโดเมน Vercel แบบเจาะจง (ไม่มี `*`)
- [ ] Storage Bucket (`lease-private`) ปิด Public Access 100%
- [ ] Vercel ตั้ง Root Directory เป็น `web` และตั้ง `NEXT_PUBLIC_API_BASE_URL` ถูกต้อง
- [ ] ทดสอบ GitHub Actions `pdpa-purge.yml` (`dry_run=true`) และ `neon-backup.yml` ผ่านสีเขียว
- [ ] ตั้ง UptimeRobot ปิง `/health` เรียบร้อยแล้ว
- [ ] ทดสอบ Flow ใบจอง: สร้าง BOOKING → PromptPay QR → แนบสลิป → เจ้าของ VERIFIED → เซ็นครบ → PDF `COMPLETED` → Convert to Lease
- [ ] ทดสอบจองซ้อนห้องเดิมต้องได้ข้อความ "ห้องนี้มีใบจองอยู่แล้ว" (`409 PROPERTY_ALREADY_BOOKED`)
