-- =============================================================================
-- lease-contract-platform — Phase 1: Neon PostgreSQL 16+ Integrity Triggers
-- Target: Neon PostgreSQL 16+ (psycopg v3, sslmode=require)
-- Idempotent: Uses CREATE OR REPLACE FUNCTION and DROP TRIGGER IF EXISTS
-- Triggers (5):
--   1. trg_auto_lock_contract_on_sign
--   2. trg_guard_locked_contract
--   3. trg_guard_contract_attachments
--   4. trg_guard_locked_contract_parties
--   5. trg_guard_locked_contract_payments
-- Error Codes:
--   P0001 (HINT: CONTRACT_LOCKED)            — Mutation blocked after first signature
--   P0002 (HINT: ATTACHMENT_LIMIT_REACHED)   — Maximum 50 attachments per contract
--   P0004 (HINT: PAYMENT_VERIFIED_IMMUTABLE) — VERIFIED payment cannot be altered/deleted
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Auto-lock contract immediately when the first party signs
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_auto_lock_contract_on_sign()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.sign_status = 'SIGNED' THEN
        RETURN NEW;
    END IF;

    UPDATE contracts
    SET
        is_locked  = TRUE,
        locked_at  = COALESCE(locked_at, NOW()),
        updated_at = NOW()
    WHERE id = NEW.contract_id
      AND is_locked = FALSE;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_auto_lock_contract_on_sign ON contract_parties;
CREATE TRIGGER trg_auto_lock_contract_on_sign
    AFTER INSERT OR UPDATE OF sign_status ON contract_parties
    FOR EACH ROW
    WHEN (NEW.sign_status = 'SIGNED')
    EXECUTE FUNCTION fn_auto_lock_contract_on_sign();

-- -----------------------------------------------------------------------------
-- 2. Guard locked contracts against DELETE and unauthorized UPDATE
--    Allowed updates while is_locked = TRUE:
--      - status
--      - pdf_status
--      - pdf_error_message
--      - final_pdf_storage_key (Write-Once: NULL -> non-NULL only)
--      - final_pdf_sha256      (Write-Once: NULL -> non-NULL only)
--      - total_pdf_pages       (Write-Once: NULL -> non-NULL only)
--      - identity_purge_after
--      - updated_at
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_guard_locked_contract()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF NOT OLD.is_locked THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;

        IF NEW.is_locked AND NEW.locked_at IS NULL THEN
            NEW.locked_at := NOW();
        END IF;

        RETURN NEW;
    END IF;

    -- Contract is locked: DELETE is strictly prohibited
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Cannot delete locked contract %', OLD.id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    -- Contract is locked: core terms, pricing, language, booking terms, and lock state are immutable
    IF NEW.id                      IS DISTINCT FROM OLD.id
       OR NEW.contract_code        IS DISTINCT FROM OLD.contract_code
       OR NEW.property_id          IS DISTINCT FROM OLD.property_id
       OR NEW.document_type        IS DISTINCT FROM OLD.document_type
       OR NEW.language_mode        IS DISTINCT FROM OLD.language_mode
       OR NEW.parent_contract_id   IS DISTINCT FROM OLD.parent_contract_id
       OR NEW.source_booking_id    IS DISTINCT FROM OLD.source_booking_id
       OR NEW.is_business_operator IS DISTINCT FROM OLD.is_business_operator
       OR NEW.start_date           IS DISTINCT FROM OLD.start_date
       OR NEW.end_date             IS DISTINCT FROM OLD.end_date
       OR NEW.monthly_rent         IS DISTINCT FROM OLD.monthly_rent
       OR NEW.security_deposit     IS DISTINCT FROM OLD.security_deposit
       OR NEW.advance_rent         IS DISTINCT FROM OLD.advance_rent
       OR NEW.payment_due_day      IS DISTINCT FROM OLD.payment_due_day
       OR NEW.booking_amount       IS DISTINCT FROM OLD.booking_amount
       OR NEW.booking_expires_at   IS DISTINCT FROM OLD.booking_expires_at
       OR NEW.booking_terms        IS DISTINCT FROM OLD.booking_terms
       OR NEW.utility_rates        IS DISTINCT FROM OLD.utility_rates
       OR NEW.terms_snapshot       IS DISTINCT FROM OLD.terms_snapshot
       OR NEW.is_locked            IS DISTINCT FROM OLD.is_locked
       OR NEW.locked_at            IS DISTINCT FROM OLD.locked_at
       OR NEW.created_by           IS DISTINCT FROM OLD.created_by
       OR NEW.created_at           IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'Contract % is locked and its terms cannot be modified', OLD.id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    -- Write-Once enforcement for finalized PDF artifacts (NULL -> non-NULL only)
    IF (OLD.final_pdf_storage_key IS NOT NULL
            AND NEW.final_pdf_storage_key IS DISTINCT FROM OLD.final_pdf_storage_key)
       OR (OLD.final_pdf_sha256 IS NOT NULL
            AND NEW.final_pdf_sha256 IS DISTINCT FROM OLD.final_pdf_sha256)
       OR (OLD.total_pdf_pages IS NOT NULL
            AND NEW.total_pdf_pages IS DISTINCT FROM OLD.total_pdf_pages)
    THEN
        RAISE EXCEPTION 'Final PDF metadata for contract % is write-once and cannot be overwritten', OLD.id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_locked_contract ON contracts;
