"""Authentication endpoints: local dev login (APP_ENV=development only) and /auth/me."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.observability.audit import record_audit_event
from app.security.auth import (
    AuthenticatedUser,
    DevLocalAuthProvider,
    get_current_user,
    verify_password,
)
from app.security.models import AppUser

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    """Credentials payload for local development login."""

    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=256)


class TokenResponse(BaseModel):
    """Bearer access token response for local dev login."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    username: str
    role: str


class CurrentUserResponse(BaseModel):
    """Authenticated caller identity summary."""

    user_id: str
    username: str
    role: str
    auth_method: str
    break_glass_pii: bool


@router.post("/login", response_model=TokenResponse, summary="Local development login")
async def dev_login(
    request: Request,
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TokenResponse:
    """Issue a short-lived dev JWT; disabled outside `APP_ENV=development`."""
    settings = request.app.state.settings
    if settings.APP_ENV != "development":
        await record_audit_event(
            request.app.state.db_session_factory,
            actor=payload.username,
            role="unknown",
            action="login",
            resource="/api/v1/auth/login",
            outcome="denied",
            details={"reason": f"Dev login disabled in APP_ENV={settings.APP_ENV}"},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Local dev login is disabled outside APP_ENV=development.",
        )

    dev_provider: DevLocalAuthProvider | None = getattr(
        request.app.state.auth_provider, "dev_provider", None
    )
    if dev_provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Local dev auth provider not configured.",
        )

    user = await session.scalar(select(AppUser).where(AppUser.username == payload.username))
    if (
        user is None
        or not user.is_active
        or not verify_password(payload.password, user.password_hash)
    ):
        await record_audit_event(
            request.app.state.db_session_factory,
            actor=payload.username,
            role="unknown",
            action="login",
            resource="/api/v1/auth/login",
            outcome="denied",
            details={"reason": "Invalid username or password"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )

    token, ttl = dev_provider.issue_token(
        user_id=str(user.id),
        username=user.username,
        role=user.role,  # type: ignore[arg-type]
    )
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="login",
        resource="/api/v1/auth/login",
        outcome="success",
        details={"auth_method": "dev_jwt"},
    )
    return TokenResponse(
        access_token=token,
        expires_in=ttl,
        username=user.username,
        role=user.role,
    )


@router.get("/me", response_model=CurrentUserResponse, summary="Inspect current caller identity")
async def auth_me(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> CurrentUserResponse:
    """Return authenticated username, role, auth provider, and break-glass status."""
    return CurrentUserResponse(
        user_id=user.user_id,
        username=user.username,
        role=user.role,
        auth_method=user.auth_method,
        break_glass_pii=user.break_glass_pii,
    )
