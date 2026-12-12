"""Static & optional live-DB verification tests for Migration 03 (Booking, Bilingual & Payments)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import apply_sql

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQL_01 = PROJECT_ROOT / "sql" / "01_schema.sql"
SQL_02 = PROJECT_ROOT / "sql" / "02_triggers.sql"
SQL_03 = PROJECT_ROOT / "sql" / "03_booking_bilingual_payments.sql"


def _strip_sql_comments(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _extract_table_columns(sql_text: str, table_name: str) -> set[str]:
    cleaned = _strip_sql_comments(sql_text)
    m = re.search(
        rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{table_name}\s*\((.*?)\n\);",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert m is not None, f"Table {table_name} not found"
    cols: set[str] = set()
    for raw_line in m.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.upper().startswith(("CONSTRAINT", "CHECK", "PRIMARY", "UNIQUE", "FOREIGN", "(", ")", "OR ", "AND ", "payment_status")):
            continue
        first_token = line.split()[0].strip(",")
        if re.fullmatch(r"[a-z_][a-z0-9_]*", first_token):
            cols.add(first_token)
    return cols


def _extract_added_columns(sql_text: str, table_name: str) -> set[str]:
    cleaned = _strip_sql_comments(sql_text)
    cols: set[str] = set()
    for block in re.finditer(
        rf"ALTER\s+TABLE\s+{table_name}\b(.*?);",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        for m in re.finditer(
            r"ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+([a-z_][a-z0-9_]*)",
            block.group(1),
            flags=re.IGNORECASE,
        ):
            cols.add(m.group(1))
    return cols


def _extract_function_body(sql_text: str, fn_name: str) -> str:
    m = re.search(
        rf"CREATE\s+OR\s+REPLACE\s+FUNCTION\s+{fn_name}\s*\(\).*?\$\$(.*?)\$\$;",
        sql_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert m is not None, f"Function {fn_name} not found"
    return _strip_sql_comments(m.group(1))


def test_sql_03_delimiters_and_idempotency() -> None:
    text = SQL_03.read_text(encoding="utf-8")
    cleaned = _strip_sql_comments(text)

    # Balanced $$ blocks and parentheses
    assert cleaned.count("$$") % 2 == 0, "Unbalanced $$ dollar-quoting in 03_booking_bilingual_payments.sql"
    assert cleaned.count("(") == cleaned.count(")"), "Unbalanced parentheses in 03_booking_bilingual_payments.sql"

    # All 4 required ENUMs created idempotently
    for enum_name in (
        "document_type_enum",
        "language_mode_enum",
        "payment_purpose_enum",
        "payment_status_enum",
    ):
        assert re.search(
            rf"DO\s*\$\$.*?CREATE\s+TYPE\s+{enum_name}\s+AS\s+ENUM.*?WHEN\s+duplicate_object\s+THEN\s+NULL;.*?\$\$;",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        ), f"ENUM {enum_name} is not wrapped in an idempotent DO block"

    # No bare CREATE TABLE / CREATE INDEX / ADD COLUMN without IF NOT EXISTS
    for m in re.finditer(r"CREATE\s+TABLE\b(?!\s+IF\s+NOT\s+EXISTS)", cleaned, flags=re.IGNORECASE):
        pytest.fail(f"Non-idempotent CREATE TABLE found at offset {m.start()}")
    for m in re.finditer(r"CREATE\s+(?:UNIQUE\s+)?INDEX\b(?!\s+IF\s+NOT\s+EXISTS)", cleaned, flags=re.IGNORECASE):
        pytest.fail(f"Non-idempotent CREATE INDEX found at offset {m.start()}")
    for m in re.finditer(r"ADD\s+COLUMN\b(?!\s+IF\s+NOT\s+EXISTS)", cleaned, flags=re.IGNORECASE):
        pytest.fail(f"Non-idempotent ADD COLUMN found at offset {m.start()}")

    # Every ALTER TABLE ... ADD CONSTRAINT has a preceding DROP CONSTRAINT IF EXISTS
    for m in re.finditer(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+CONSTRAINT\s+(\w+)", cleaned, flags=re.IGNORECASE):
        tbl, cname = m.group(1), m.group(2)
        assert re.search(
            rf"ALTER\s+TABLE\s+{tbl}\s+DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+{cname}\s*;",
            cleaned[: m.start()],
            flags=re.IGNORECASE,
        ), f"Missing DROP CONSTRAINT IF EXISTS before ADD CONSTRAINT {cname}"

    # Every CREATE TRIGGER has a preceding DROP TRIGGER IF EXISTS
    for m in re.finditer(r"CREATE\s+TRIGGER\s+(\w+)\b", cleaned, flags=re.IGNORECASE):
        trg = m.group(1)
        assert re.search(
            rf"DROP\s+TRIGGER\s+IF\s+EXISTS\s+{trg}\s+ON\s+\w+\s*;",
            cleaned[: m.start()],
            flags=re.IGNORECASE,
        ), f"Missing DROP TRIGGER IF EXISTS before CREATE TRIGGER {trg}"


def test_sql_03_nullable_dates_constraints_and_indexes() -> None:
    cleaned = _strip_sql_comments(SQL_03.read_text(encoding="utf-8"))

    # Booking requires nullable start_date and end_date
    assert re.search(r"ALTER\s+COLUMN\s+start_date\s+DROP\s+NOT\s+NULL", cleaned, flags=re.IGNORECASE)
    assert re.search(r"ALTER\s+COLUMN\s+end_date\s+DROP\s+NOT\s+NULL", cleaned, flags=re.IGNORECASE)

    # Required constraints and unique double-booking index
    for expected in (
        "chk_valid_lease_dates",
        "chk_contracts_booking_amount_positive",
        "chk_contracts_no_self_source_booking",
        "chk_contracts_source_booking_only_for_lease",
        "chk_contracts_booking_terms_object",
        "idx_unique_active_booking_per_property",
        "idx_payments_contract_status",
        "chk_payments_amount_positive",
        "chk_payments_bank_account_info_object",
        "chk_payments_slip_consistency",
        "chk_payments_slip_uploaded_requires_key",
        "chk_payments_verified_consistency",
        "chk_payments_rejected_reason",
    ):
        assert expected in cleaned, f"Expected schema object '{expected}' missing in 03_booking_bilingual_payments.sql"


def test_sql_03_trigger_column_cross_references() -> None:
    sql01 = SQL_01.read_text(encoding="utf-8")
    sql03 = SQL_03.read_text(encoding="utf-8")

    contracts_cols = _extract_table_columns(sql01, "contracts") | _extract_added_columns(sql03, "contracts")
    payments_cols = _extract_table_columns(sql03, "contract_payments")

    # Verify new booking/bilingual columns exist on contracts
    expected_new_contract_cols = {
        "document_type",
        "language_mode",
        "source_booking_id",
        "booking_amount",
        "booking_expires_at",
        "booking_terms",
    }
    assert expected_new_contract_cols.issubset(contracts_cols)

    # fn_guard_locked_contract must reference only valid contracts columns AND protect all 6 new columns
    locked_body = _extract_function_body(sql03, "fn_guard_locked_contract")
    locked_refs = set(re.findall(r"\b(?:NEW|OLD)\.([a-z_][a-z0-9_]*)\b", locked_body))
    assert locked_refs.issubset(contracts_cols), f"Invalid contracts columns in fn_guard_locked_contract: {locked_refs - contracts_cols}"
    assert expected_new_contract_cols.issubset(locked_refs), (
        f"fn_guard_locked_contract missing immutable guard for: {expected_new_contract_cols - locked_refs}"
    )

    # fn_validate_source_booking must reference only valid contracts columns
    src_body = _extract_function_body(sql03, "fn_validate_source_booking")
    src_refs = set(re.findall(r"\b(?:NEW|OLD)\.([a-z_][a-z0-9_]*)\b", src_body))
    assert src_refs.issubset(contracts_cols), f"Invalid contracts columns in fn_validate_source_booking: {src_refs - contracts_cols}"

    # fn_guard_contract_payments must reference only valid contract_payments columns
    pay_body = _extract_function_body(sql03, "fn_guard_contract_payments")
    pay_refs = set(re.findall(r"\b(?:NEW|OLD)\.([a-z_][a-z0-9_]*)\b", pay_body))
    assert pay_refs.issubset(payments_cols), f"Invalid contract_payments columns in fn_guard_contract_payments: {pay_refs - payments_cols}"
    assert "P0004" in pay_body and "PAYMENT_VERIFIED_IMMUTABLE" in pay_body


def test_apply_sql_default_order_and_dry_run() -> None:
    names = [p.name for p in apply_sql.DEFAULT_SQL_FILES]
    assert names == [
        "01_schema.sql",
        "02_triggers.sql",
        "03_booking_bilingual_payments.sql",
    ]

    ok = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "apply_sql.py"),
            "--dry-run",
            "--database-url",
            "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=require",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert "03_booking_bilingual_payments.sql" in ok.stdout

    bad = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "apply_sql.py"),
            "--dry-run",
            "--database-url",
            "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=disable",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "sslmode" in bad.stderr.lower()