CREATE TRIGGER trg_guard_locked_contract
    BEFORE UPDATE OR DELETE ON contracts
    FOR EACH ROW
    EXECUTE FUNCTION fn_guard_locked_contract();

-- -----------------------------------------------------------------------------
-- 3. Guard contract_attachments:
--    - Serialize access with SELECT ... FOR UPDATE on parent contract row
--    - Block INSERT / UPDATE / DELETE when is_locked = TRUE (P0001 / CONTRACT_LOCKED)
--      EXCEPT PDPA purge updates (is_purged = TRUE + purged_at) on IDENTITY_OWNERSHIP
--    - Enforce max 50 attachments per contract (P0002 / ATTACHMENT_LIMIT_REACHED)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_guard_contract_attachments()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_contract_id       UUID;
    v_is_locked         BOOLEAN;
    v_old_is_locked     BOOLEAN;
    v_attachment_count  INTEGER;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.contract_id IS DISTINCT FROM OLD.contract_id THEN
        -- Lock both parent contracts in deterministic order to prevent deadlocks
        PERFORM id
        FROM contracts
        WHERE id IN (OLD.contract_id, NEW.contract_id)
        ORDER BY id
        FOR UPDATE;

        SELECT is_locked INTO v_old_is_locked FROM contracts WHERE id = OLD.contract_id;
        SELECT is_locked INTO v_is_locked FROM contracts WHERE id = NEW.contract_id;

        IF COALESCE(v_old_is_locked, FALSE) OR COALESCE(v_is_locked, FALSE) THEN
            RAISE EXCEPTION 'Cannot move attachment across locked contract %', OLD.contract_id
                USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
        END IF;

        IF v_is_locked IS NOT NULL THEN
            SELECT COUNT(*)
            INTO v_attachment_count
            FROM contract_attachments
            WHERE contract_id = NEW.contract_id;

            IF v_attachment_count >= 50 THEN
                RAISE EXCEPTION 'Contract % has reached the maximum limit of 50 attachments', NEW.contract_id
                    USING ERRCODE = 'P0002', HINT = 'ATTACHMENT_LIMIT_REACHED';
            END IF;
        END IF;

        RETURN NEW;
    END IF;

    v_contract_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.contract_id ELSE NEW.contract_id END;

    SELECT is_locked
    INTO v_is_locked
    FROM contracts
    WHERE id = v_contract_id
    FOR UPDATE;

    -- Parent contract not found (e.g., ON DELETE CASCADE of an unlocked draft, or invalid FK)
    IF NOT FOUND THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF v_is_locked THEN
        -- Exception: allow PDPA purge of IDENTITY_OWNERSHIP records (is_purged = TRUE + purged_at)
        IF TG_OP = 'UPDATE'
           AND OLD.category = 'IDENTITY_OWNERSHIP'
           AND NEW.is_purged = TRUE
           AND NEW.purged_at IS NOT NULL
           AND (OLD.is_purged = FALSE OR NEW.purged_at IS NOT DISTINCT FROM OLD.purged_at)
           AND NEW.id                    IS NOT DISTINCT FROM OLD.id
           AND NEW.contract_id           IS NOT DISTINCT FROM OLD.contract_id
           AND NEW.uploaded_by           IS NOT DISTINCT FROM OLD.uploaded_by
           AND NEW.category              IS NOT DISTINCT FROM OLD.category
           AND NEW.room_tag              IS NOT DISTINCT FROM OLD.room_tag
           AND NEW.caption               IS NOT DISTINCT FROM OLD.caption
           AND NEW.sort_order            IS NOT DISTINCT FROM OLD.sort_order
           AND NEW.processed_storage_key IS NOT DISTINCT FROM OLD.processed_storage_key
           AND NEW.mime_type             IS NOT DISTINCT FROM OLD.mime_type
           AND NEW.file_size_bytes       IS NOT DISTINCT FROM OLD.file_size_bytes
           AND NEW.has_watermark         IS NOT DISTINCT FROM OLD.has_watermark
           AND NEW.captured_at           IS NOT DISTINCT FROM OLD.captured_at
           AND NEW.created_at            IS NOT DISTINCT FROM OLD.created_at
        THEN
            RETURN NEW;
        END IF;

        RAISE EXCEPTION 'Cannot modify attachments of locked contract %', v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    IF TG_OP = 'INSERT' THEN
        SELECT COUNT(*)
        INTO v_attachment_count
        FROM contract_attachments
        WHERE contract_id = NEW.contract_id;

        IF v_attachment_count >= 50 THEN
            RAISE EXCEPTION 'Contract % has reached the maximum limit of 50 attachments', NEW.contract_id
                USING ERRCODE = 'P0002', HINT = 'ATTACHMENT_LIMIT_REACHED';
        END IF;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_contract_attachments ON contract_attachments;
