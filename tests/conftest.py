"""Shared pytest configuration, DB Safety Guard, and Storage Fixtures for integration tests.

Safety Guard:
- Before executing `TRUNCATE ... RESTART IDENTITY CASCADE` against a real PostgreSQL
  database, `assert_safe_test_database_url` strictly requires:
    1. `ALLOW_TEST_DB_TRUNCATE=true`
    2. `DATABASE_URL` contains `test` (in host, database name, or query) OR
       `NEON_TEST_BRANCH` is explicitly set for a Neon Test Branch.
- Uses `FakeInMemoryStorageAdapter` by default for fast, clutter-free CI runs,
  with opt-in real storage via `--use-real-storage` or `USE_REAL_STORAGE=true`.
"""

from __future__ import annotations

import copy
import io
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import PROJECT_ROOT, get_settings
from app.db import get_db_conn, open_db_connection, resolve_neon_dsn
from app.errors import StorageError
from app.main import create_app
from app.storage import (
    PrivateStorageAdapter,
    build_storage_adapter,
    get_storage_adapter,
    normalize_object_key,
    validate_signed_url_ttl,
)

TRUNCATE_SQL = (
    "TRUNCATE TABLE "
    "contract_audit_logs, "
    "contract_payments, "
    "pdpa_consents, "
    "signing_otps, "
    "contract_attachments, "
    "contract_parties, "
    "contracts, "
    "properties, "
    "users "
    "RESTART IDENTITY CASCADE"
)

TEST_CRON_SECRET = "phase4-test-cron-secret-32bytes-minimum!"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--use-real-storage",
        action="store_true",
        default=False,
        help="Run integration tests against real configured private storage instead of in-memory fake.",
    )


# ---------------------------------------------------------------------------
# Safety Guard for Test Database Truncation
# ---------------------------------------------------------------------------


def assert_safe_test_database_url(
    database_url: str,
    *,
    allow_truncate_env: str | None = None,
    neon_test_branch_env: str | None = None,
) -> None:
    """Refuse to run destructive TRUNCATE unless targeting an explicitly approved test DB."""
    allow_raw = (
        allow_truncate_env
        if allow_truncate_env is not None
        else os.environ.get("ALLOW_TEST_DB_TRUNCATE", "")
    )
    if str(allow_raw).strip().lower() != "true":
        raise RuntimeError(
            "SAFETY GUARD BLOCKED TRUNCATE: Set ALLOW_TEST_DB_TRUNCATE=true to confirm "
            "destructive truncation on a test database."
        )

    cleaned_url = (database_url or "").strip()
    if not cleaned_url:
        raise RuntimeError("SAFETY GUARD BLOCKED TRUNCATE: DATABASE_URL is empty.")

    # Enforce SSL invariant for Neon/Postgres connections
    resolve_neon_dsn(cleaned_url)

    parsed = urlparse(cleaned_url)
    host = (parsed.hostname or "").lower()
    db_name = parsed.path.lstrip("/").lower()
    query = (parsed.query or "").lower()
    combined = f"{host}/{db_name}?{query}"

    branch_marker = (
        neon_test_branch_env
        if neon_test_branch_env is not None
        else os.environ.get("NEON_TEST_BRANCH", "")
    ).strip()

    has_test_keyword = "test" in combined
    is_neon_test_branch = bool(branch_marker) and ("neon.tech" in host or "neon" in host)

    if not has_test_keyword and not is_neon_test_branch:
        raise RuntimeError(
            "SAFETY GUARD BLOCKED TRUNCATE: DATABASE_URL must contain 'test' "
            "(or be a Neon Test Branch confirmed with NEON_TEST_BRANCH + ALLOW_TEST_DB_TRUNCATE=true)."
        )

    if ("prod" in db_name or "production" in db_name) and "test" not in db_name:
        raise RuntimeError(
            f"SAFETY GUARD BLOCKED TRUNCATE: Refusing to truncate production-like database '{db_name}'."
        )


def truncate_all_tables(
    conn: Any,
    *,
    database_url: str,
    allow_truncate_env: str | None = None,
    neon_test_branch_env: str | None = None,
) -> None:
    """Validate Safety Guard and execute TRUNCATE ... RESTART IDENTITY CASCADE."""
    assert_safe_test_database_url(
        database_url,
        allow_truncate_env=allow_truncate_env,
        neon_test_branch_env=neon_test_branch_env,
    )
    conn.execute(TRUNCATE_SQL)
    conn.commit()


# ---------------------------------------------------------------------------
# Image Helpers
# ---------------------------------------------------------------------------


