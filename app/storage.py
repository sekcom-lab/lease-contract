"""Private Object Storage Adapter supporting Supabase Storage (httpx), Cloudflare R2 (boto3),
and Local Private Storage (.local_storage/ with short-lived signed tokens for local development).

Security invariants (MASTER_RULES.md):
- Private buckets ONLY. Never set public ACLs and never construct or return public URLs.
- All file access for end users must use time-limited Signed URLs (max 600 seconds).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from app.config import PROJECT_ROOT, Settings, get_settings
from app.errors import AppError, StorageConfigurationError, StorageError

MAX_SIGNED_URL_TTL_SECONDS = 600


def normalize_object_key(object_key: str) -> str:
    """Sanitize and validate an object storage key against path traversal."""
    cleaned = object_key.strip().lstrip("/")
    if not cleaned:
        raise ValueError("Storage object_key must not be empty.")
    segments = cleaned.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise ValueError(f"Unsafe storage object_key: '{object_key}'")
    return cleaned


def validate_signed_url_ttl(expires_in: int) -> int:
    """Enforce signed URL expiry bounds (1..600 seconds)."""
    if not isinstance(expires_in, int) or expires_in < 1 or expires_in > MAX_SIGNED_URL_TTL_SECONDS:
        raise ValueError(
            f"Signed URL TTL must be between 1 and {MAX_SIGNED_URL_TTL_SECONDS} seconds (got {expires_in})."
        )
    return expires_in


class PrivateStorageAdapter(ABC):
    """Abstract interface for private object storage providers."""

    provider_name: str
    bucket: str

    @abstractmethod
    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        upsert: bool = False,
    ) -> str:
        """Upload private object bytes and return the normalized object key."""

    @abstractmethod
    def download_bytes(self, object_key: str) -> bytes:
        """Download private object bytes using authenticated server credentials."""

    @abstractmethod
    def delete_object(self, object_key: str) -> None:
        """Delete a private object (idempotent if already absent)."""

    @abstractmethod
    def create_signed_url(self, object_key: str, *, expires_in: int = 600) -> str:
        """Generate a short-lived signed download URL (max 600 seconds)."""


class SupabaseStorageAdapter(PrivateStorageAdapter):
    """Supabase Private Storage REST API adapter powered by httpx."""

    provider_name = "supabase"

    def __init__(
        self,
        *,
        supabase_url: str,
        service_role_key: str,
        bucket: str,
        timeout_seconds: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.supabase_url = supabase_url.strip().rstrip("/")
        self.service_role_key = service_role_key.strip()
        self.bucket = bucket.strip()

        if not self.supabase_url:
            raise StorageConfigurationError("SUPABASE_URL is required when STORAGE_PROVIDER=supabase.")
        if not self.service_role_key:
            raise StorageConfigurationError(
                "SUPABASE_SERVICE_ROLE_KEY is required when STORAGE_PROVIDER=supabase."
            )
        if not self.bucket:
            raise StorageConfigurationError(
                "PRIVATE_STORAGE_BUCKET (or SUPABASE_STORAGE_BUCKET) is required."
            )

        self._api_base = f"{self.supabase_url}/storage/v1"
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=10.0),
            follow_redirects=False,
        )

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.service_role_key}",
            "apikey": self.service_role_key,
        }
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _encode_key(object_key: str) -> str:
        return quote(normalize_object_key(object_key), safe="/")

    @staticmethod
    def _encode_bucket(bucket: str) -> str:
        return quote(bucket, safe="")

    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        upsert: bool = False,
    ) -> str:
        key = normalize_object_key(object_key)
        encoded_bucket = self._encode_bucket(self.bucket)
        encoded_key = self._encode_key(key)
        url = f"{self._api_base}/object/{encoded_bucket}/{encoded_key}"

        try:
            resp = self._client.post(
                url,
                content=data,
                headers=self._auth_headers(
                    {
                        "Content-Type": content_type,
                        "Cache-Control": "no-store, private",
                        "x-upsert": "true" if upsert else "false",
                    }
                ),
            )
        except httpx.HTTPError as exc:
            raise StorageError(f"Supabase upload request failed: {exc}") from exc

        if resp.status_code not in {200, 201}:
            raise StorageError(
                f"Supabase upload failed with HTTP {resp.status_code}: {resp.text[:300]}"
            )
        return key

    def download_bytes(self, object_key: str) -> bytes:
        key = normalize_object_key(object_key)
        encoded_bucket = self._encode_bucket(self.bucket)
        encoded_key = self._encode_key(key)
        # Always use the authenticated private object route, never /object/public/
        url = f"{self._api_base}/object/authenticated/{encoded_bucket}/{encoded_key}"

        try:
            resp = self._client.get(url, headers=self._auth_headers())
        except httpx.HTTPError as exc:
            raise StorageError(f"Supabase download request failed: {exc}") from exc

        if resp.status_code == 404:
            raise StorageError(
                f"Object not found in private storage: {key}",
                error_code="STORAGE_OBJECT_NOT_FOUND",
                status_code=404,
            )
        if resp.status_code != 200:
            raise StorageError(
                f"Supabase download failed with HTTP {resp.status_code}: {resp.text[:300]}"
            )
        return resp.content

    def delete_object(self, object_key: str) -> None:
        key = normalize_object_key(object_key)
        encoded_bucket = self._encode_bucket(self.bucket)
        url = f"{self._api_base}/object/{encoded_bucket}"

        try:
            resp = self._client.request(
                "DELETE",
                url,
                json={"prefixes": [key]},
                headers=self._auth_headers({"Content-Type": "application/json"}),
            )
        except httpx.HTTPError as exc:
            raise StorageError(f"Supabase delete request failed: {exc}") from exc

        if resp.status_code not in {200, 204, 404}:
            raise StorageError(
                f"Supabase delete failed with HTTP {resp.status_code}: {resp.text[:300]}"
            )

    def create_signed_url(self, object_key: str, *, expires_in: int = 600) -> str:
        ttl = validate_signed_url_ttl(expires_in)
        key = normalize_object_key(object_key)
        encoded_bucket = self._encode_bucket(self.bucket)
        encoded_key = self._encode_key(key)
        url = f"{self._api_base}/object/sign/{encoded_bucket}/{encoded_key}"

        try:
            resp = self._client.post(
                url,
                json={"expiresIn": ttl},
                headers=self._auth_headers({"Content-Type": "application/json"}),
            )
        except httpx.HTTPError as exc:
            raise StorageError(f"Supabase sign-URL request failed: {exc}") from exc

        if resp.status_code != 200:
            raise StorageError(
                f"Supabase sign-URL failed with HTTP {resp.status_code}: {resp.text[:300]}"
            )

        payload: dict[str, Any] = resp.json()
        raw_signed = payload.get("signedURL") or payload.get("signedUrl")
        if not raw_signed or not isinstance(raw_signed, str):
            raise StorageError("Supabase sign-URL response did not include 'signedURL'.")

        if raw_signed.startswith(("https://", "http://")):
            full_url = raw_signed
        elif raw_signed.startswith("/storage/v1/"):
            full_url = f"{self.supabase_url}{raw_signed}"
        elif raw_signed.startswith("/"):
            full_url = f"{self._api_base}{raw_signed}"
        else:
            full_url = f"{self._api_base}/{raw_signed}"

        if "/object/public/" in full_url:
            raise StorageError("Refusing to return a public storage URL.")
        return full_url

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class R2StorageAdapter(PrivateStorageAdapter):
    """Cloudflare R2 Private S3-compatible adapter powered by boto3 (SigV4)."""

    provider_name = "r2"

    def __init__(
        self,
        *,
        endpoint_url: str,
        access_key_id: str,
        secret_access_key: str,
        bucket: str,
        s3_client: Any | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url.strip().rstrip("/")
        self.access_key_id = access_key_id.strip()
        self.secret_access_key = secret_access_key.strip()
        self.bucket = bucket.strip()

        if not self.bucket:
            raise StorageConfigurationError("PRIVATE_STORAGE_BUCKET (or R2_BUCKET) is required.")

        if s3_client is not None:
            self._client = s3_client
            return

        if not self.endpoint_url:
            raise StorageConfigurationError("R2_ENDPOINT_URL is required when STORAGE_PROVIDER=r2.")
        if not self.access_key_id or not self.secret_access_key:
            raise StorageConfigurationError(
                "R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required when STORAGE_PROVIDER=r2."
            )

        import boto3
        from botocore.config import Config

        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            region_name="auto",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=10,
                read_timeout=30,
            ),
        )

    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        upsert: bool = False,
    ) -> str:
        key = normalize_object_key(object_key)
        kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "Body": data,
            "ContentType": content_type,
            "CacheControl": "no-store, private",
        }
        # Never set ACL='public-read' — object remains strictly private
        try:
            self._client.put_object(**kwargs)
        except Exception as exc:
            raise StorageError(f"R2 upload failed: {exc}") from exc
        return key

    def download_bytes(self, object_key: str) -> bytes:
        key = normalize_object_key(object_key)
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=key)
            body = resp["Body"]
            try:
                return body.read()
            finally:
                close_fn = getattr(body, "close", None)
                if callable(close_fn):
                    close_fn()
        except Exception as exc:
            status_code = getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status_code == 404:
                raise StorageError(
                    f"Object not found in private storage: {key}",
                    error_code="STORAGE_OBJECT_NOT_FOUND",
                    status_code=404,
                ) from exc
            raise StorageError(f"R2 download failed: {exc}") from exc

    def delete_object(self, object_key: str) -> None:
        key = normalize_object_key(object_key)
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            resp = getattr(exc, "response", None) or {}
            status_code = resp.get("ResponseMetadata", {}).get("HTTPStatusCode")
            err_code = str(resp.get("Error", {}).get("Code", ""))
            if status_code == 404 or err_code in {"NoSuchKey", "NotFound", "404"}:
                return
            raise StorageError(f"R2 delete failed: {exc}") from exc

    def create_signed_url(self, object_key: str, *, expires_in: int = 600) -> str:
        ttl = validate_signed_url_ttl(expires_in)
        key = normalize_object_key(object_key)
        try:
            signed_url = self._client.generate_presigned_url(
                ClientMethod="get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": key,
                    "ResponseCacheControl": "no-store, private",
                },
                ExpiresIn=ttl,
            )
        except Exception as exc:
            raise StorageError(f"R2 presigned URL generation failed: {exc}") from exc

        if not signed_url or not isinstance(signed_url, str):
            raise StorageError("R2 presigned URL generation returned an empty URL.")
        return signed_url


class LocalStorageAdapter(PrivateStorageAdapter):
    """Local private filesystem storage in `.local_storage/` with signed JWT download tokens.

    Intended for local development/testing when Supabase/R2 credentials are not yet configured.
    Never exposes a static public folder; all reads require a short-lived signed token
    verified by `GET /api/v1/storage/local?token=...` with `Cache-Control: no-store, private`.
    """

    provider_name = "local"

    def __init__(
        self,
        *,
        base_dir: str | Path | None = None,
        bucket: str = "lease-private",
        signing_secret: str,
        signing_algorithm: str = "HS256",
    ) -> None:
        self.bucket = bucket.strip() or "lease-private"
        self.signing_secret = signing_secret.strip()
        self.signing_algorithm = signing_algorithm.strip() or "HS256"
        if not self.signing_secret:
            raise StorageConfigurationError(
                "JWT_SECRET is required to sign temporary URLs for STORAGE_PROVIDER=local."
            )

        root = Path(base_dir) if base_dir is not None else (PROJECT_ROOT / ".local_storage")
        self._root_dir = (root.resolve() / self.bucket).resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, object_key: str) -> tuple[str, Path]:
        key = normalize_object_key(object_key)
        target = (self._root_dir / Path(*key.split("/"))).resolve()
        if not target.is_relative_to(self._root_dir):
            raise StorageError(f"Unsafe local storage object_key: '{object_key}'")
        return key, target

    def upload_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        upsert: bool = False,
    ) -> str:
        key, target = self._resolve_path(object_key)
        if not upsert and target.exists():
            raise StorageError(
                f"Object already exists in local private storage: {key}",
                error_code="STORAGE_OBJECT_EXISTS",
                status_code=409,
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return key

    def download_bytes(self, object_key: str) -> bytes:
        key, target = self._resolve_path(object_key)
        if not target.is_file():
            raise StorageError(
                f"Object not found in private storage: {key}",
                error_code="STORAGE_OBJECT_NOT_FOUND",
                status_code=404,
            )
        return target.read_bytes()

    def delete_object(self, object_key: str) -> None:
        _key, target = self._resolve_path(object_key)
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError(f"Local storage delete failed: {exc}") from exc

    def create_signed_url(self, object_key: str, *, expires_in: int = 600) -> str:
        ttl = validate_signed_url_ttl(expires_in)
        key = normalize_object_key(object_key)
        now = datetime.now(timezone.utc)
        token = jwt.encode(
            {
                "token_type": "local_storage_signed_url",
                "bucket": self.bucket,
                "object_key": key,
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(seconds=ttl)).timestamp()),
            },
            self.signing_secret,
            algorithm=self.signing_algorithm,
        )
        return f"/api/v1/storage/local?token={quote(token, safe='')}"

    def verify_signed_token(self, token: str) -> str:
        """Verify a temporary local signed download token and return the normalized object_key."""
        try:
            payload = jwt.decode(
                token,
                self.signing_secret,
                algorithms=[self.signing_algorithm],
                options={"require": ["exp"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AppError(
                status_code=401,
                error_code="SIGNED_URL_EXPIRED",
                detail="Signed download URL has expired.",
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise AppError(
                status_code=401,
                error_code="INVALID_SIGNED_URL",
                detail="Invalid signed download URL token.",
            ) from exc

        if (
            not isinstance(payload, dict)
            or payload.get("token_type") != "local_storage_signed_url"
            or payload.get("bucket") != self.bucket
            or not isinstance(payload.get("object_key"), str)
        ):
            raise AppError(
                status_code=401,
                error_code="INVALID_SIGNED_URL",
                detail="Malformed signed download URL token.",
            )
        return normalize_object_key(payload["object_key"])


def build_storage_adapter(settings: Settings | None = None) -> PrivateStorageAdapter:
    """Instantiate the configured private storage adapter from settings."""
    cfg = settings or get_settings()
    provider = cfg.storage_provider.lower()

    if provider == "supabase":
        return SupabaseStorageAdapter(
            supabase_url=cfg.supabase_url,
            service_role_key=cfg.supabase_service_role_key,
            bucket=cfg.private_storage_bucket,
        )

    if provider == "r2":
        return R2StorageAdapter(
            endpoint_url=cfg.r2_endpoint_url,
            access_key_id=cfg.r2_access_key_id,
            secret_access_key=cfg.r2_secret_access_key,
            bucket=cfg.private_storage_bucket,
        )

    if provider == "local":
        return LocalStorageAdapter(
            base_dir=cfg.local_storage_dir,
            bucket=cfg.private_storage_bucket,
            signing_secret=cfg.jwt_secret,
            signing_algorithm=cfg.jwt_algorithm,
        )

    raise StorageConfigurationError(
        f"Unsupported STORAGE_PROVIDER='{provider}'. Expected 'supabase', 'r2', or 'local'."
    )


@lru_cache(maxsize=1)
def get_storage_adapter() -> PrivateStorageAdapter:
    """FastAPI dependency returning a cached PrivateStorageAdapter instance."""
    return build_storage_adapter()
