"""Neon PostgreSQL connection helpers using psycopg v3 with mandatory SSL."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.rows import dict_row

from app.config import ALLOWED_SSL_MODES, get_settings
from app.errors import AppError


def sanitize_database_url(raw: str | None) -> str:
    """Clean accidental whitespace, newlines, surrounding quotes, or 'psql ' prefix."""
    cleaned = (raw or "").strip()
    # Handle copy-paste from Neon dashboard such as: psql 'postgresql://...'
    if cleaned.lower().startswith("psql "):
        cleaned = cleaned[5:].strip()
    # Repeatedly strip surrounding whitespace and quote characters
    prev = None
    while cleaned != prev:
        prev = cleaned
        cleaned = cleaned.strip().strip("\"'`").strip()
    # Remove accidental line breaks inserted when pasting long DSNs
    cleaned = "".join(part.strip() for part in cleaned.splitlines())
    return cleaned


def resolve_neon_dsn(dsn: str | None = None) -> tuple[str, dict[str, Any]]:
    """Validate DATABASE_URL and enforce sslmode=require (or stricter) for Neon."""
    raw_dsn = sanitize_database_url(
        dsn if dsn is not None else get_settings().database_url
    )
    if not raw_dsn:
        raise AppError(
            status_code=503,
            error_code="DATABASE_NOT_CONFIGURED",
            detail="DATABASE_URL is not configured.",
        )

    parsed = urlparse(raw_dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError(
            f"Unsupported DATABASE_URL scheme '{parsed.scheme}'. Expected 'postgresql://' or 'postgres://'."
        )

    query_params = parse_qs(parsed.query)
    ssl_modes = query_params.get("sslmode")
    connect_kwargs: dict[str, Any] = {
        "row_factory": dict_row,
        "connect_timeout": 10,
    }

    if ssl_modes:
        sslmode = ssl_modes[-1].strip().lower()
        if sslmode not in ALLOWED_SSL_MODES:
            raise ValueError(
                f"Insecure sslmode='{sslmode}' is forbidden. "
                "Neon PostgreSQL requires sslmode=require (or verify-ca/verify-full)."
            )
    else:
        connect_kwargs["sslmode"] = "require"

    return raw_dsn, connect_kwargs


def open_db_connection(dsn: str | None = None) -> psycopg.Connection[dict[str, Any]]:
    """Open a psycopg v3 connection to Neon PostgreSQL with dict_row & SSL."""
    resolved_dsn, connect_kwargs = resolve_neon_dsn(dsn)
    return psycopg.connect(resolved_dsn, **connect_kwargs)


def get_db_conn() -> Generator[psycopg.Connection[dict[str, Any]], None, None]:
    """FastAPI dependency yielding a per-request psycopg v3 connection.

    Using per-request connections keeps idle RAM footprint minimal on Render Free
    (512 MB) and pairs cleanly with Neon Serverless auto-suspend / PgBouncer.
    """
    conn = open_db_connection()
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


def check_db_health(conn: psycopg.Connection[dict[str, Any]] | None = None) -> bool:
    """Execute SELECT 1 against Neon PostgreSQL to verify database connectivity."""
    if conn is not None:
        row = conn.execute("SELECT 1 AS ok").fetchone()
        return bool(row and row.get("ok") == 1)

    with open_db_connection() as local_conn:
        row = local_conn.execute("SELECT 1 AS ok").fetchone()
        return bool(row and row.get("ok") == 1)
