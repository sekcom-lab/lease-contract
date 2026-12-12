-- =============================================================================
-- lease-contract-platform — Neon PostgreSQL 16+ Core Schema (8 Tables)
-- Target: Neon PostgreSQL 16+ (database: lease_db, psycopg v3, sslmode=require)
-- Architecture: Lightweight Zero-Cost Free Tier (No OTP / No signing_otps,
--               No Resend/SMTP, No Redis/Celery, No MinIO, No GitHub Actions)
-- Scope: 10 ENUM Types, 8 Tables, OCPB & Booking Constraints, Partial Indexes
-- Idempotent: Safe to re-run without dropping existing objects or data
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. ENUM Types (10 ENUMs)
-- -----------------------------------------------------------------------------
DO $$
BEGIN
    CREATE TYPE property_type_enum AS ENUM ('CONDO', 'HOUSE', 'TOWNHOME');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE document_type_enum AS ENUM ('BOOKING', 'LEASE');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE language_mode_enum AS ENUM ('TH', 'EN', 'TH_EN');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE contract_status_enum AS ENUM (
        'DRAFT',
        'PENDING_REVIEW',
        'PENDING_SIGNATURE',
        'ACTIVE',
        'ENDED',
        'VOID',
        'EXPIRED',
        'FORFEITED'
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

-- Ensure newer booking lifecycle statuses exist when upgrading an older enum
ALTER TYPE contract_status_enum ADD VALUE IF NOT EXISTS 'EXPIRED';
ALTER TYPE contract_status_enum ADD VALUE IF NOT EXISTS 'FORFEITED';

DO $$
BEGIN
    CREATE TYPE party_role_enum AS ENUM ('LANDLORD', 'TENANT', 'WITNESS', 'AGENT');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE sign_status_enum AS ENUM ('PENDING', 'VIEWED', 'SIGNED', 'REJECTED');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE attachment_category_enum AS ENUM (
        'IDENTITY_OWNERSHIP',
        'CHECKIN_CONDITION',
        'INVENTORY'
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE pdf_status_enum AS ENUM ('NONE', 'GENERATING', 'COMPLETED', 'FAILED');
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE payment_purpose_enum AS ENUM (
        'BOOKING_FEE',
        'SECURITY_DEPOSIT',
        'ADVANCE_RENT'
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

DO $$
BEGIN
    CREATE TYPE payment_status_enum AS ENUM (
        'PENDING',
        'SLIP_UPLOADED',
        'VERIFIED',
        'REJECTED'
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

-- -----------------------------------------------------------------------------
-- 2. Tables (8 Tables — Scoped Signing Links replace OTP / signing_otps)
-- -----------------------------------------------------------------------------

-- 2.1 users
CREATE TABLE IF NOT EXISTS users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           VARCHAR(255) NOT NULL UNIQUE,
    password_hash   TEXT,
    phone           VARCHAR(30),
    full_name       VARCHAR(200) NOT NULL,
    full_name_en    VARCHAR(200),
    id_card_last4   CHAR(4),
    id_card_hash    VARCHAR(64),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_users_id_card_last4
        CHECK (id_card_last4 IS NULL OR id_card_last4 ~ '^[0-9]{4}$'),
    CONSTRAINT chk_users_id_card_hash_len
        CHECK (id_card_hash IS NULL OR length(id_card_hash) = 64)
);

-- 2.2 properties
-- property_specs JSONB stores property-type fields AND bilingual names/addresses:
--   CONDO:    {"building": "A", "floor": 12, "unit_number": "1205", "area_sqm": 35.5,
--              "parking_slot": "B2-14", "project_name_en": "...", "address_en": "..."}
--   HOUSE:    {"house_number": "88/12", "title_deed_no": "12345", "area_sqw": 62.0,
--              "project_name_en": "...", "address_en": "..."}
--   TOWNHOME: {"house_number": "99/5", "title_deed_no": "67890", "area_sqw": 24.5,
--              "project_name_en": "...", "address_en": "..."}
CREATE TABLE IF NOT EXISTS properties (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id        UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    property_type   property_type_enum NOT NULL,
    project_name    VARCHAR(255),
    address_line    TEXT NOT NULL,
    subdistrict     VARCHAR(120),
    district        VARCHAR(120),
    province        VARCHAR(120),
    postal_code     VARCHAR(10),
    property_specs  JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_properties_specs_object
        CHECK (jsonb_typeof(property_specs) = 'object')
);

-- 2.3 contracts
-- Supports both BOOKING (BK-YYYY-XXXXXX) and LEASE (RC-YYYY-XXXXXX),
-- bilingual rendering (TH / EN / TH_EN), Addendum (parent_contract_id),
-- Booking-to-Lease conversion (source_booking_id), and OCPB compliance.
CREATE TABLE IF NOT EXISTS contracts (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_code           VARCHAR(50) UNIQUE,
    property_id             UUID NOT NULL REFERENCES properties(id) ON DELETE RESTRICT,
    document_type           document_type_enum NOT NULL DEFAULT 'LEASE',
    language_mode           language_mode_enum NOT NULL DEFAULT 'TH',
    parent_contract_id      UUID REFERENCES contracts(id) ON DELETE SET NULL,
    source_booking_id       UUID REFERENCES contracts(id) ON DELETE SET NULL,
    status                  contract_status_enum NOT NULL DEFAULT 'DRAFT',
    is_business_operator    BOOLEAN NOT NULL DEFAULT FALSE,

    -- Dates & financials (start_date / end_date nullable only for BOOKING)
    start_date              DATE,
    end_date                DATE,
    monthly_rent            NUMERIC(12, 2) NOT NULL,
    security_deposit        NUMERIC(12, 2) NOT NULL DEFAULT 0,
    advance_rent            NUMERIC(12, 2) NOT NULL DEFAULT 0,
    payment_due_day         SMALLINT NOT NULL DEFAULT 5,

    -- Booking-specific fields
    booking_amount          NUMERIC(12, 2),
    booking_expires_at      TIMESTAMPTZ,
    booking_terms           JSONB NOT NULL DEFAULT '{}'::jsonb,

    -- Utility rates, frozen terms snapshot, lock & write-once PDF artifacts
    utility_rates           JSONB NOT NULL DEFAULT '{}'::jsonb,
    terms_snapshot          JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_locked               BOOLEAN NOT NULL DEFAULT FALSE,
    locked_at               TIMESTAMPTZ,
    pdf_status              pdf_status_enum NOT NULL DEFAULT 'NONE',
    pdf_error_message       TEXT,
    final_pdf_storage_key   TEXT,
    final_pdf_sha256        VARCHAR(64),
    total_pdf_pages         INTEGER,
    identity_purge_after    TIMESTAMPTZ,
    created_by              UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_valid_lease_dates
        CHECK (
            (document_type = 'BOOKING' AND (start_date IS NULL OR end_date IS NULL OR end_date > start_date))
            OR (document_type = 'LEASE' AND start_date IS NOT NULL AND end_date IS NOT NULL AND end_date > start_date)
        ),
    CONSTRAINT chk_booking_requires_amount
        CHECK (document_type = 'LEASE' OR (booking_amount IS NOT NULL AND booking_amount > 0)),
    CONSTRAINT chk_ocpb_deposit_limit
        CHECK (
            document_type = 'BOOKING'
            OR NOT is_business_operator
            OR (security_deposit + advance_rent) <= (monthly_rent * 3)
        ),
    CONSTRAINT chk_contracts_positive_rent
        CHECK (monthly_rent > 0),
    CONSTRAINT chk_contracts_non_negative_deposits
        CHECK (security_deposit >= 0 AND advance_rent >= 0),
    CONSTRAINT chk_contracts_booking_amount_positive
        CHECK (booking_amount IS NULL OR booking_amount > 0),
    CONSTRAINT chk_contracts_payment_due_day
        CHECK (payment_due_day BETWEEN 1 AND 31),
    CONSTRAINT chk_contracts_no_self_parent
        CHECK (parent_contract_id IS NULL OR parent_contract_id <> id),
    CONSTRAINT chk_contracts_no_self_source_booking
        CHECK (source_booking_id IS NULL OR source_booking_id <> id),
    CONSTRAINT chk_contracts_source_booking_only_for_lease
        CHECK (source_booking_id IS NULL OR document_type = 'LEASE'),
    CONSTRAINT chk_contracts_booking_terms_object
        CHECK (jsonb_typeof(booking_terms) = 'object'),
    CONSTRAINT chk_contracts_utility_rates_object
        CHECK (jsonb_typeof(utility_rates) = 'object'),
    CONSTRAINT chk_contracts_terms_snapshot_object
        CHECK (jsonb_typeof(terms_snapshot) = 'object'),
    CONSTRAINT chk_contracts_pdf_sha256_len
        CHECK (final_pdf_sha256 IS NULL OR length(final_pdf_sha256) = 64),
    CONSTRAINT chk_contracts_total_pdf_pages_positive
        CHECK (total_pdf_pages IS NULL OR total_pdf_pages > 0)
);

-- 2.4 contract_parties
CREATE TABLE IF NOT EXISTS contract_parties (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_id             UUID NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    user_id                 UUID REFERENCES users(id) ON DELETE SET NULL,
    role                    party_role_enum NOT NULL,
    signing_order           SMALLINT NOT NULL DEFAULT 1,
    signer_name             VARCHAR(200) NOT NULL,
    signer_name_en          VARCHAR(200),
    signer_email            VARCHAR(255) NOT NULL,
    signer_phone            VARCHAR(30),
    sign_status             sign_status_enum NOT NULL DEFAULT 'PENDING',
    signature_storage_key   TEXT,
    signed_at               TIMESTAMPTZ,
    signed_ip               INET,
    signed_user_agent       TEXT,
    verification_method     VARCHAR(50),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_contract_parties_signing_order
        CHECK (signing_order >= 1),
    CONSTRAINT uq_contract_parties_email_role
        UNIQUE (contract_id, signer_email, role)
);

-- 2.5 contract_attachments
-- Max 10 MB (10,485,760 bytes) per file; max 50 files per contract enforced via trigger (P0002)
CREATE TABLE IF NOT EXISTS contract_attachments (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_id             UUID NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    uploaded_by             UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    category                attachment_category_enum NOT NULL,
    room_tag                VARCHAR(80),
    caption                 VARCHAR(100),
    sort_order              INTEGER NOT NULL DEFAULT 0,
    processed_storage_key   TEXT NOT NULL,
    mime_type               VARCHAR(100) NOT NULL,
    file_size_bytes         INTEGER NOT NULL,
    has_watermark           BOOLEAN NOT NULL DEFAULT FALSE,
    captured_at             TIMESTAMPTZ,
    is_purged               BOOLEAN NOT NULL DEFAULT FALSE,
    purged_at               TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_attachment_file_size_limit
        CHECK (file_size_bytes > 0 AND file_size_bytes <= 10485760),
    CONSTRAINT chk_attachment_sort_order
        CHECK (sort_order >= 0),
    CONSTRAINT chk_attachment_purge_consistency
        CHECK ((NOT is_purged AND purged_at IS NULL) OR (is_purged AND purged_at IS NOT NULL))
);

-- 2.6 contract_payments
-- PromptPay EMVCo QR payment records, private-storage transfer slips, and landlord verification
CREATE TABLE IF NOT EXISTS contract_payments (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_id         UUID NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    purpose             payment_purpose_enum NOT NULL DEFAULT 'BOOKING_FEE',
    amount              NUMERIC(12, 2) NOT NULL,
    promptpay_target    VARCHAR(32),
    bank_account_info   JSONB NOT NULL DEFAULT '{}'::jsonb,
    slip_storage_key    TEXT,
    slip_uploaded_at    TIMESTAMPTZ,
    transfer_ref_no     VARCHAR(100),
    payment_status      payment_status_enum NOT NULL DEFAULT 'PENDING',
    verified_by         UUID REFERENCES users(id) ON DELETE RESTRICT,
    verified_at         TIMESTAMPTZ,
    rejection_reason    TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_payments_amount_positive
        CHECK (amount > 0),
    CONSTRAINT chk_payments_bank_account_info_object
        CHECK (jsonb_typeof(bank_account_info) = 'object'),
    CONSTRAINT chk_payments_slip_consistency
        CHECK (
            (slip_storage_key IS NULL AND slip_uploaded_at IS NULL)
            OR (slip_storage_key IS NOT NULL AND slip_uploaded_at IS NOT NULL)
        ),
    CONSTRAINT chk_payments_slip_uploaded_requires_key
        CHECK (payment_status <> 'SLIP_UPLOADED' OR slip_storage_key IS NOT NULL),
    CONSTRAINT chk_payments_verified_consistency
        CHECK (payment_status <> 'VERIFIED' OR (verified_by IS NOT NULL AND verified_at IS NOT NULL)),
    CONSTRAINT chk_payments_rejected_reason
        CHECK (
            payment_status <> 'REJECTED'
            OR (rejection_reason IS NOT NULL AND length(btrim(rejection_reason)) > 0)
        )
);

-- 2.7 pdpa_consents
CREATE TABLE IF NOT EXISTS pdpa_consents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    contract_id     UUID REFERENCES contracts(id) ON DELETE CASCADE,
    purpose         VARCHAR(100) NOT NULL,
    consent_version VARCHAR(32) NOT NULL DEFAULT 'v1.0',
    consented       BOOLEAN NOT NULL DEFAULT TRUE,
    consented_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ip_address      INET,
    user_agent      TEXT,
    revoked_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2.8 contract_audit_logs
CREATE TABLE IF NOT EXISTS contract_audit_logs (
    id              BIGSERIAL PRIMARY KEY,
    contract_id     UUID REFERENCES contracts(id) ON DELETE SET NULL,
    actor_user_id   UUID REFERENCES users(id) ON DELETE SET NULL,
    actor_party_id  UUID REFERENCES contract_parties(id) ON DELETE SET NULL,
    event_type      VARCHAR(80) NOT NULL,
    ip_address      INET,
    user_agent      TEXT,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_audit_metadata_object
        CHECK (jsonb_typeof(metadata) = 'object')
);

-- -----------------------------------------------------------------------------
-- 3. Indexes
-- -----------------------------------------------------------------------------

-- users
CREATE INDEX IF NOT EXISTS idx_users_id_card_hash
    ON users (id_card_hash)
    WHERE id_card_hash IS NOT NULL;

-- properties
CREATE INDEX IF NOT EXISTS idx_properties_owner_id
    ON properties (owner_id);

CREATE INDEX IF NOT EXISTS idx_properties_type
    ON properties (property_type);

-- contracts
CREATE INDEX IF NOT EXISTS idx_contracts_property_id
    ON contracts (property_id);

CREATE INDEX IF NOT EXISTS idx_contracts_created_by
    ON contracts (created_by);

CREATE INDEX IF NOT EXISTS idx_contracts_parent_contract_id
    ON contracts (parent_contract_id)
    WHERE parent_contract_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_contracts_source_booking_id
    ON contracts (source_booking_id)
    WHERE source_booking_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_contracts_document_type_status
    ON contracts (document_type, status);

CREATE INDEX IF NOT EXISTS idx_contracts_status
    ON contracts (status);

CREATE INDEX IF NOT EXISTS idx_contracts_pdf_status
    ON contracts (pdf_status)
    WHERE pdf_status IN ('GENERATING', 'FAILED');

-- Partial Unique Index: prevent double booking per property
CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_active_booking_per_property
    ON contracts (property_id)
    WHERE document_type = 'BOOKING' AND status IN ('PENDING_SIGNATURE', 'ACTIVE');

-- Partial index for PDPA identity purge tracking
CREATE INDEX IF NOT EXISTS idx_contracts_purge_schedule
    ON contracts (identity_purge_after)
    WHERE identity_purge_after IS NOT NULL;

-- Partial index for booking expiration checks
CREATE INDEX IF NOT EXISTS idx_contracts_booking_expires_at
    ON contracts (booking_expires_at)
    WHERE document_type = 'BOOKING'
      AND booking_expires_at IS NOT NULL
      AND status IN ('DRAFT', 'PENDING_REVIEW', 'PENDING_SIGNATURE', 'ACTIVE');

-- contract_parties
CREATE INDEX IF NOT EXISTS idx_contract_parties_contract_order
    ON contract_parties (contract_id, signing_order);

CREATE INDEX IF NOT EXISTS idx_contract_parties_user_id
    ON contract_parties (user_id)
    WHERE user_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_contract_parties_signer_email_lower
    ON contract_parties (lower(signer_email));

-- contract_attachments
CREATE INDEX IF NOT EXISTS idx_contract_attachments_contract_cat_order
    ON contract_attachments (contract_id, category, sort_order, created_at);

CREATE INDEX IF NOT EXISTS idx_contract_attachments_unpurged_identity
    ON contract_attachments (contract_id)
    WHERE category = 'IDENTITY_OWNERSHIP' AND is_purged = FALSE;

-- contract_payments
CREATE INDEX IF NOT EXISTS idx_payments_contract_status
    ON contract_payments (contract_id, payment_status);

CREATE INDEX IF NOT EXISTS idx_payments_verified_by
    ON contract_payments (verified_by)
    WHERE verified_by IS NOT NULL;

-- pdpa_consents
CREATE INDEX IF NOT EXISTS idx_pdpa_consents_user_contract_purpose
    ON pdpa_consents (user_id, contract_id, purpose)
    WHERE consented = TRUE AND revoked_at IS NULL;

-- contract_audit_logs
CREATE INDEX IF NOT EXISTS idx_contract_audit_logs_contract_time
    ON contract_audit_logs (contract_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_contract_audit_logs_event_time
    ON contract_audit_logs (event_type, created_at DESC);