CREATE TRIGGER trg_guard_contract_attachments
    BEFORE INSERT OR UPDATE OR DELETE ON contract_attachments
    FOR EACH ROW
    EXECUTE FUNCTION fn_guard_contract_attachments();

-- -----------------------------------------------------------------------------
-- 4. Guard contract_parties when contract is locked:
--    - Block INSERT / DELETE / editing party roster details after locking (P0001)
--    - Allow parties who have NOT yet signed (OLD.sign_status <> 'SIGNED')
--      to update their signing status and signature metadata
--    - Block altering signing records of parties who have already signed
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_guard_locked_contract_parties()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_contract_id   UUID;
    v_is_locked     BOOLEAN;
    v_old_is_locked BOOLEAN;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.contract_id IS DISTINCT FROM OLD.contract_id THEN
        PERFORM id
        FROM contracts
        WHERE id IN (OLD.contract_id, NEW.contract_id)
        ORDER BY id
        FOR UPDATE;

        SELECT is_locked INTO v_old_is_locked FROM contracts WHERE id = OLD.contract_id;
        SELECT is_locked INTO v_is_locked FROM contracts WHERE id = NEW.contract_id;

        IF COALESCE(v_old_is_locked, FALSE) OR COALESCE(v_is_locked, FALSE) THEN
            RAISE EXCEPTION 'Cannot move party across locked contract %', OLD.contract_id
                USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
        END IF;

        RETURN NEW;
    END IF;

    v_contract_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.contract_id ELSE NEW.contract_id END;

    SELECT is_locked
    INTO v_is_locked
    FROM contracts
    WHERE id = v_contract_id
    FOR UPDATE;

    -- Parent contract not found (e.g., ON DELETE CASCADE of an unlocked draft, or invalid FK)
    IF NOT FOUND THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF NOT v_is_locked THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    -- Contract is locked: adding or removing parties is prohibited
    IF TG_OP IN ('INSERT', 'DELETE') THEN
        RAISE EXCEPTION 'Cannot add or remove parties on locked contract %', v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    -- Contract is locked: party roster / identity fields cannot be modified
    IF NEW.id                IS DISTINCT FROM OLD.id
       OR NEW.contract_id    IS DISTINCT FROM OLD.contract_id
       OR NEW.user_id        IS DISTINCT FROM OLD.user_id
       OR NEW.role           IS DISTINCT FROM OLD.role
       OR NEW.signing_order  IS DISTINCT FROM OLD.signing_order
       OR NEW.signer_name    IS DISTINCT FROM OLD.signer_name
       OR NEW.signer_name_en IS DISTINCT FROM OLD.signer_name_en
       OR NEW.signer_email   IS DISTINCT FROM OLD.signer_email
       OR NEW.signer_phone   IS DISTINCT FROM OLD.signer_phone
       OR NEW.created_at     IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'Cannot modify party details on locked contract %', v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    -- Already-signed party cannot have signing proof altered or reverted
    IF OLD.sign_status = 'SIGNED'
       AND (
           NEW.sign_status              IS DISTINCT FROM OLD.sign_status
           OR NEW.signature_storage_key IS DISTINCT FROM OLD.signature_storage_key
           OR NEW.signed_at             IS DISTINCT FROM OLD.signed_at
           OR NEW.signed_ip             IS DISTINCT FROM OLD.signed_ip
           OR NEW.signed_user_agent     IS DISTINCT FROM OLD.signed_user_agent
           OR NEW.verification_method   IS DISTINCT FROM OLD.verification_method
       )
    THEN
        RAISE EXCEPTION 'Signed party % on locked contract % cannot be modified', OLD.id, v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_locked_contract_parties ON contract_parties;
CREATE TRIGGER trg_guard_locked_contract_parties
    BEFORE INSERT OR UPDATE OR DELETE ON contract_parties
    FOR EACH ROW
    EXECUTE FUNCTION fn_guard_locked_contract_parties();

