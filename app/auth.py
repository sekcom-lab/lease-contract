"""Authentication (User JWT + Guest Signer Scoped Token) & IDOR access guards."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

import jwt
from fastapi import Depends, Header, Request

from app.config import get_settings
from app.db import get_db_conn
from app.errors import AppError

PrincipalType = Literal["user", "guest_signer"]

PBKDF2_ALGORITHM = "sha256"
PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16


def hash_password(password: str) -> str:
    """Hash a plaintext password using stdlib PBKDF2-HMAC-SHA256 with random salt."""
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    salt = secrets.token_hex(PBKDF2_SALT_BYTES)
    dk = hashlib.pbkdf2_hmac(
        PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        salt.encode("ascii"),
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_{PBKDF2_ALGORITHM}${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash in constant time."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or not parts[0].startswith("pbkdf2_"):
        return False
    algo = parts[0].removeprefix("pbkdf2_")
    try:
        iterations = int(parts[1])
    except ValueError:
        return False
    if iterations < 10_000:
        return False
    salt, expected_hex = parts[2], parts[3]
    try:
        dk = hashlib.pbkdf2_hmac(
            algo,
            password.encode("utf-8"),
            salt.encode("ascii"),
            iterations,
        )
    except ValueError:
        return False
    return hmac.compare_digest(dk.hex(), expected_hex)


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    """Authenticated caller identity extracted from Bearer JWT."""

    principal_type: PrincipalType
    user_id: UUID | None
    email: str | None
    full_name: str | None = None
    party_id: UUID | None = None
    scoped_contract_id: UUID | None = None
    role: str | None = None
    scope: str | None = None

    @property
    def is_user(self) -> bool:
        return self.principal_type == "user" and self.user_id is not None

    @property
    def is_guest_signer(self) -> bool:
        return self.principal_type == "guest_signer" and self.party_id is not None


def _parse_uuid(value: Any, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError) as exc:
        raise AppError(
            status_code=401,
            error_code="INVALID_TOKEN",
            detail=f"Invalid UUID in token claim '{field_name}'.",
        ) from exc


def create_user_access_token(
    *,
    user_id: UUID,
    email: str,
    expires_minutes: int | None = None,
) -> str:
    """Issue a signed User JWT."""
    settings = get_settings()
    ttl = expires_minutes if expires_minutes is not None else settings.jwt_expire_minutes
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "token_type": "user",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_guest_signer_token(
    *,
    contract_id: UUID,
    party_id: UUID,
    role: str | None = None,
    signer_email: str | None = None,
    expires_minutes: int | None = None,
) -> str:
    """Issue a signed Scoped Signing Token (default 7 days) bound to one contract & party."""
    settings = get_settings()
    ttl = (
        expires_minutes
        if expires_minutes is not None
        else settings.signing_link_expire_minutes
    )
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "token_type": "guest_signer",
        "scope": "SIGN_PARTY",
        "contract_id": str(contract_id),
        "party_id": str(party_id),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
    }
    if role:
        payload["role"] = str(role).upper()
    if signer_email:
        payload["signer_email"] = signer_email
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_bearer_token(token: str) -> dict[str, Any]:
    """Decode and verify a JWT signature and expiration."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            status_code=401,
            error_code="TOKEN_EXPIRED",
            detail="Authentication token has expired.",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(
            status_code=401,
            error_code="INVALID_TOKEN",
            detail="Invalid authentication token.",
        ) from exc

    if not isinstance(payload, dict):
        raise AppError(
            status_code=401,
            error_code="INVALID_TOKEN",
            detail="Malformed authentication token payload.",
        )
    return payload


def _extract_raw_token(
    authorization: str | None,
    x_signer_token: str | None,
) -> str:
    if authorization:
        scheme, _, credentials = authorization.partition(" ")
        if scheme.lower() != "bearer" or not credentials.strip():
            raise AppError(
                status_code=401,
                error_code="INVALID_AUTH_HEADER",
                detail="Authorization header must use Bearer scheme.",
            )
        return credentials.strip()

    if x_signer_token and x_signer_token.strip():
        return x_signer_token.strip()

    raise AppError(
        status_code=401,
        error_code="AUTHENTICATION_REQUIRED",
        detail="Missing Authorization Bearer token.",
    )


