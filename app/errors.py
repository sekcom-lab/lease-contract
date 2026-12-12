"""Structured application exceptions for consistent API error responses."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base structured HTTP error mapped to JSON {error_code, detail}."""

    def __init__(
        self,
        *,
        status_code: int,
        error_code: str,
        detail: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail
        self.extra = extra or {}


class ImageValidationError(AppError):
    """Raised when an uploaded image fails size, magic-byte, or decoding checks."""

    def __init__(
        self,
        detail: str,
        *,
        error_code: str = "INVALID_IMAGE",
        status_code: int = 422,
    ) -> None:
        super().__init__(
            status_code=status_code,
            error_code=error_code,
            detail=detail,
        )


class StorageError(AppError):
    """Raised when private object storage operations fail."""

    def __init__(
        self,
        detail: str,
        *,
        error_code: str = "STORAGE_ERROR",
        status_code: int = 502,
    ) -> None:
        super().__init__(
            status_code=status_code,
            error_code=error_code,
            detail=detail,
        )


class StorageConfigurationError(StorageError):
    """Raised when private storage credentials or provider config are invalid."""

    def __init__(self, detail: str) -> None:
        super().__init__(
            detail=detail,
            error_code="STORAGE_MISCONFIGURED",
            status_code=500,
        )


class PdfBuildError(AppError):
    """Raised when contract PDF rendering or size optimization fails."""

    def __init__(
        self,
        detail: str,
        *,
        error_code: str = "PDF_BUILD_FAILED",
        status_code: int = 500,
    ) -> None:
        super().__init__(
            status_code=status_code,
            error_code=error_code,
            detail=detail,
        )
