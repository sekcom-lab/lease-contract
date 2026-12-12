"""Application configuration with Free-Tier (512 MB RAM) & security fail-fast guardrails."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ALLOWED_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})
DEFAULT_SARABUN_FONT = "/usr/share/fonts/truetype/sarabun/Sarabun-Regular.ttf"


def _load_dotenv_if_present(env_path: Path | None = None) -> None:
    """Minimal .env loader (only sets keys not already present in os.environ)."""
    target = env_path or (PROJECT_ROOT / ".env")
    if not target.is_file():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


def _sanitize_database_url(raw: str | None) -> str:
    """Strip accidental whitespace, newlines, surrounding quotes, or 'psql ' prefix."""
    cleaned = (raw or "").strip()
    if cleaned.lower().startswith("psql "):
        cleaned = cleaned[5:].strip()
    prev = None
    while cleaned != prev:
        prev = cleaned
        cleaned = cleaned.strip().strip("\"'`").strip()
    return "".join(part.strip() for part in cleaned.splitlines())


@dataclass(frozen=True, slots=True)
class Settings:
    app_env: str
    app_name: str
    tz: str
    database_url: str
    jwt_secret: str
    jwt_algorithm: str
    jwt_expire_minutes: int
    signing_link_expire_minutes: int
    storage_provider: str
    private_storage_bucket: str
    local_storage_dir: str
    signed_url_ttl_seconds: int
    supabase_url: str
    supabase_service_role_key: str
    r2_endpoint_url: str
    r2_access_key_id: str
    r2_secret_access_key: str
    max_photos_per_contract: int
    max_upload_mb: int
    max_pdf_mb: int
    pdf_font_dir: str
    watermark_font_path: str

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_pdf_bytes(self) -> int:
        return self.max_pdf_mb * 1024 * 1024

    def validate_runtime_guards(self) -> None:
        """Fail-fast security invariants required by MASTER_RULES.md."""
        if self.storage_provider not in {"supabase", "r2", "local"}:
            raise RuntimeError(
                f"Unsupported STORAGE_PROVIDER='{self.storage_provider}'. "
                "Must be 'supabase', 'r2', or 'local'."
            )

        if not (1 <= self.signed_url_ttl_seconds <= 600):
            raise RuntimeError(
                f"SIGNED_URL_TTL_SECONDS={self.signed_url_ttl_seconds} out of bounds (must be 1..600 seconds)."
            )

        if self.is_production and (not self.jwt_secret or len(self.jwt_secret) < 32):
            raise RuntimeError(
                "SECURITY VIOLATION: JWT_SECRET must be set to at least 32 characters in production."
            )


def load_settings() -> Settings:
    """Build and validate Settings from environment variables."""
    _load_dotenv_if_present()

    app_env = os.environ.get("APP_ENV", "development").strip() or "development"
    storage_provider = (
        os.environ.get("STORAGE_PROVIDER", "local").strip().lower() or "local"
    )

    private_bucket = os.environ.get("PRIVATE_STORAGE_BUCKET", "").strip()
    if not private_bucket:
        if storage_provider == "supabase":
            private_bucket = os.environ.get("SUPABASE_STORAGE_BUCKET", "").strip()
        elif storage_provider == "r2":
            private_bucket = os.environ.get("R2_BUCKET", "").strip()
    if not private_bucket:
        private_bucket = "lease-private"

    local_storage_dir = (
        os.environ.get("LOCAL_STORAGE_DIR", "").strip()
        or str(PROJECT_ROOT / ".local_storage")
    )

    pdf_font_dir = (
        os.environ.get("PDF_FONT_DIR", "/usr/share/fonts/truetype/sarabun").strip()
        or "/usr/share/fonts/truetype/sarabun"
    )
    watermark_font_path = (
        os.environ.get("WATERMARK_FONT_PATH", "").strip()
        or f"{pdf_font_dir.rstrip('/')}/Sarabun-Regular.ttf"
    )

    jwt_secret = os.environ.get("JWT_SECRET", "").strip()
    if not jwt_secret and app_env.lower() != "production":
        jwt_secret = "dev-insecure-jwt-secret-change-me-32bytes!"

    settings = Settings(
        app_env=app_env,
        app_name=os.environ.get("APP_NAME", "lease-contract-platform").strip(),
        tz=os.environ.get("TZ", "Asia/Bangkok").strip() or "Asia/Bangkok",
        database_url=_sanitize_database_url(os.environ.get("DATABASE_URL", "")),
        jwt_secret=jwt_secret,
        jwt_algorithm=os.environ.get("JWT_ALGORITHM", "HS256").strip() or "HS256",
        jwt_expire_minutes=_parse_int(os.environ.get("JWT_EXPIRE_MINUTES"), 1440),
        signing_link_expire_minutes=_parse_int(
            os.environ.get("SIGNING_LINK_EXPIRE_MINUTES"), 10080
        ),
        storage_provider=storage_provider,
        private_storage_bucket=private_bucket,
        local_storage_dir=local_storage_dir,
        signed_url_ttl_seconds=_parse_int(os.environ.get("SIGNED_URL_TTL_SECONDS"), 600),
        supabase_url=os.environ.get("SUPABASE_URL", "").strip().rstrip("/"),
        supabase_service_role_key=os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip(),
        r2_endpoint_url=os.environ.get("R2_ENDPOINT_URL", "").strip().rstrip("/"),
        r2_access_key_id=os.environ.get("R2_ACCESS_KEY_ID", "").strip(),
        r2_secret_access_key=os.environ.get("R2_SECRET_ACCESS_KEY", "").strip(),
        max_photos_per_contract=_parse_int(os.environ.get("MAX_PHOTOS_PER_CONTRACT"), 50),
        max_upload_mb=_parse_int(os.environ.get("MAX_UPLOAD_MB"), 10),
        max_pdf_mb=_parse_int(os.environ.get("MAX_PDF_MB"), 18),
        pdf_font_dir=pdf_font_dir,
        watermark_font_path=watermark_font_path,
    )
    settings.validate_runtime_guards()
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings (call get_settings.cache_clear() in tests)."""
    return load_settings()
