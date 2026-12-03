"""FastAPI endpoints for multi-turn LangGraph chat, SSE streaming, and session history."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.service import ChatAgentService, ChatSessionNotFoundError
from app.agents.state import ChatRequest, ChatResponse, ChatSessionDetail, ChatSessionSummary
from app.db.session import get_db_session

router = APIRouter(prefix="/chat", tags=["chat"])


def _get_chat_service(request: Request) -> ChatAgentService:
    svc = getattr(request.app.state, "chat_agent_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chat agent service is not initialized",
        )
    return svc


@router.post("", response_model=ChatResponse)
async def chat_turn(
    payload: ChatRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChatResponse:
    """Run a non-streaming LangGraph intelligence turn and persist session history."""
    svc = _get_chat_service(request)
    try:
        return await svc.ask(session, payload)
    except ChatSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/stream")
async def chat_turn_stream(
    payload: ChatRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StreamingResponse:
    """Stream per-node progress events and final response via Server-Sent Events (SSE)."""
    svc = _get_chat_service(request)
    if payload.session_id is not None:
        try:
            await svc.get_session_detail(session, payload.session_id)
        except ChatSessionNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return StreamingResponse(
        svc.stream(session, payload),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions", response_model=list[ChatSessionSummary])
async def list_chat_sessions(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: int = Query(default=50, ge=1, le=200),
) -> list[ChatSessionSummary]:
    """List recent chat sessions."""
    return await _get_chat_service(request).list_sessions(session, limit=limit)


@router.get("/sessions/{session_id}", response_model=ChatSessionDetail)
async def get_chat_session(
    session_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChatSessionDetail:
    """Retrieve full persisted chat history and traces for a session."""
    try:
        return await _get_chat_service(request).get_session_detail(session, session_id)
    except ChatSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