-- -----------------------------------------------------------------------------
-- 5. Guard contract_payments when contract is locked or payment is verified:
--    - VERIFIED payment records are strictly immutable (P0004 / PAYMENT_VERIFIED_IMMUTABLE)
--    - Block INSERT on terminated contracts (VOID, ENDED, EXPIRED, FORFEITED) (P0001)
--    - When parent contracts.is_locked = TRUE:
--        * Block DELETE of any payment record (P0001 / CONTRACT_LOCKED)
--        * Block moving contract_id across contracts (P0001 / CONTRACT_LOCKED)
--        * Block modifying payment terms (amount, purpose, promptpay_target,
--          bank_account_info) (P0001 / CONTRACT_LOCKED)
--        * ALLOW landlord to update slip verification fields (payment_status,
--          verified_by, verified_at, rejection_reason)
--        * ALLOW tenant to upload / re-upload transfer slip (slip_storage_key,
--          slip_uploaded_at, transfer_ref_no, payment_status, rejection_reason)
--          including after REJECTED, so booking sign-then-verify flows work
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_guard_locked_contract_payments()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_contract_id   UUID;
    v_is_locked     BOOLEAN;
    v_status        contract_status_enum;
    v_old_is_locked BOOLEAN;
BEGIN
    -- Verified financial records are strictly immutable (including via CASCADE delete)
    IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.payment_status = 'VERIFIED' THEN
        RAISE EXCEPTION 'Verified payment % cannot be modified or deleted', OLD.id
            USING ERRCODE = 'P0004', HINT = 'PAYMENT_VERIFIED_IMMUTABLE';
    END IF;

    IF TG_OP = 'UPDATE' AND NEW.contract_id IS DISTINCT FROM OLD.contract_id THEN
        -- Lock both parent contracts in deterministic order to prevent deadlocks
        PERFORM id
        FROM contracts
        WHERE id IN (OLD.contract_id, NEW.contract_id)
        ORDER BY id
        FOR UPDATE;

        SELECT is_locked INTO v_old_is_locked FROM contracts WHERE id = OLD.contract_id;
        SELECT is_locked, status INTO v_is_locked, v_status FROM contracts WHERE id = NEW.contract_id;

        IF COALESCE(v_old_is_locked, FALSE) OR COALESCE(v_is_locked, FALSE) THEN
            RAISE EXCEPTION 'Cannot move payment across locked contract %', OLD.contract_id
                USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
        END IF;

        IF v_status IN ('VOID', 'ENDED', 'EXPIRED', 'FORFEITED') THEN
            RAISE EXCEPTION 'Cannot attach payment to % contract %', v_status, NEW.contract_id
                USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
        END IF;

        RETURN NEW;
    END IF;

    v_contract_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.contract_id ELSE NEW.contract_id END;

    SELECT is_locked, status
    INTO v_is_locked, v_status
    FROM contracts
    WHERE id = v_contract_id
    FOR UPDATE;

    -- Parent contract not found (e.g., ON DELETE CASCADE of an unlocked draft, or invalid FK)
    IF NOT FOUND THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'INSERT' AND v_status IN ('VOID', 'ENDED', 'EXPIRED', 'FORFEITED') THEN
        RAISE EXCEPTION 'Cannot create payment on % contract %', v_status, v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    IF NOT v_is_locked THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    -- Contract is locked: deleting payment records is strictly prohibited
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Cannot delete payment on locked contract %', v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    -- Contract is locked: payment terms are immutable; slip upload/re-upload & verification allowed
    IF TG_OP = 'UPDATE' AND (
           NEW.id                IS DISTINCT FROM OLD.id
        OR NEW.contract_id       IS DISTINCT FROM OLD.contract_id
        OR NEW.purpose           IS DISTINCT FROM OLD.purpose
        OR NEW.amount            IS DISTINCT FROM OLD.amount
        OR NEW.promptpay_target  IS DISTINCT FROM OLD.promptpay_target
        OR NEW.bank_account_info IS DISTINCT FROM OLD.bank_account_info
        OR NEW.created_at        IS DISTINCT FROM OLD.created_at
    ) THEN
        RAISE EXCEPTION 'Cannot modify payment terms on locked contract %', v_contract_id
            USING ERRCODE = 'P0001', HINT = 'CONTRACT_LOCKED';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_contract_payments ON contract_payments;
DROP TRIGGER IF EXISTS trg_guard_locked_contract_payments ON contract_payments;
CREATE TRIGGER trg_guard_locked_contract_payments
    BEFORE INSERT OR UPDATE OR DELETE ON contract_payments
    FOR EACH ROW
    EXECUTE FUNCTION fn_guard_locked_contract_payments();