def make_png_bytes(
    size: tuple[int, int] = (320, 120),
    color: tuple[int, int, int, int] = (15, 45, 130, 255),
) -> bytes:
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    try:
        for x in range(12, size[0] - 12):
            img.putpixel((x, size[1] // 2), color)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()


def make_jpeg_bytes(
    size: tuple[int, int] = (640, 480),
    color: tuple[int, int, int] = (230, 235, 240),
) -> bytes:
    img = Image.new("RGB", size, color)
    try:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()
    finally:
        img.close()


# ---------------------------------------------------------------------------
# Fake / In-Memory Private Storage Adapter (CI default)
# ---------------------------------------------------------------------------


class FakeInMemoryStorageAdapter(PrivateStorageAdapter):
    """Fast in-memory private storage adapter for CI & integration tests."""

    provider_name = "supabase"
    bucket = "lease-private-test"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted_keys: list[str] = []
        self.simulate_not_found_keys: set[str] = set()
        self.fail_delete_keys: dict[str, Exception] = {}

    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        upsert: bool = False,
    ) -> str:
        key = normalize_object_key(object_key)
        if not upsert and key in self.objects:
            raise StorageError(f"Object already exists (write-once): {key}", status_code=409)
        self.objects[key] = data
        return key

    def download_bytes(self, object_key: str) -> bytes:
        key = normalize_object_key(object_key)
        if key not in self.objects:
            raise StorageError(
                f"Object not found in private storage: {key}",
                error_code="STORAGE_OBJECT_NOT_FOUND",
                status_code=404,
            )
        return self.objects[key]

    def delete_object(self, object_key: str) -> None:
        key = normalize_object_key(object_key)
        self.deleted_keys.append(key)
        if key in self.fail_delete_keys:
            raise self.fail_delete_keys[key]
        if key in self.simulate_not_found_keys:
            self.objects.pop(key, None)
            raise StorageError(
                f"NoSuchKey: object '{key}' not found (404)",
                error_code="STORAGE_OBJECT_NOT_FOUND",
                status_code=404,
            )
        self.objects.pop(key, None)

    def create_signed_url(self, object_key: str, *, expires_in: int = 600) -> str:
        ttl = validate_signed_url_ttl(expires_in)
        key = normalize_object_key(object_key)
        return f"https://test.supabase.co/storage/v1/object/sign/{self.bucket}/{key}?token=test&exp={ttl}"


# ---------------------------------------------------------------------------
# Full-Fidelity In-Memory PostgreSQL Test Double (fallback when DATABASE_URL unset)
# Mirrors sql/01_schema.sql constraints & sql/02_triggers.sql triggers (P0001, P0002)
# ---------------------------------------------------------------------------


class _FakeDiag:
    def __init__(
        self,
        *,
        constraint_name: str | None = None,
        message_hint: str | None = None,
    ) -> None:
        self.constraint_name = constraint_name
        self.message_hint = message_hint


class _FakeCheckViolation(psycopg.errors.CheckViolation):
    def __init__(self, msg: str, *, constraint_name: str) -> None:
        super().__init__(msg)
        self._fake_diag = _FakeDiag(constraint_name=constraint_name)

    @property
    def diag(self):  # type: ignore[override]
        return self._fake_diag


class _FakeUniqueViolation(psycopg.errors.UniqueViolation):
    def __init__(self, msg: str, *, constraint_name: str) -> None:
        super().__init__(msg)
        self._fake_diag = _FakeDiag(constraint_name=constraint_name)

    @property
    def diag(self):  # type: ignore[override]
        return self._fake_diag


class _FakeRaiseException(psycopg.errors.RaiseException):
    def __init__(self, msg: str, *, sqlstate: str, hint: str) -> None:
        super().__init__(msg)
        self.sqlstate = sqlstate
        self._fake_diag = _FakeDiag(message_hint=hint)

    @property
    def diag(self):  # type: ignore[override]
        return self._fake_diag


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class InMemoryPostgresDB:
    """In-memory PostgreSQL double enforcing sql/01_schema.sql & sql/02_triggers.sql rules."""

    def __init__(self) -> None:
        self.users: dict[UUID, dict[str, Any]] = {}
        self.properties: dict[UUID, dict[str, Any]] = {}
        self.contracts: dict[UUID, dict[str, Any]] = {}
        self.parties: dict[UUID, dict[str, Any]] = {}
        self.attachments: dict[UUID, dict[str, Any]] = {}
        self.payments: dict[UUID, dict[str, Any]] = {}
        self.signing_otps: dict[tuple[UUID, UUID], dict[str, Any]] = {}
        self.consents: list[dict[str, Any]] = []
        self.audit_logs: list[dict[str, Any]] = []
        self.advisory_locks: set[str] = set()
        self._audit_seq = 0
        self.closed = False
        self._snapshot = self._take_snapshot()

    def _take_snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(
            {
                "users": self.users,
                "properties": self.properties,
                "contracts": self.contracts,
                "parties": self.parties,
                "attachments": self.attachments,
                "payments": self.payments,
                "signing_otps": self.signing_otps,
                "consents": self.consents,
                "audit_logs": self.audit_logs,
                "audit_seq": self._audit_seq,
            }
        )

    def commit(self) -> None:
        self._snapshot = self._take_snapshot()

    def rollback(self) -> None:
        snap = copy.deepcopy(self._snapshot)
        self.users = snap["users"]
        self.properties = snap["properties"]
        self.contracts = snap["contracts"]
        self.parties = snap["parties"]
        self.attachments = snap["attachments"]
        self.payments = snap["payments"]
        self.signing_otps = snap["signing_otps"]
        self.consents = snap["consents"]
        self.audit_logs = snap["audit_logs"]
        self._audit_seq = snap["audit_seq"]

    def close(self) -> None:
        # Keep in-memory state inspectable across requests in TestClient
        pass

    def __enter__(self) -> InMemoryPostgresDB:
        return self

    def __exit__(self, exc_type, _exc, _tb) -> None:
        if exc_type is not None:
            self.rollback()

    @staticmethod
    def _unwrap(val: Any) -> Any:
        return val.obj if hasattr(val, "obj") else val

    @staticmethod
    def _check_contract_constraints(row: dict[str, Any]) -> None:
        doc_type = row.get("document_type", "LEASE")
        start_d = row.get("start_date")
        end_d = row.get("end_date")
        if doc_type == "BOOKING":
            if start_d is not None and end_d is not None and end_d <= start_d:
                raise _FakeCheckViolation(
                    'new row for relation "contracts" violates check constraint "chk_valid_lease_dates"',
                    constraint_name="chk_valid_lease_dates",
                )
        else:
            if start_d is None or end_d is None or end_d <= start_d:
                raise _FakeCheckViolation(
                    'new row for relation "contracts" violates check constraint "chk_valid_lease_dates"',
                    constraint_name="chk_valid_lease_dates",
                )
        rent = Decimal(str(row["monthly_rent"]))
        deposit = Decimal(str(row["security_deposit"]))
        advance = Decimal(str(row["advance_rent"]))
        if row["is_business_operator"] and (deposit + advance) > (rent * Decimal("3")):
            raise _FakeCheckViolation(
                'new row for relation "contracts" violates check constraint "chk_ocpb_deposit_limit"',
                constraint_name="chk_ocpb_deposit_limit",
            )

    @staticmethod
    def _guard_locked_contract_update(old: dict[str, Any], new: dict[str, Any]) -> None:
        if not old["is_locked"]:
            return
        immutable_cols = (
            "id",
            "contract_code",
            "contract_no",
            "property_id",
            "created_by",
            "parent_contract_id",
            "document_type",
            "language_mode",
            "source_booking_id",
            "booking_amount",
            "booking_expires_at",
            "booking_terms",
            "is_business_operator",
            "start_date",
            "end_date",
            "monthly_rent",
            "security_deposit",
            "advance_rent",
            "payment_due_day",
            "utility_rates",
            "terms_snapshot",
            "is_locked",
            "locked_at",
            "created_at",
        )
        for col in immutable_cols:
            if new.get(col) != old.get(col):
                raise _FakeRaiseException(
                    f"Contract {old['id']} is locked and its terms cannot be modified",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
        for wo_col in ("final_pdf_storage_key", "final_pdf_sha256", "total_pdf_pages"):
            if old.get(wo_col) is not None and new.get(wo_col) != old.get(wo_col):
                raise _FakeRaiseException(
                    f"Final PDF metadata for contract {old['id']} is write-once",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )

    def _check_unique_active_booking(self, row: dict[str, Any]) -> None:
        if row.get("document_type") == "BOOKING" and row.get("status") in {"PENDING_SIGNATURE", "ACTIVE"}:
            for other in self.contracts.values():
                if (
                    other["id"] != row["id"]
                    and other["property_id"] == row["property_id"]
                    and other.get("document_type") == "BOOKING"
                    and other.get("status") in {"PENDING_SIGNATURE", "ACTIVE"}
                ):
                    raise _FakeUniqueViolation(
                        'duplicate key value violates unique constraint "idx_unique_active_booking_per_property"',
                        constraint_name="idx_unique_active_booking_per_property",
                    )

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
        norm = " ".join(sql.split())
        now = datetime.now(timezone.utc)

        if norm.startswith("TRUNCATE TABLE"):
            self.users.clear()
            self.properties.clear()
            self.contracts.clear()
            self.parties.clear()
            self.attachments.clear()
            self.payments.clear()
            self.signing_otps.clear()
            self.consents.clear()
            self.audit_logs.clear()
            self.advisory_locks.clear()
            self._audit_seq = 0
            return _FakeCursor([])

        if norm.startswith("SELECT 1"):
            return _FakeCursor([{"ok": 1}])

        # Advisory locks (literal or parameterized)
        m_try_lit = re.search(r"pg_try_advisory_lock\(hashtext\('([^']+)'\)\)", norm)
        if m_try_lit:
            key = m_try_lit.group(1)
            if key in self.advisory_locks:
                return _FakeCursor([{"locked": False}])
            self.advisory_locks.add(key)
            return _FakeCursor([{"locked": True}])

        if "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked" in norm:
            key = str(params[0])
            if key in self.advisory_locks:
                return _FakeCursor([{"locked": False}])
            self.advisory_locks.add(key)
            return _FakeCursor([{"locked": True}])

        m_unl_lit = re.search(r"pg_advisory_unlock\(hashtext\('([^']+)'\)\)", norm)
        if m_unl_lit:
            self.advisory_locks.discard(m_unl_lit.group(1))
            return _FakeCursor([{"pg_advisory_unlock": True}])

        if "SELECT pg_advisory_unlock(hashtext(%s))" in norm:
            self.advisory_locks.discard(str(params[0]))
            return _FakeCursor([{"pg_advisory_unlock": True}])

        # users
        if norm.startswith("INSERT INTO users"):
            uid = uuid4()
            if "password_hash" in norm:
                row = {
                    "id": uid,
                    "email": params[0],
                    "password_hash": params[1],
                    "phone": params[2],
                    "full_name": params[3],
                    "full_name_en": params[4],
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                }
            else:
                row = {
                    "id": uid,
                    "email": params[0],
                    "password_hash": None,
                    "phone": None,
                    "full_name": params[1],
                    "full_name_en": None,
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                }
            self.users[uid] = row
            return _FakeCursor([row])

        if "FROM users WHERE id = %s" in norm:
            u = self.users.get(params[0])
            return _FakeCursor([u] if u else [])

        if "FROM users WHERE lower(email) = lower(%s)" in norm:
            target_email = str(params[0]).lower()
            matched = next(
                (u for u in self.users.values() if str(u.get("email", "")).lower() == target_email),
                None,
            )
            return _FakeCursor([matched] if matched else [])

        # properties
        if norm.startswith("INSERT INTO properties"):
            pid = uuid4()
            row = {
                "id": pid,
                "owner_id": params[0],
                "property_type": params[1],
                "project_name": params[2],
                "address_line": params[3],
                "subdistrict": params[4],
                "district": params[5],
                "province": params[6],
                "postal_code": params[7],
                "property_specs": self._unwrap(params[8]),
                "created_at": now,
                "updated_at": now,
            }
            self.properties[pid] = row
            return _FakeCursor([row])

        if "FROM properties WHERE owner_id = %s AND property_type = %s" in norm:
            return _FakeCursor(
                [p for p in self.properties.values() if p["owner_id"] == params[0] and p["property_type"] == params[1]]
            )

        if "FROM properties WHERE owner_id = %s" in norm:
            return _FakeCursor([p for p in self.properties.values() if p["owner_id"] == params[0]])

        if "FROM properties WHERE id = %s" in norm:
            p = self.properties.get(params[0])
            return _FakeCursor([p] if p else [])

        # contracts INSERT
        if norm.startswith("INSERT INTO contracts"):
            cid = uuid4()
            if "VALUES ( %s, %s, %s, NULL, 'LEASE'" in norm:
                # convert-to-lease INSERT
                row = {
                    "id": cid,
                    "contract_code": params[0],
                    "contract_no": params[0],
                    "property_id": params[1],
                    "created_by": params[2],
                    "parent_contract_id": None,
                    "document_type": "LEASE",
                    "language_mode": params[3],
                    "source_booking_id": params[4],
                    "booking_amount": None,
                    "booking_expires_at": None,
                    "booking_terms": self._unwrap(params[5]),
                    "status": "DRAFT",
                    "is_business_operator": bool(params[6]),
                    "start_date": params[7],
                    "end_date": params[8],
                    "monthly_rent": Decimal(str(params[9])),
                    "security_deposit": Decimal(str(params[10])),
                    "advance_rent": Decimal(str(params[11])),
                    "payment_due_day": int(params[12]),
                    "utility_rates": self._unwrap(params[13]),
                    "terms_snapshot": self._unwrap(params[14]),
                    "is_locked": False,
                    "locked_at": None,
                    "pdf_status": "NONE",
                    "pdf_error_message": None,
                    "final_pdf_storage_key": None,
                    "final_pdf_sha256": None,
                    "total_pdf_pages": None,
                    "identity_purge_after": None,
                    "created_at": now,
                    "updated_at": now,
                }
            elif "document_type" in norm:
                row = {
                    "id": cid,
                    "contract_code": params[0],
                    "contract_no": params[0],
                    "property_id": params[1],
                    "created_by": params[2],
                    "parent_contract_id": params[3],
                    "document_type": params[4],
                    "language_mode": params[5],
                    "source_booking_id": params[6],
                    "booking_amount": Decimal(str(params[7])) if params[7] is not None else None,
                    "booking_expires_at": params[8],
                    "booking_terms": self._unwrap(params[9]),
                    "status": "DRAFT",
                    "is_business_operator": bool(params[10]),
                    "start_date": params[11],
                    "end_date": params[12],
                    "monthly_rent": Decimal(str(params[13])),
                    "security_deposit": Decimal(str(params[14])),
                    "advance_rent": Decimal(str(params[15])),
                    "payment_due_day": int(params[16]),
                    "utility_rates": self._unwrap(params[17]),
                    "terms_snapshot": self._unwrap(params[18]),
                    "is_locked": False,
                    "locked_at": None,
                    "pdf_status": "NONE",
                    "pdf_error_message": None,
                    "final_pdf_storage_key": None,
                    "final_pdf_sha256": None,
                    "total_pdf_pages": None,
                    "identity_purge_after": None,
                    "created_at": now,
                    "updated_at": now,
                }
            else:
                row = {
                    "id": cid,
                    "contract_code": params[0],
                    "contract_no": params[0],
                    "property_id": params[1],
                    "created_by": params[2],
                    "parent_contract_id": params[3],
                    "document_type": "LEASE",
                    "language_mode": "TH",
                    "source_booking_id": None,
                    "booking_amount": None,
                    "booking_expires_at": None,
                    "booking_terms": {},
                    "status": "DRAFT",
                    "is_business_operator": bool(params[4]),
                    "start_date": params[5],
                    "end_date": params[6],
                    "monthly_rent": Decimal(str(params[7])),
                    "security_deposit": Decimal(str(params[8])),
                    "advance_rent": Decimal(str(params[9])),
                    "payment_due_day": int(params[10]),
                    "utility_rates": self._unwrap(params[11]),
                    "terms_snapshot": self._unwrap(params[12]),
                    "is_locked": False,
                    "locked_at": None,
                    "pdf_status": "NONE",
                    "pdf_error_message": None,
                    "final_pdf_storage_key": None,
                    "final_pdf_sha256": None,
                    "total_pdf_pages": None,
                    "identity_purge_after": None,
                    "created_at": now,
                    "updated_at": now,
                }
            self._check_contract_constraints(row)
            self._check_unique_active_booking(row)
            self.contracts[cid] = row
            return _FakeCursor([row])

        # Active booking duplicate check & existing converted lease check
        if "SELECT id FROM contracts WHERE property_id = %s AND document_type = 'BOOKING'" in norm:
            pid, exclude_id = params
            matches = [
                {"id": c["id"]}
                for c in self.contracts.values()
                if c["property_id"] == pid
                and c.get("document_type") == "BOOKING"
                and c["status"] in {"PENDING_SIGNATURE", "ACTIVE"}
                and c["id"] != exclude_id
            ]
            return _FakeCursor(matches[:1])

        if "SELECT id FROM contracts WHERE source_booking_id = %s" in norm:
            src_id = params[0]
            matches = [
                {"id": c["id"]}
                for c in self.contracts.values()
                if c.get("source_booking_id") == src_id and c["status"] != "VOID"
            ]
            return _FakeCursor(matches[:1])

        # PDPA Purge due contracts batch query
        if "SELECT c.id AS contract_id FROM contracts c WHERE c.identity_purge_after IS NOT NULL" in norm:
            has_cursor = "AND c.id > %s" in norm
            last_id = params[0] if has_cursor else None
            limit = int(params[1] if has_cursor else params[0])

            eligible: list[UUID] = []
            for c in self.contracts.values():
                purge_at = c.get("identity_purge_after")
                if purge_at is None or purge_at > now:
                    continue
                if last_id is not None and str(c["id"]) <= str(last_id):
                    continue
                has_unpurged_identity = any(
                    a["contract_id"] == c["id"]
                    and a["category"] == "IDENTITY_OWNERSHIP"
                    and not a["is_purged"]
                    for a in self.attachments.values()
                )
                if has_unpurged_identity:
                    eligible.append(c["id"])
            eligible.sort(key=lambda u: str(u))
            return _FakeCursor([{"contract_id": cid} for cid in eligible[:limit]])

        if "SELECT DISTINCT c.* FROM contracts c" in norm:
            uid = params[0]
            email = (params[2] or "").lower()
            idx = 4
            status_filter = None
            doc_type_filter = None
            if "AND c.status = %s" in norm:
                status_filter = params[idx]
                idx += 1
            if "AND c.document_type = %s" in norm:
                doc_type_filter = params[idx]
                idx += 1
            rows = []
            for c in self.contracts.values():
                has_party = any(
                    p["contract_id"] == c["id"]
                    and (p["user_id"] == uid or p["signer_email"].lower() == email)
                    for p in self.parties.values()
                )
                if c["created_by"] == uid or has_party:
                    if status_filter is not None and c["status"] != status_filter:
                        continue
                    if doc_type_filter is not None and c.get("document_type", "LEASE") != doc_type_filter:
                        continue
                    rows.append(c)
            return _FakeCursor(rows)

        if norm.startswith("SELECT * FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            if c and len(params) > 1 and c["status"] != params[1]:
                return _FakeCursor([])
            return _FakeCursor([c] if c else [])

        if norm.startswith("SELECT is_locked FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            return _FakeCursor([{"is_locked": c["is_locked"]}] if c else [])

        if norm.startswith("SELECT status, is_locked, pdf_status FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            return _FakeCursor(
                [{"status": c["status"], "is_locked": c["is_locked"], "pdf_status": c["pdf_status"]}]
                if c
                else []
            )

        if norm.startswith("DELETE FROM contracts WHERE id = %s"):
            c = self.contracts.get(params[0])
            if not c:
                return _FakeCursor([])
            if c["is_locked"]:
                raise _FakeRaiseException(
                    f"Cannot delete locked contract {c['id']}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            del self.contracts[params[0]]
            return _FakeCursor([c])

        # contracts UPDATE variants
        if norm.startswith("UPDATE contracts SET status = 'PENDING_SIGNATURE'"):
            c = self.contracts[params[0]]
            new_c = dict(c, status="PENDING_SIGNATURE", updated_at=now)
            self._guard_locked_contract_update(c, new_c)
            self._check_unique_active_booking(new_c)
            self.contracts[params[0]] = new_c
            return _FakeCursor([new_c])

        if norm.startswith("UPDATE contracts SET status = 'ENDED'"):
            c = self.contracts[params[0]]
            new_c = dict(c, status="ENDED", updated_at=now)
            self._guard_locked_contract_update(c, new_c)
            self.contracts[params[0]] = new_c
            return _FakeCursor([new_c])

        if norm.startswith("UPDATE contracts SET status = 'VOID'"):
            c = self.contracts[params[0]]
            new_c = dict(c, status="VOID", identity_purge_after=now + timedelta(days=7), updated_at=now)
            self._guard_locked_contract_update(c, new_c)
            self.contracts[params[0]] = new_c
            return _FakeCursor([new_c])

        if norm.startswith("UPDATE contracts SET status = %s, identity_purge_after = COALESCE"):
            target_status, cid = params
            c = self.contracts[cid]
            new_c = dict(
                c,
                status=target_status,
                identity_purge_after=c.get("identity_purge_after") or (now + timedelta(days=7)),
                updated_at=now,
            )
            self._guard_locked_contract_update(c, new_c)
            self.contracts[cid] = new_c
            return _FakeCursor([new_c])

        if norm.startswith("UPDATE contracts SET pdf_status = 'GENERATING'"):
            c = self.contracts[params[0]]
            new_c = dict(c, pdf_status="GENERATING", pdf_error_message=None, updated_at=now)
            self._guard_locked_contract_update(c, new_c)
            self.contracts[params[0]] = new_c
            return _FakeCursor([new_c])

        if norm.startswith("UPDATE contracts SET status = 'ACTIVE', pdf_status = 'COMPLETED'"):
            storage_key, sha256_val, total_pages, cid = params
            c = self.contracts[cid]
            if str(c.get("document_type") or "LEASE").upper() == "BOOKING":
                base_dt = c.get("booking_expires_at") or now
            elif c.get("end_date") is not None:
                base_dt = datetime.combine(c["end_date"], datetime.min.time(), tzinfo=timezone.utc)
            else:
                base_dt = now
            new_c = dict(
                c,
                status="ACTIVE",
                pdf_status="COMPLETED",
                pdf_error_message=None,
                final_pdf_storage_key=storage_key,
                final_pdf_sha256=sha256_val,
                total_pdf_pages=total_pages,
                identity_purge_after=base_dt + timedelta(days=90),
                updated_at=now,
            )
            self._guard_locked_contract_update(c, new_c)
            self._check_unique_active_booking(new_c)
            self.contracts[cid] = new_c
            return _FakeCursor([new_c])

        if norm.startswith("UPDATE contracts SET pdf_status = 'FAILED'"):
            err_msg, cid = params
            c = self.contracts[cid]
            if c["final_pdf_storage_key"] is None:
                new_c = dict(c, pdf_status="FAILED", pdf_error_message=err_msg, updated_at=now)
                self._guard_locked_contract_update(c, new_c)
                self.contracts[cid] = new_c
            return _FakeCursor([self.contracts[cid]])

        if norm.startswith("UPDATE contracts SET"):
            cid = params[-1]
            c = self.contracts[cid]
            new_c = dict(c)
            set_segment = norm.split("SET ", 1)[1].split(" WHERE ", 1)[0]
            parts = [p.strip() for p in set_segment.split(",")]
            val_idx = 0
            for part in parts:
                col, rhs = [x.strip() for x in part.split("=", 1)]
                if rhs.upper() == "NOW()":
                    new_c[col] = now
                elif rhs == "%s":
                    val = self._unwrap(params[val_idx])
                    if col in {"monthly_rent", "security_deposit", "advance_rent"}:
                        val = Decimal(str(val))
                    new_c[col] = val
                    val_idx += 1
                else:
                    raise AssertionError(f"Unsupported UPDATE contracts expression: {part}")
            self._guard_locked_contract_update(c, new_c)
            self._check_contract_constraints(new_c)
            self.contracts[cid] = new_c
            return _FakeCursor([new_c])

        # contract_parties
        if norm.startswith("INSERT INTO contract_parties"):
            cid = params[0]
            c = self.contracts[cid]
            if c["is_locked"]:
                raise _FakeRaiseException(
                    f"Cannot add or remove parties on locked contract {cid}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            pid = uuid4()
            if "signer_name_en" in norm:
                row = {
                    "id": pid,
                    "contract_id": cid,
                    "user_id": params[1],
                    "role": params[2],
                    "signing_order": params[3],
                    "signer_name": params[4],
                    "signer_name_en": params[5],
                    "signer_email": params[6],
                    "signer_phone": params[7],
                    "sign_status": "PENDING",
                    "signature_storage_key": None,
                    "signed_at": None,
                    "signed_ip": None,
                    "signed_user_agent": None,
                    "verification_method": None,
                    "created_at": now,
                    "updated_at": now,
                }
            else:
                row = {
                    "id": pid,
                    "contract_id": cid,
                    "user_id": params[1],
                    "role": params[2],
                    "signing_order": params[3],
                    "signer_name": params[4],
                    "signer_name_en": None,
                    "signer_email": params[5],
                    "signer_phone": params[6],
                    "sign_status": "PENDING",
                    "signature_storage_key": None,
                    "signed_at": None,
                    "signed_ip": None,
                    "signed_user_agent": None,
                    "verification_method": None,
                    "created_at": now,
                    "updated_at": now,
                }
            self.parties[pid] = row
            return _FakeCursor([row])

        if "SELECT DISTINCT role FROM contract_parties WHERE contract_id = %s" in norm:
            roles = {p["role"] for p in self.parties.values() if p["contract_id"] == params[0]}
            return _FakeCursor([{"role": r} for r in roles])

        if "SELECT role FROM contract_parties WHERE contract_id = %s" in norm:
            return _FakeCursor(
                [{"role": p["role"]} for p in self.parties.values() if p["contract_id"] == params[0]]
            )

        if "FROM contract_parties WHERE id = %s AND contract_id = %s" in norm and "user_id = %s" not in norm:
            p = self.parties.get(params[0])
            if p and p["contract_id"] == params[1]:
                return _FakeCursor([p])
            return _FakeCursor([])

        if "SELECT id FROM contract_parties WHERE contract_id = %s AND role IN ('LANDLORD', 'AGENT')" in norm:
            cid, uid, email, _ = params
            for p in self.parties.values():
                if (
                    p["contract_id"] == cid
                    and p["role"] in {"LANDLORD", "AGENT"}
                    and (
                        p["user_id"] == uid
                        or (email is not None and p["signer_email"].lower() == email.lower())
                    )
                ):
                    return _FakeCursor([{"id": p["id"]}])
            return _FakeCursor([])

        if "SELECT id FROM contract_parties WHERE contract_id = %s AND" in norm:
            cid, uid, email, _ = params
            for p in self.parties.values():
                if p["contract_id"] == cid and (
                    p["user_id"] == uid
                    or (email is not None and p["signer_email"].lower() == email.lower())
                ):
                    return _FakeCursor([{"id": p["id"]}])
            return _FakeCursor([])

        if "FROM contract_parties WHERE id = %s AND contract_id = %s AND" in norm:
            pid, cid, uid, email, _ = params
            p = self.parties.get(pid)
            if p and p["contract_id"] == cid and (
                p["user_id"] == uid
                or (email is not None and p["signer_email"].lower() == email.lower())
            ):
                return _FakeCursor([p])
            return _FakeCursor([])

        if "FROM contract_parties WHERE contract_id = %s AND ( user_id = %s" in norm:
            cid, uid, email, _ = params
            matches = [
                p
                for p in self.parties.values()
                if p["contract_id"] == cid
                and (
                    p["user_id"] == uid
                    or (email is not None and p["signer_email"].lower() == email.lower())
                )
            ]
            matches.sort(key=lambda x: (0 if x["sign_status"] != "SIGNED" else 1, x["signing_order"]))
            return _FakeCursor(matches)

        if "SELECT COUNT(*) AS pending_before FROM contract_parties" in norm:
            cid, order = params
            cnt = sum(
                1
                for p in self.parties.values()
                if p["contract_id"] == cid and p["signing_order"] < order and p["sign_status"] != "SIGNED"
            )
            return _FakeCursor([{"pending_before": cnt}])

        if "SELECT COUNT(*) AS remaining FROM contract_parties" in norm:
            cid = params[0]
            cnt = sum(
                1
                for p in self.parties.values()
                if p["contract_id"] == cid and p["sign_status"] != "SIGNED"
            )
            return _FakeCursor([{"remaining": cnt}])

        if "FROM contract_parties WHERE contract_id = %s ORDER BY" in norm:
            rows = [p for p in self.parties.values() if p["contract_id"] == params[0]]
            rows.sort(key=lambda x: (x["signing_order"], x["created_at"]))
            return _FakeCursor(rows)

        if norm.startswith("UPDATE contract_parties SET sign_status = 'SIGNED'"):
            if len(params) == 6:
                sig_key, signed_ip, ua, verification_method, pid, cid = params
            else:
                sig_key, signed_ip, ua, pid, cid = params
                verification_method = "SCOPED_LINK_ESIGN"
            p = self.parties[pid]
            if p["sign_status"] == "SIGNED":
                raise _FakeRaiseException(
                    f"Signed party {pid} cannot be modified",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            p["sign_status"] = "SIGNED"
            p["signature_storage_key"] = sig_key
            p["signed_at"] = now
            p["signed_ip"] = signed_ip
            p["signed_user_agent"] = ua
            p["verification_method"] = verification_method
            p["updated_at"] = now
            # Mirror PostgreSQL trigger `trg_auto_lock_contract_on_sign`
            c = self.contracts[cid]
            if not c["is_locked"]:
                c["is_locked"] = True
                c["locked_at"] = now
                c["updated_at"] = now
            return _FakeCursor([p])

        # signing_otps
        if norm.startswith("INSERT INTO signing_otps"):
            cid, pid, otp_hash, ttl_seconds = params
            exp = now + timedelta(seconds=int(ttl_seconds))
            self.signing_otps[(cid, pid)] = {
                "id": uuid4(),
                "contract_id": cid,
                "party_id": pid,
                "otp_hash": otp_hash,
                "attempts": 0,
                "expires_at": exp,
                "created_at": now,
            }
            return _FakeCursor([{"expires_at": exp}])

        if "FROM signing_otps WHERE contract_id = %s AND party_id = %s" in norm:
            row = self.signing_otps.get((params[0], params[1]))
            return _FakeCursor([row] if row else [])

        if norm.startswith("UPDATE signing_otps SET attempts = attempts + 1"):
            row = self.signing_otps[(params[0], params[1])]
            row["attempts"] += 1
            return _FakeCursor([{"attempts": row["attempts"]}])

        if norm.startswith("DELETE FROM signing_otps WHERE contract_id = %s AND party_id = %s"):
            self.signing_otps.pop((params[0], params[1]), None)
            return _FakeCursor([])

        # pdpa_consents
        if norm.startswith("INSERT INTO pdpa_consents"):
            row = {
                "id": uuid4(),
                "user_id": params[0],
                "contract_id": params[1],
                "purpose": params[2],
                "consent_version": params[3],
                "consented": params[4],
                "consented_at": now,
                "ip_address": params[5],
                "user_agent": params[6],
                "revoked_at": None,
                "created_at": now,
            }
            self.consents.append(row)
            return _FakeCursor([row])

        if "FROM pdpa_consents WHERE user_id = %s AND contract_id = %s" in norm:
            matches = [
                c
                for c in self.consents
                if c["user_id"] == params[0]
                and c["contract_id"] == params[1]
                and c["consented"] is True
                and c["revoked_at"] is None
            ]
            return _FakeCursor([{"id": matches[0]["id"]}] if matches else [])

        # contract_attachments
        if "SELECT COUNT(*) AS cnt FROM contract_attachments WHERE contract_id = %s" in norm:
            cnt = sum(1 for a in self.attachments.values() if a["contract_id"] == params[0])
            return _FakeCursor([{"cnt": cnt}])

        if "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order" in norm:
            orders = [
                a["sort_order"]
                for a in self.attachments.values()
                if a["contract_id"] == params[0] and a["category"] == params[1]
            ]
            return _FakeCursor([{"next_order": (max(orders) + 1) if orders else 0}])

        if norm.startswith("INSERT INTO contract_attachments"):
            aid = params[0]
            cid = params[1]
            c = self.contracts[cid]
            # Mirror Trigger `trg_guard_contract_attachments` (P0001 & P0002)
            if c["is_locked"]:
                raise _FakeRaiseException(
                    f"Cannot modify attachments of locked contract {cid}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            existing_cnt = sum(1 for a in self.attachments.values() if a["contract_id"] == cid)
            if existing_cnt >= 50:
                raise _FakeRaiseException(
                    f"Contract {cid} has reached the maximum limit of 50 attachments",
                    sqlstate="P0002",
                    hint="ATTACHMENT_LIMIT_REACHED",
                )
            row = {
                "id": aid,
                "contract_id": cid,
                "uploaded_by": params[2],
                "category": params[3],
                "room_tag": params[4],
                "caption": params[5],
                "sort_order": params[6],
                "processed_storage_key": params[7],
                "mime_type": params[8],
                "file_size_bytes": params[9],
                "has_watermark": params[10],
                "captured_at": params[11],
                "is_purged": False,
                "purged_at": None,
                "created_at": now,
                "updated_at": now,
            }
            self.attachments[aid] = row
            return _FakeCursor([row])

        if "SELECT id, processed_storage_key FROM contract_attachments WHERE contract_id = %s AND category = 'IDENTITY_OWNERSHIP' AND is_purged = FALSE" in norm:
            rows = [
                a
                for a in self.attachments.values()
                if a["contract_id"] == params[0]
                and a["category"] == "IDENTITY_OWNERSHIP"
                and not a["is_purged"]
            ]
            rows.sort(key=lambda x: (x["sort_order"], x["created_at"]))
            return _FakeCursor([{"id": a["id"], "processed_storage_key": a["processed_storage_key"]} for a in rows])

        # PDPA Purge UPDATE (passes locked trigger ONLY for IDENTITY_OWNERSHIP + is_purged=TRUE, purged_at=NOW())
        if norm.startswith("UPDATE contract_attachments SET is_purged = TRUE, purged_at = NOW()"):
            if "WHERE contract_id = %s AND id = ANY(%s)" in norm:
                cid, ids = params
                updated: list[dict[str, Any]] = []
                for aid in ids:
                    a = self.attachments.get(aid)
                    if (
                        a
                        and a["contract_id"] == cid
                        and a["category"] == "IDENTITY_OWNERSHIP"
                        and not a["is_purged"]
                    ):
                        a["is_purged"] = True
                        a["purged_at"] = now
                        a["updated_at"] = now
                        updated.append({"id": a["id"]})
                return _FakeCursor(updated)

            # Manual purge or direct SQL test: WHERE id = %s [AND contract_id = %s]
            aid = params[0]
            a = self.attachments[aid]
            c = self.contracts[a["contract_id"]]
            if c["is_locked"] and a["category"] != "IDENTITY_OWNERSHIP":
                raise _FakeRaiseException(
                    f"Cannot modify attachments of locked contract {a['contract_id']}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            a["is_purged"] = True
            a["purged_at"] = now
            a["updated_at"] = now
            return _FakeCursor([a])

        if "SELECT id FROM contract_attachments WHERE contract_id = %s AND id = ANY(%s)" in norm:
            cid, ids = params
            return _FakeCursor(
                [{"id": a["id"]} for a in self.attachments.values() if a["contract_id"] == cid and a["id"] in ids]
            )

        if norm.startswith("UPDATE contract_attachments SET sort_order = %s"):
            order, aid, cid = params
            if self.contracts[cid]["is_locked"]:
                raise _FakeRaiseException(
                    f"Cannot modify attachments of locked contract {cid}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            a = self.attachments[aid]
            a["sort_order"] = order
            a["updated_at"] = now
            return _FakeCursor([])

        if norm.startswith("DELETE FROM contract_attachments WHERE id = %s AND contract_id = %s"):
            aid, cid = params
            if self.contracts[cid]["is_locked"]:
                raise _FakeRaiseException(
                    f"Cannot modify attachments of locked contract {cid}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            a = self.attachments.get(aid)
            if not a or a["contract_id"] != cid:
                return _FakeCursor([])
            del self.attachments[aid]
            return _FakeCursor([a])

        if norm.startswith("DELETE FROM contract_attachments WHERE id = %s"):
            aid = params[0]
            a = self.attachments.get(aid)
            if not a:
                return _FakeCursor([])
            if self.contracts[a["contract_id"]]["is_locked"]:
                raise _FakeRaiseException(
                    f"Cannot modify attachments of locked contract {a['contract_id']}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            del self.attachments[aid]
            return _FakeCursor([a])

        if "FROM contract_attachments WHERE contract_id = %s AND is_purged = FALSE" in norm:
            rows = [
                a
                for a in self.attachments.values()
                if a["contract_id"] == params[0] and not a["is_purged"]
            ]
            rows.sort(key=lambda x: (x["category"], x["sort_order"], x["created_at"]))
            return _FakeCursor(rows)

        if "FROM contract_attachments WHERE contract_id = %s AND id = ANY(%s)" in norm:
            cid, ids = params
            rows = [a for a in self.attachments.values() if a["contract_id"] == cid and a["id"] in ids]
            rows.sort(key=lambda x: (x["category"], x["sort_order"], x["created_at"]))
            return _FakeCursor(rows)

        if "FROM contract_attachments WHERE contract_id = %s ORDER BY" in norm:
            rows = [a for a in self.attachments.values() if a["contract_id"] == params[0]]
            rows.sort(key=lambda x: (x["category"], x["sort_order"], x["created_at"]))
            return _FakeCursor(rows)

        if "FROM contract_attachments WHERE id = %s" in norm:
            a = self.attachments.get(params[0])
            return _FakeCursor([a] if a else [])

        # contract_payments
        if norm.startswith("INSERT INTO contract_payments"):
            cid = params[0]
            c = self.contracts[cid]
            if c["status"] in {"VOID", "ENDED", "EXPIRED", "FORFEITED"}:
                raise _FakeRaiseException(
                    f"Cannot create payment on {c['status']} contract {cid}",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            pid = uuid4()
            row = {
                "id": pid,
                "contract_id": cid,
                "purpose": params[1],
                "amount": Decimal(str(params[2])),
                "promptpay_target": params[3],
                "bank_account_info": self._unwrap(params[4]),
                "slip_storage_key": None,
                "slip_uploaded_at": None,
                "transfer_ref_no": None,
                "payment_status": "PENDING",
                "verified_by": None,
                "verified_at": None,
                "rejection_reason": None,
                "created_at": now,
                "updated_at": now,
            }
            self.payments[pid] = row
            return _FakeCursor([row])

        if "SELECT COUNT(*) AS cnt FROM contract_payments WHERE contract_id = %s" in norm:
            cid = params[0]
            cnt = sum(1 for pay in self.payments.values() if pay["contract_id"] == cid)
            return _FakeCursor([{"cnt": cnt}])

        if "SELECT COUNT(*) AS verified_count FROM contract_payments" in norm:
            cid = params[0]
            cnt = sum(
                1
                for pay in self.payments.values()
                if pay["contract_id"] == cid
                and pay["purpose"] == "BOOKING_FEE"
                and pay["payment_status"] == "VERIFIED"
            )
            return _FakeCursor([{"verified_count": cnt}])

        if "SELECT amount FROM contract_payments WHERE contract_id = %s AND purpose = 'BOOKING_FEE' AND payment_status = 'VERIFIED'" in norm:
            cid = params[0]
            rows = [
                {"amount": pay["amount"]}
                for pay in self.payments.values()
                if pay["contract_id"] == cid
                and pay["purpose"] == "BOOKING_FEE"
                and pay["payment_status"] == "VERIFIED"
            ]
            return _FakeCursor(rows)

        if "FROM contract_payments WHERE id = %s AND contract_id = %s" in norm:
            pay = self.payments.get(params[0])
            if pay and pay["contract_id"] == params[1]:
                return _FakeCursor([pay])
            return _FakeCursor([])

        if "FROM contract_payments WHERE contract_id = %s ORDER BY" in norm:
            rows = [pay for pay in self.payments.values() if pay["contract_id"] == params[0]]
            rows.sort(key=lambda x: x["created_at"])
            return _FakeCursor(rows)

        if norm.startswith("UPDATE contract_payments SET slip_storage_key = %s"):
            new_key, ref_no, pid, cid = params
            pay = self.payments[pid]
            if pay["payment_status"] == "VERIFIED":
                raise _FakeRaiseException(
                    f"Verified payment {pid} cannot be modified or deleted",
                    sqlstate="P0004",
                    hint="PAYMENT_VERIFIED_IMMUTABLE",
                )
            pay["slip_storage_key"] = new_key
            pay["slip_uploaded_at"] = now
            pay["transfer_ref_no"] = ref_no
            pay["payment_status"] = "SLIP_UPLOADED"
            pay["rejection_reason"] = None
            pay["updated_at"] = now
            return _FakeCursor([pay])

        if norm.startswith("UPDATE contract_payments SET payment_status = 'VERIFIED'"):
            verifier_id, pid, cid = params
            pay = self.payments[pid]
            if pay["payment_status"] == "VERIFIED":
                raise _FakeRaiseException(
                    f"Verified payment {pid} cannot be modified or deleted",
                    sqlstate="P0004",
                    hint="PAYMENT_VERIFIED_IMMUTABLE",
                )
            pay["payment_status"] = "VERIFIED"
            pay["verified_by"] = verifier_id
            pay["verified_at"] = now
            pay["rejection_reason"] = None
            pay["updated_at"] = now
            return _FakeCursor([pay])

        if norm.startswith("UPDATE contract_payments SET payment_status = 'REJECTED'"):
            reason, pid, cid = params
            pay = self.payments[pid]
            if pay["payment_status"] == "VERIFIED":
                raise _FakeRaiseException(
                    f"Verified payment {pid} cannot be modified or deleted",
                    sqlstate="P0004",
                    hint="PAYMENT_VERIFIED_IMMUTABLE",
                )
            pay["payment_status"] = "REJECTED"
            pay["rejection_reason"] = reason
            pay["verified_by"] = None
            pay["verified_at"] = None
            pay["updated_at"] = now
            return _FakeCursor([pay])

        if norm.startswith("UPDATE contract_payments SET"):
            # Mirror trg_guard_locked_contract_payments (sql/02_triggers.sql):
            # - VERIFIED payments are strictly immutable (P0004)
            # - When parent contract is_locked=TRUE, payment terms (amount/purpose/promptpay_target) cannot change (P0001)
            pid = params[-1]
            pay = self.payments[pid]
            if pay["payment_status"] == "VERIFIED":
                raise _FakeRaiseException(
                    f"Verified payment {pid} cannot be modified or deleted",
                    sqlstate="P0004",
                    hint="PAYMENT_VERIFIED_IMMUTABLE",
                )
            parent = self.contracts[pay["contract_id"]]
            if parent["is_locked"] and any(
                col in norm for col in ("amount =", "purpose =", "promptpay_target =", "bank_account_info =")
            ):
                raise _FakeRaiseException(
                    f"Contract {parent['id']} is locked; payment terms cannot be modified",
                    sqlstate="P0001",
                    hint="CONTRACT_LOCKED",
                )
            if "amount = %s" in norm:
                pay["amount"] = Decimal(str(params[0]))
            pay["updated_at"] = now
            return _FakeCursor([pay])

        if norm.startswith("DELETE FROM contract_payments WHERE id = %s"):
            pid = params[0]
            pay = self.payments.get(pid)
            if pay:
                if pay["payment_status"] == "VERIFIED":
                    raise _FakeRaiseException(
                        f"Verified payment {pid} cannot be modified or deleted",
                        sqlstate="P0004",
                        hint="PAYMENT_VERIFIED_IMMUTABLE",
                    )
                parent = self.contracts[pay["contract_id"]]
                if parent["is_locked"]:
                    raise _FakeRaiseException(
                        f"Contract {parent['id']} is locked; payments cannot be deleted",
                        sqlstate="P0001",
                        hint="CONTRACT_LOCKED",
                    )
                self.payments.pop(pid, None)
            return _FakeCursor([])

        # contract_audit_logs
        if norm.startswith("INSERT INTO contract_audit_logs"):
            self._audit_seq += 1
            if len(params) == 7:
                row = {
                    "id": self._audit_seq,
                    "contract_id": params[0],
                    "actor_user_id": params[1],
                    "actor_party_id": params[2],
                    "event_type": params[3],
                    "ip_address": params[4],
                    "user_agent": params[5],
                    "metadata": self._unwrap(params[6]),
                    "created_at": now,
                }
            else:
                if "'PDPA_IDENTITY_PURGED'" in norm:
                    event_type, ua = "PDPA_IDENTITY_PURGED", "system/pdpa-purge-cron"
                elif "'PDF_GENERATED'" in norm:
                    event_type, ua = "PDF_GENERATED", "system/background-pdf"
                else:
                    event_type, ua = "PDF_GENERATION_FAILED", "system/background-pdf"
                row = {
                    "id": self._audit_seq,
                    "contract_id": params[0],
                    "actor_user_id": None,
                    "actor_party_id": None,
                    "event_type": event_type,
                    "ip_address": None,
                    "user_agent": ua,
                    "metadata": self._unwrap(params[1]),
                    "created_at": now,
                }
            self.audit_logs.append(row)
            return _FakeCursor([row])

        if "SELECT COUNT(*) AS cnt FROM contract_audit_logs WHERE contract_id = %s" in norm:
            cnt = sum(1 for log in self.audit_logs if log["contract_id"] == params[0])
            return _FakeCursor([{"cnt": cnt}])

        if "FROM contract_audit_logs WHERE contract_id = %s AND event_type = %s" in norm:
            rows = [
                log
                for log in self.audit_logs
                if log["contract_id"] == params[0] and log["event_type"] == params[1]
            ]
            rows.sort(key=lambda x: (x["created_at"], x["id"]), reverse=True)
            return _FakeCursor(rows)

        if "FROM contract_audit_logs WHERE contract_id = %s ORDER BY" in norm:
            cid, limit, offset = params
            rows = [log for log in self.audit_logs if log["contract_id"] == cid]
            rows.sort(key=lambda x: (x["created_at"], x["id"]), reverse=True)
            return _FakeCursor(rows[offset : offset + limit])

        raise AssertionError(f"Unhandled InMemoryPostgresDB SQL: {norm}")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _apply_sql_files_if_needed(dsn: str) -> None:
    sql_dir = PROJECT_ROOT / "sql"
    with open_db_connection(dsn) as conn:
        for fname in ("01_schema.sql", "02_triggers.sql"):
            script = (sql_dir / fname).read_text(encoding="utf-8")
            conn.execute(script)
        conn.commit()


@pytest.fixture(scope="session")
def resolved_test_db_url() -> str | None:
    """Return validated test DATABASE_URL if configured, else None for in-memory fallback."""
    dsn = (os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        return None
    assert_safe_test_database_url(dsn)
    _apply_sql_files_if_needed(dsn)
    return dsn


@pytest.fixture()
def integration_ctx(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    resolved_test_db_url: str | None,
):
    """Full integration context: TestClient + DB (Neon Test Branch or InMemory) + Storage."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("JWT_SECRET", "integration-test-jwt-secret-at-least-32-chars!")
    monkeypatch.setenv("SIGNED_URL_TTL_SECONDS", "600")

    local_font_dir = PROJECT_ROOT / "tmp" / "fonts"
    if (local_font_dir / "Sarabun-Regular.ttf").is_file():
        monkeypatch.setenv("PDF_FONT_DIR", str(local_font_dir))
        monkeypatch.setenv("WATERMARK_FONT_PATH", str(local_font_dir / "Sarabun-Regular.ttf"))

    get_settings.cache_clear()
    get_storage_adapter.cache_clear()

    use_real_storage = bool(request.config.getoption("--use-real-storage")) or (
        os.environ.get("USE_REAL_STORAGE", "").strip().lower() == "true"
    )
    storage: PrivateStorageAdapter = (
        build_storage_adapter() if use_real_storage else FakeInMemoryStorageAdapter()
    )

    test_app = create_app()
    test_app.dependency_overrides[get_storage_adapter] = lambda: storage
    monkeypatch.setattr("app.main.get_storage_adapter", lambda: storage)

    if resolved_test_db_url is not None:
        monkeypatch.setenv("DATABASE_URL", resolved_test_db_url)
        get_settings.cache_clear()

        db_conn = open_db_connection(resolved_test_db_url)
        truncate_all_tables(db_conn, database_url=resolved_test_db_url)

        def _override_db():
            conn = open_db_connection(resolved_test_db_url)
            try:
                yield conn
            except Exception:
                try:
                    if not conn.closed:
                        conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                if not conn.closed:
                    conn.close()

        test_app.dependency_overrides[get_db_conn] = _override_db
        monkeypatch.setattr(
            "app.main.open_db_connection",
            lambda dsn=None: open_db_connection(dsn or resolved_test_db_url),
        )

        client = TestClient(test_app, raise_server_exceptions=False)
        try:
            yield {
                "client": client,
                "db": db_conn,
                "storage": storage,
                "app": test_app,
                "is_real_db": True,
                "database_url": resolved_test_db_url,
            }
        finally:
            if not db_conn.closed:
                db_conn.rollback()
                db_conn.close()
            get_settings.cache_clear()
            get_storage_adapter.cache_clear()
    else:
        mem_db = InMemoryPostgresDB()

        def _override_mem_db():
            yield mem_db

        test_app.dependency_overrides[get_db_conn] = _override_mem_db
        monkeypatch.setattr("app.main.open_db_connection", lambda dsn=None: mem_db)

        client = TestClient(test_app, raise_server_exceptions=False)
        try:
            yield {
                "client": client,
                "db": mem_db,
                "storage": storage,
                "app": test_app,
                "is_real_db": False,
                "database_url": None,
            }
        finally:
            get_settings.cache_clear()
            get_storage_adapter.cache_clear()
