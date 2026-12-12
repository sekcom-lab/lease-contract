#!/usr/bin/env python3
"""Apply PostgreSQL schema (8 tables) and integrity triggers (5 triggers)
to Neon PostgreSQL (`lease_db`) using psycopg v3 (enforcing sslmode=require).

Usage:
    python scripts/apply_sql.py
    python scripts/apply_sql.py --dry-run
    python scripts/apply_sql.py --verify-only
    python scripts/apply_sql.py sql/01_schema.sql sql/02_triggers.sql
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SQL_FILES = (
    PROJECT_ROOT / "sql" / "01_schema.sql",
    PROJECT_ROOT / "sql" / "02_triggers.sql",
)
ALLOWED_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})

EXPECTED_ENUMS = (
    "property_type_enum",
    "document_type_enum",
    "language_mode_enum",
    "contract_status_enum",
    "party_role_enum",
    "sign_status_enum",
    "attachment_category_enum",
    "pdf_status_enum",
    "payment_purpose_enum",
    "payment_status_enum",
)

EXPECTED_TABLES = (
    "users",
    "properties",
    "contracts",
    "contract_parties",
    "contract_attachments",
    "contract_payments",
    "pdpa_consents",
    "contract_audit_logs",
)

EXPECTED_TRIGGERS = (
    "trg_auto_lock_contract_on_sign",
    "trg_guard_locked_contract",
    "trg_guard_contract_attachments",
    "trg_guard_locked_contract_parties",
    "trg_guard_locked_contract_payments",
)


def load_dotenv_file(env_path: Path) -> None:
    """Minimal stdlib .env loader (only sets keys not already in os.environ)."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def sanitize_database_url(raw: str | None) -> str:
    """Strip accidental whitespace, newlines, quotes, or 'psql ' prefix from DATABASE_URL."""
    cleaned = (raw or "").strip()
    if cleaned.lower().startswith("psql "):
        cleaned = cleaned[5:].strip()
    prev = None
    while cleaned != prev:
        prev = cleaned
        cleaned = cleaned.strip().strip("\"'`").strip()
    cleaned = "".join(part.strip() for part in cleaned.splitlines())
    return cleaned


def resolve_database_url(cli_url: str | None) -> tuple[str, dict[str, str]]:
    """Return validated DATABASE_URL and extra psycopg connect kwargs enforcing SSL."""
    load_dotenv_file(PROJECT_ROOT / ".env")
    dsn = sanitize_database_url(cli_url or os.environ.get("DATABASE_URL", ""))
    if not dsn:
        raise ValueError(
            "DATABASE_URL is not set. Export DATABASE_URL or define it in .env "
            "(e.g. postgresql://USER:PASS@HOST/lease_db?sslmode=require)."
        )

    parsed = urlparse(dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError(
            f"Unsupported DATABASE_URL scheme '{parsed.scheme}'. "
            "Expected 'postgresql://' or 'postgres://'."
        )

    query_params = parse_qs(parsed.query)
    ssl_modes = query_params.get("sslmode")
    connect_kwargs: dict[str, str] = {}

    if ssl_modes:
        sslmode = ssl_modes[-1].strip().lower()
        if sslmode not in ALLOWED_SSL_MODES:
            raise ValueError(
                f"Insecure sslmode='{sslmode}' is forbidden. "
                "Neon PostgreSQL requires sslmode=require (or verify-ca/verify-full)."
            )
    else:
        connect_kwargs["sslmode"] = "require"

    return dsn, connect_kwargs


def verify_schema_objects(conn: Any) -> tuple[list[str], list[str], list[str]]:
    """Check that all 10 ENUMs, 8 tables, and 5 triggers exist in the public schema."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.typname
            FROM pg_type t
            JOIN pg_namespace n ON n.oid = t.typnamespace
            WHERE n.nspname = 'public' AND t.typtype = 'e'
            """
        )
        present_enums = {row[0] for row in cur.fetchall()}

        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            """
        )
        present_tables = {row[0] for row in cur.fetchall()}

        cur.execute(
            """
            SELECT tg.tgname
            FROM pg_trigger tg
            JOIN pg_class c ON c.oid = tg.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND NOT tg.tgisinternal
            """
        )
        present_triggers = {row[0] for row in cur.fetchall()}

    missing_enums = [e for e in EXPECTED_ENUMS if e not in present_enums]
    missing_tables = [t for t in EXPECTED_TABLES if t not in present_tables]
    missing_triggers = [g for g in EXPECTED_TRIGGERS if g not in present_triggers]
    return missing_enums, missing_tables, missing_triggers


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply Phase 1 SQL schema and triggers to Neon PostgreSQL via psycopg v3."
    )
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "Optional SQL files to run in order "
            "(defaults to sql/01_schema.sql and sql/02_triggers.sql)."
        ),
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL from environment / .env.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate SQL files and DATABASE_URL SSL policy without connecting to the database.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify that all 10 ENUMs, 8 tables, and 5 triggers exist without applying SQL.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip post-apply verification query against pg_catalog / information_schema.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    sql_files = (
        tuple(Path(p).resolve() for p in args.files)
        if args.files
        else DEFAULT_SQL_FILES
    )

    if not args.verify_only:
        for sql_file in sql_files:
            if not sql_file.is_file():
                print(f"[ERROR] SQL file not found: {sql_file}", file=sys.stderr)
                return 1

    try:
        dsn, connect_kwargs = resolve_database_url(args.database_url)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print("[DRY-RUN] DATABASE_URL passed SSL validation (sslmode=require enforced).")
        for sql_file in sql_files:
            size = sql_file.stat().st_size
            print(f"[DRY-RUN] Ready to apply: {sql_file} ({size} bytes)")
        return 0

    try:
        import psycopg
    except ImportError:
        print(
            "[ERROR] 'psycopg' is not installed. Run: pip install 'psycopg[binary]>=3.2.0'",
            file=sys.stderr,
        )
        return 1

    try:
        with psycopg.connect(dsn, **connect_kwargs) as conn:
            if not args.verify_only:
                for sql_file in sql_files:
                    sql_text = sql_file.read_text(encoding="utf-8")
                    display_path = (
                        sql_file.relative_to(PROJECT_ROOT)
                        if sql_file.is_relative_to(PROJECT_ROOT)
                        else sql_file
                    )
                    print(f"[APPLY] {display_path} ...")
                    with conn.transaction():
                        conn.execute(sql_text)
                    print(f"[OK]    {display_path}")

            if not args.no_verify:
                missing_enums, missing_tables, missing_triggers = verify_schema_objects(conn)
                if missing_enums or missing_tables or missing_triggers:
                    if missing_enums:
                        print(f"[ERROR] Missing ENUMs: {', '.join(missing_enums)}", file=sys.stderr)
                    if missing_tables:
                        print(f"[ERROR] Missing tables: {', '.join(missing_tables)}", file=sys.stderr)
                    if missing_triggers:
                        print(f"[ERROR] Missing triggers: {', '.join(missing_triggers)}", file=sys.stderr)
                    return 1
                print(
                    f"[VERIFY] OK — {len(EXPECTED_ENUMS)} ENUMs, "
                    f"{len(EXPECTED_TABLES)} tables, "
                    f"{len(EXPECTED_TRIGGERS)} triggers verified."
                )
    except psycopg.Error as exc:
        print(f"[ERROR] PostgreSQL execution failed: {exc}", file=sys.stderr)
        return 1

    print("[DONE] All SQL scripts applied successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
