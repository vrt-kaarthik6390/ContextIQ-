"""Chat API endpoints supporting grounded Q&A, SSE streaming, RBAC, and rate limits."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.service import ChatAgentService, ChatSessionNotFoundError
from app.agents.state import ChatRequest, ChatResponse, ChatSessionDetail, ChatSessionSummary
from app.db.session import get_db_session
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles

router = APIRouter(prefix="/chat", tags=["chat"])


def _get_chat_service(request: Request) -> ChatAgentService:
    return request.app.state.chat_agent_service


async def _enforce_chat_rate_limit(request: Request, user: AuthenticatedUser) -> None:
    limiter = getattr(request.app.state, "chat_rate_limiter", None)
    if limiter is None:
        return
    allowed, retry_after = await limiter.check(f"chat:{user.username}")
    if not allowed:
        await record_audit_event(
            request.app.state.db_session_factory,
            actor=user.username,
            role=user.role,
            action="rate_limited",
            resource=request.url.path,
            outcome="denied",
            details={"retry_after_seconds": retry_after},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Chat rate limit exceeded; retry after backoff.",
            headers={"Retry-After": str(retry_after)},
        )


def _bind_authenticated_context(payload: ChatRequest, user: AuthenticatedUser) -> ChatRequest:
    """Bind verified identity into user_context, stripping any client-spoofed role/username."""
    safe_ctx = {
        k: v
        for k, v in dict(payload.user_context or {}).items()
        if k not in (
            "username", "role", "user_id", "auth_method", "access_token", "break_glass_pii"
        )
    }
    safe_ctx["username"] = user.username
    safe_ctx["role"] = user.role
    safe_ctx["user_id"] = user.user_id
    safe_ctx["auth_method"] = user.auth_method
    safe_ctx["break_glass_pii"] = bool(user.break_glass_pii and user.role == "admin")
    if user.raw_token:
        safe_ctx["access_token"] = user.raw_token
    return payload.model_copy(update={"user_context": safe_ctx})


@router.post("", response_model=ChatResponse)
async def chat_turn(
    payload: ChatRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> ChatResponse:
    """Execute one LangGraph agent turn over verified evidence & persist conversation."""
    await _enforce_chat_rate_limit(request, user)
    bound_payload = _bind_authenticated_context(payload, user)
    try:
        return await _get_chat_service(request).ask(session, bound_payload)
    except ChatSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/stream")
async def chat_turn_stream(
    payload: ChatRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> StreamingResponse:
    """Stream step-by-step LangGraph node execution progress and final answer over SSE."""
    await _enforce_chat_rate_limit(request, user)
    bound_payload = _bind_authenticated_context(payload, user)
    try:
        if bound_payload.session_id is not None:
            await _get_chat_service(request)._ensure_session(session, bound_payload)
        generator = _get_chat_service(request).stream(session, bound_payload)
    except ChatSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return StreamingResponse(generator, media_type="text/event-stream")


@router.get("/sessions", response_model=list[ChatSessionSummary])
async def list_chat_sessions(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    limit: int = Query(default=50, ge=1, le=200),
) -> list[ChatSessionSummary]:
    """List recent persistent chat sessions."""
    _ = user
    return await _get_chat_service(request).list_sessions(session, limit=limit)


@router.get("/sessions/{session_id}", response_model=ChatSessionDetail)
async def get_chat_session(
    session_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> ChatSessionDetail:
    """Return a chat session header alongside all chronological messages and traces."""
    _ = user
    try:
        return await _get_chat_service(request).get_session_detail(session, session_id)
    except ChatSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
