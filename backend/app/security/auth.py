"""Authentication providers (OIDC JWKS + local dev login) and FastAPI RBAC dependencies."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.observability.audit import record_audit_event
from app.security.models import AppUser, UserRole, UserSourceAccess

_PASSWORD_HASHER = PasswordHasher()
_BEARER_SCHEME = HTTPBearer(auto_error=False)
_DEV_ISSUER = "contextiq-dev"


class AuthError(Exception):
    """Raised when token verification or credential authentication fails."""

    def __init__(self, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class AuthenticatedUser(BaseModel):
    """Canonical caller identity resolved by the active AuthProvider."""

    user_id: str
    username: str
    role: UserRole
    auth_method: Literal["dev_jwt", "oidc"]
    raw_token: str | None = None
    break_glass_pii: bool = False
    claims: dict[str, Any] = Field(default_factory=dict)

    def to_user_context(self) -> dict[str, Any]:
        """Serialize identity safely for LangGraph `user_context` propagation."""
        return {
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "auth_method": self.auth_method,
            "break_glass_pii": self.break_glass_pii,
            # Propagate token reference cleanly for providers supporting token passthrough
            "user_token": self.raw_token,
        }


class AuthProvider(ABC):
    """Pluggable authentication backend interface."""

    @abstractmethod
    async def authenticate(self, token: str) -> AuthenticatedUser:
        """Validate a raw Bearer token and return AuthenticatedUser or raise AuthError."""


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password with Argon2id."""
    return _PASSWORD_HASHER.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify plaintext password against stored Argon2 hash."""
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, plain_password))
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def _extract_role_from_claims(claims: dict[str, Any], role_claim_path: str) -> UserRole:
    """Resolve `admin | analyst | viewer` from nested OIDC or flat JWT claims."""
    cur: Any = claims
    for part in role_claim_path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            cur = None
            break
    candidates: list[str] = []
    if isinstance(cur, list):
        candidates.extend(str(x).lower() for x in cur)
    elif isinstance(cur, str):
        candidates.append(cur.lower())
    if "role" in claims and isinstance(claims["role"], str):
        candidates.append(claims["role"].lower())
    if "roles" in claims and isinstance(claims["roles"], list):
        candidates.extend(str(x).lower() for x in claims["roles"])

    for r in ("admin", "analyst", "viewer"):
        if r in candidates:
            return r
    return "viewer"


class DevLocalAuthProvider(AuthProvider):
    """Local HS256 JWT issuer & verifier backed by the Postgres `users` table (dev/test)."""

    def __init__(self, *, secret_key: str, audience: str, expire_minutes: int = 30) -> None:
        if not secret_key:
            raise ValueError("AUTH_JWT_SECRET must be set for DevLocalAuthProvider.")
        self._secret = secret_key
        self._audience = audience
        self._expire_seconds = max(60, expire_minutes * 60)

    def issue_token(
        self,
        *,
        user_id: str,
        username: str,
        role: UserRole,
        expire_seconds: int | None = None,
    ) -> tuple[str, int]:
        """Issue a short-lived signed HS256 JWT for local dev or test usage."""
        now = int(time.time())
        ttl = expire_seconds if expire_seconds is not None else self._expire_seconds
        payload = {
            "sub": user_id,
            "username": username,
            "preferred_username": username,
            "role": role,
            "iss": _DEV_ISSUER,
            "aud": self._audience,
            "iat": now,
            "exp": now + ttl,
        }
        token = jwt.encode(payload, self._secret, algorithm="HS256")
        return token, ttl

    async def authenticate(self, token: str) -> AuthenticatedUser:
        """Validate HS256 token signature, expiry, issuer, and audience."""
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=self._audience,
                issuer=_DEV_ISSUER,
                options={"require": ["sub", "exp", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("Token has expired.") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthError("Token audience is invalid.") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthError("Token issuer is invalid.") from exc
        except jwt.PyJWTError as exc:
            raise AuthError(f"Invalid bearer token: {exc}") from exc

        username = str(claims.get("username") or claims.get("preferred_username") or claims["sub"])
        role = _extract_role_from_claims(claims, "role")
        return AuthenticatedUser(
            user_id=str(claims["sub"]),
            username=username,
            role=role,
            auth_method="dev_jwt",
            raw_token=token,
            claims=claims,
        )


class OIDCAuthProvider(AuthProvider):
    """OIDC Resource Server JWT validator using remote JWKS or injected public keys."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_url: str = "",
        role_claim: str = "realm_access.roles",
        static_public_keys: list[Any] | None = None,
    ) -> None:
        self._issuer = issuer.rstrip("/")
        self._audience = audience
        self._role_claim = role_claim
        self._static_keys = static_public_keys
        self._jwk_client = (
            jwt.PyJWKClient(jwks_url) if jwks_url and not static_public_keys else None
        )

    async def authenticate(self, token: str) -> AuthenticatedUser:
        """Validate asymmetric OIDC JWT via JWKS + strict issuer/audience/exp checks."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthError(f"Malformed JWT header: {exc}") from exc

        alg = str(header.get("alg") or "")
        if alg.lower() == "none" or alg.startswith("HS"):
            raise AuthError(f"Unsupported OIDC JWT algorithm '{alg}'.")

        signing_key: Any = None
        if self._static_keys:
            signing_key = self._static_keys[0]
        elif self._jwk_client is not None:
            try:
                signing_key = self._jwk_client.get_signing_key_from_jwt(token).key
            except Exception as exc:
                raise AuthError(f"Unable to resolve OIDC signing key: {exc}") from exc
        else:
            raise AuthError("OIDC signing keys / JWKS endpoint not configured.")

        try:
            claims = jwt.decode(
                token,
                signing_key,
                algorithms=["RS256", "RS384", "RS512", "ES256", "ES384"],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["sub", "exp", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("OIDC token has expired.") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthError("OIDC token audience mismatch.") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthError("OIDC token issuer mismatch.") from exc
        except jwt.PyJWTError as exc:
            raise AuthError(f"Invalid OIDC token: {exc}") from exc

        username = str(claims.get("preferred_username") or claims.get("email") or claims["sub"])
        role = _extract_role_from_claims(claims, self._role_claim)
        return AuthenticatedUser(
            user_id=str(claims["sub"]),
            username=username,
            role=role,
            auth_method="oidc",
            raw_token=token,
            claims=claims,
        )


class CompositeAuthProvider(AuthProvider):
    """Routes incoming tokens to OIDC (when enabled & asymmetric) or DevLocalAuthProvider."""

    def __init__(
        self,
        *,
        dev_provider: DevLocalAuthProvider | None,
        oidc_provider: OIDCAuthProvider | None,
    ) -> None:
        self.dev_provider = dev_provider
        self.oidc_provider = oidc_provider

    async def authenticate(self, token: str) -> AuthenticatedUser:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthError(f"Malformed bearer token: {exc}") from exc

        alg = str(header.get("alg") or "")
        if alg.startswith(("RS", "ES")):
            if self.oidc_provider is None:
                raise AuthError("OIDC authentication is not enabled on this server.")
            return await self.oidc_provider.authenticate(token)
        if alg == "HS256" and self.dev_provider is not None:
            return await self.dev_provider.authenticate(token)
        raise AuthError("Invalid or unsupported token signing algorithm.")


def build_auth_provider(settings: Settings, *, jwt_secret: str) -> CompositeAuthProvider:
    """Construct CompositeAuthProvider from settings cleanly."""
    dev_provider: DevLocalAuthProvider | None = None
    if settings.APP_ENV in ("development", "test"):
        dev_provider = DevLocalAuthProvider(
            secret_key=jwt_secret,
            audience=settings.AUTH_OIDC_AUDIENCE,
            expire_minutes=settings.AUTH_JWT_ACCESS_EXPIRE_MINUTES,
        )

    oidc_provider: OIDCAuthProvider | None = None
    if settings.AUTH_OIDC_ENABLED and settings.AUTH_OIDC_ISSUER:
        oidc_provider = OIDCAuthProvider(
            issuer=settings.AUTH_OIDC_ISSUER,
            audience=settings.AUTH_OIDC_AUDIENCE,
            jwks_url=settings.AUTH_OIDC_JWKS_URL,
            role_claim=settings.AUTH_OIDC_ROLE_CLAIM,
        )
    return CompositeAuthProvider(dev_provider=dev_provider, oidc_provider=oidc_provider)


async def seed_dev_users_and_access(session: AsyncSession, settings: Settings) -> dict[str, int]:
    """Seed dev-only users (from env passwords, never printed) and default role access rules."""
    created_users = 0
    if settings.APP_ENV in ("development", "test"):
        specs = [
            ("admin", "admin@contextiq.local", settings.DEV_ADMIN_PASSWORD, "admin", True),
            ("analyst", "analyst@contextiq.local", settings.DEV_ANALYST_PASSWORD, "analyst", False),
            ("viewer", "viewer@contextiq.local", settings.DEV_VIEWER_PASSWORD, "viewer", False),
        ]
        for uname, email, raw_pw, role, break_glass in specs:
            if not raw_pw:
                continue
            existing = await session.scalar(select(AppUser).where(AppUser.username == uname))
            if existing is None:
                session.add(
                    AppUser(
                        username=uname,
                        email=email,
                        password_hash=hash_password(raw_pw),
                        role=role,
                        is_active=True,
                        allow_pii_break_glass=break_glass,
                    )
                )
                created_users += 1
            elif not verify_password(raw_pw, existing.password_hash):
                existing.password_hash = hash_password(raw_pw)

    # Seed baseline role-level source access rules idempotently
    existing_rules = list((await session.scalars(select(UserSourceAccess))).all())
    existing_sigs = {
        (r.subject_type, r.subject_value, r.schema_name, r.table_name, r.effect)
        for r in existing_rules
    }
    baseline_rules: list[tuple[str, str, str | None, str | None, str, bool]] = [
        ("role", "admin", "*", "*", "allow", False),
        ("role", "analyst", "analytics", "*", "allow", False),
        ("role", "analyst", "core", "*", "allow", False),
        ("role", "analyst", "raw", "*", "allow", False),
        # Viewers get curated analytics views/facts & public catalog, NOT raw/customers/payments
        ("role", "viewer", "analytics", "*", "allow", False),
        ("role", "viewer", "core", "categories", "allow", False),
        ("role", "viewer", "core", "products", "allow", False),
        ("role", "viewer", "core", "customers", "deny", False),
        ("role", "viewer", "core", "payments", "deny", False),
        ("role", "viewer", "raw", "*", "deny", False),
    ]
    created_rules = 0
    for stype, sval, sname, tname, eff, allow_pii in baseline_rules:
        sig = (stype, sval, sname, tname, eff)
        if sig not in existing_sigs:
            session.add(
                UserSourceAccess(
                    subject_type=stype,
                    subject_value=sval,
                    data_source_id=None,
                    schema_name=sname,
                    table_name=tname,
                    column_name="*",
                    effect=eff,
                    allow_pii=allow_pii,
                )
            )
            created_rules += 1
    await session.commit()
    return {"users_created": created_users, "access_rules_created": created_rules}


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
) -> AuthenticatedUser:
    """FastAPI dependency validating Bearer JWT and respecting break-glass PII header."""
    if credentials is None or not credentials.credentials:
        await record_audit_event(
            request.app.state.db_session_factory,
            actor="anonymous",
            role="anonymous",
            action="permission_denied",
            resource=request.url.path,
            outcome="denied",
            details={"reason": "Missing bearer token"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    provider: AuthProvider = request.app.state.auth_provider
    try:
        user = await provider.authenticate(credentials.credentials)
    except AuthError as exc:
        await record_audit_event(
            request.app.state.db_session_factory,
            actor="anonymous",
            role="anonymous",
            action="permission_denied",
            resource=request.url.path,
            outcome="denied",
            details={"reason": exc.message},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=exc.message,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # Verify DB active flag for local users & break-glass PII authorization
    if user.auth_method == "dev_jwt":
        async with request.app.state.db_session_factory() as sess:
            db_user = await sess.scalar(select(AppUser).where(AppUser.username == user.username))
            if db_user is not None and not db_user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User account is inactive.",
                )
            req_bg = request.headers.get("x-break-glass-pii", "").strip().lower() == "true"
            if req_bg and db_user is not None and db_user.allow_pii_break_glass:
                user = user.model_copy(update={"break_glass_pii": True})
    elif user.role == "admin":
        req_bg = request.headers.get("x-break-glass-pii", "").strip().lower() == "true"
        if req_bg:
            user = user.model_copy(update={"break_glass_pii": True})

    return user


def require_roles(
    *allowed_roles: UserRole,
) -> Callable[[Request, AuthenticatedUser], Awaitable[AuthenticatedUser]]:
    """FastAPI dependency factory enforcing RBAC role membership with audit logging."""
    allowed = set(allowed_roles)

    async def _guard(
        request: Request,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    ) -> AuthenticatedUser:
        if user.role not in allowed:
            await record_audit_event(
                request.app.state.db_session_factory,
                actor=user.username,
                role=user.role,
                action="permission_denied",
                resource=request.url.path,
                outcome="denied",
                details={"required_roles": sorted(allowed)},
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Role '{user.role}' is not authorized for "
                    f"{request.method} {request.url.path}."
                ),
            )
        return user

    return _guard


def get_issue_dev_token_fn(settings: Settings) -> Callable[..., tuple[str, int]]:
    """Utility returning a dev JWT issuer for dev/test callers using configured secret."""
    secret = settings.AUTH_JWT_SECRET
    provider = DevLocalAuthProvider(
        secret_key=secret,
        audience=settings.AUTH_OIDC_AUDIENCE,
        expire_minutes=settings.AUTH_JWT_ACCESS_EXPIRE_MINUTES,
    )
    return provider.issue_token