def get_current_principal(
    authorization: str | None = Header(default=None),
    x_signer_token: str | None = Header(default=None, alias="X-Signer-Token"),
    conn=Depends(get_db_conn),
) -> AuthPrincipal:
    """Resolve either a User JWT or a Guest Signer Scoped Token against PostgreSQL."""
    raw_token = _extract_raw_token(authorization, x_signer_token)
    payload = decode_bearer_token(raw_token)
    token_type = str(payload.get("token_type") or "user").strip().lower()

    if token_type == "guest_signer" or payload.get("scope") == "SIGN_PARTY":
        token_scope = payload.get("scope")
        if token_scope is not None and token_scope != "SIGN_PARTY":
            raise AppError(
                status_code=401,
                error_code="INVALID_TOKEN_SCOPE",
                detail="Invalid scope for scoped signing token.",
            )

        contract_id = _parse_uuid(payload.get("contract_id"), field_name="contract_id")
        party_id = _parse_uuid(payload.get("party_id"), field_name="party_id")

        party = conn.execute(
            """
            SELECT id, contract_id, user_id, role, signer_name, signer_email
            FROM contract_parties
            WHERE id = %s AND contract_id = %s
            """,
            (party_id, contract_id),
        ).fetchone()
        if not party:
            raise AppError(
                status_code=401,
                error_code="INVALID_SIGNER_TOKEN",
                detail="Guest signer token is not associated with an active contract party.",
            )

        token_role = payload.get("role")
        if token_role and str(token_role).upper() != str(party["role"]).upper():
            raise AppError(
                status_code=401,
                error_code="INVALID_SIGNER_TOKEN",
                detail="Scoped signing token role does not match contract party.",
            )

        return AuthPrincipal(
            principal_type="guest_signer",
            user_id=party["user_id"],
            email=party["signer_email"],
            full_name=party["signer_name"],
            party_id=party["id"],
            scoped_contract_id=party["contract_id"],
            role=party["role"],
            scope="SIGN_PARTY",
        )

    if token_type != "user":
        raise AppError(
            status_code=401,
            error_code="INVALID_TOKEN_TYPE",
            detail="Unsupported token type.",
        )

    user_id = _parse_uuid(payload.get("sub"), field_name="sub")
    user = conn.execute(
        """
        SELECT id, email, full_name, is_active
        FROM users
        WHERE id = %s
        """,
        (user_id,),
    ).fetchone()
    if not user or not user["is_active"]:
        raise AppError(
            status_code=401,
            error_code="USER_UNAUTHORIZED",
            detail="User account not found or inactive.",
        )

    return AuthPrincipal(
        principal_type="user",
        user_id=user["id"],
        email=user["email"],
        full_name=user["full_name"],
    )


def require_user(
    principal: AuthPrincipal = Depends(get_current_principal),
) -> AuthPrincipal:
    """Ensure the caller is an authenticated platform user (not a guest signer)."""
    if not principal.is_user:
        raise AppError(
            status_code=403,
            error_code="USER_TOKEN_REQUIRED",
            detail="This endpoint requires a registered user account.",
        )
    return principal


def _require_contract_access(
    conn,
    contract_id: UUID,
    principal: AuthPrincipal,
    *,
    require_owner: bool = False,
    allow_guest: bool = True,
) -> dict[str, Any]:
    """Verify contract existence and caller authorization to prevent IDOR.

    Rules:
    - Guest signer tokens are strictly scoped to `scoped_contract_id == contract_id`
      and are denied whenever `require_owner=True` or `allow_guest=False`.
    - User tokens are allowed if they created the contract (`created_by == user_id`),
      or (when `require_owner=False`) if they appear in `contract_parties` by
      `user_id` or case-insensitive `signer_email`.
    """
    contract = conn.execute(
        """
        SELECT *
        FROM contracts
        WHERE id = %s
        """,
        (contract_id,),
    ).fetchone()
    if not contract:
        raise AppError(
            status_code=404,
            error_code="CONTRACT_NOT_FOUND",
            detail="Contract not found.",
        )

    if principal.is_guest_signer:
        if require_owner or not allow_guest:
            raise AppError(
                status_code=403,
                error_code="FORBIDDEN",
                detail="Guest signer token does not have permission for this action.",
            )
        if principal.scoped_contract_id != contract_id:
            raise AppError(
                status_code=403,
                error_code="FORBIDDEN",
                detail="Access to this contract is denied.",
            )
        return contract

    if contract["created_by"] == principal.user_id:
        return contract

    if require_owner:
        raise AppError(
            status_code=403,
            error_code="FORBIDDEN",
            detail="Only the contract owner can perform this action.",
        )

    party = conn.execute(
        """
        SELECT id
        FROM contract_parties
        WHERE contract_id = %s
          AND (
              user_id = %s
              OR (%s IS NOT NULL AND lower(signer_email) = lower(%s))
          )
        LIMIT 1
        """,
        (contract_id, principal.user_id, principal.email, principal.email),
    ).fetchone()

    if not party:
        raise AppError(
            status_code=403,
            error_code="FORBIDDEN",
            detail="You do not have access to this contract.",
        )

    return contract


def extract_client_ip(request: Request) -> str | None:
    """Extract client IP safely (respecting proxy headers from Render/Uvicorn)."""
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        first_ip = forwarded_for.split(",")[0].strip()
        if first_ip:
            return first_ip
    if request.client and request.client.host:
        return request.client.host
    return None


def extract_user_agent(request: Request) -> str | None:
    ua = request.headers.get("user-agent")
    return ua[:500] if ua else None
