"""Persistent chat session orchestration over LangGraph + PostgreSQL tables."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import build_agent_graph, invoke_agent, stream_agent
from app.agents.models import ChatMessage, ChatSession
from app.agents.runtime import AgentRuntime
from app.agents.state import (
    AgentResponse,
    ChatMessageRecord,
    ChatRequest,
    ChatResponse,
    ChatSessionDetail,
    ChatSessionSummary,
    TraceStep,
)
from app.governance.provenance import ResponseProvenance
from app.observability.audit import record_audit_event
from app.security.permissions import extract_user_identity


class ChatSessionNotFoundError(Exception):
    """Raised when a requested chat_session UUID does not exist."""


def _extract_agent_response(final_state: dict[str, Any]) -> AgentResponse:
    """Extract validated AgentResponse, synthesizing a safe error response if absent."""
    raw_resp = final_state.get("response")
    if isinstance(raw_resp, dict) and "answer" in raw_resp and "status" in raw_resp:
        return AgentResponse.model_validate(raw_resp)
    errs = [str(e) for e in (final_state.get("errors") or [])]
    msg = "; ".join(errs) if errs else "Agent finished without producing a response."
    return AgentResponse(
        answer=f"Unable to complete request safely: {msg}",
        status="error",
        confidence=None,
        warnings=errs,
    )


def _merged_user_context(payload: ChatRequest) -> dict[str, Any]:
    ctx = dict(payload.user_context or {})
    if payload.data_source_id is not None and "data_source_id" not in ctx:
        ctx["data_source_id"] = str(payload.data_source_id)
    if payload.dialect and "dialect" not in ctx:
        ctx["dialect"] = payload.dialect
    return ctx


class ChatAgentService:
    """Runs LangGraph turns and persists user + assistant structured messages."""

    def __init__(self, runtime: AgentRuntime, *, checkpointer: Any | None = None) -> None:
        self.runtime = runtime
        self.checkpointer = checkpointer
        self.graph = build_agent_graph(runtime, checkpointer=checkpointer)

    async def _ensure_session(
        self,
        session: AsyncSession,
        payload: ChatRequest,
    ) -> ChatSession:
        if payload.session_id is not None:
            existing = await session.get(ChatSession, payload.session_id)
            if existing is None:
                raise ChatSessionNotFoundError(f"Chat session '{payload.session_id}' not found")
            return existing

        title = payload.question.strip()[:80] or "New Chat"
        chat_sess = ChatSession(title=title, user_context=dict(payload.user_context))
        session.add(chat_sess)
        await session.flush()
        return chat_sess


    async def _persist_provenance_and_audit(
        self,
        session: AsyncSession,
        *,
        chat_sess: ChatSession,
        asst_msg: ChatMessage,
        payload: ChatRequest,
        agent_resp: AgentResponse,
        final_state: dict[str, Any],
        trace_list: list[TraceStep],
    ) -> UUID:
        """Persist response_provenance row and emit audit_log event for this chat turn."""
        try:
            prov_id = UUID(str(agent_resp.response_id)) if agent_resp.response_id else uuid.uuid4()
        except ValueError:
            prov_id = uuid.uuid4()
        agent_resp.response_id = str(prov_id)

        username, role, _ = extract_user_identity(payload.user_context)
        tools_called: list[str] = []
        for step in trace_list:
            for tc in step.tool_calls:
                if tc not in tools_called:
                    tools_called.append(tc)

        provenance_row = ResponseProvenance(
            id=prov_id,
            session_id=chat_sess.id,
            message_id=asst_msg.id,
            actor_username=username,
            actor_role=role,
            question=payload.question,
            status=agent_resp.status,
            confidence=agent_resp.confidence,
            confidence_breakdown=agent_resp.confidence_breakdown,
            evidence_items=[s.model_dump(mode="json") for s in agent_resp.sources],
            claims=[c.model_dump(mode="json") for c in agent_resp.claims],
            tools_called=tools_called,
            sql_attempts=list(final_state.get("sql_attempt_log") or []),
            validation_result=final_state.get("sql_validation") or None,
            data_source_used=final_state.get("selected_data_source") or None,
        )
        session.add(provenance_row)
        await session.commit()

        await record_audit_event(
            self.runtime.session_factory,
            actor=username,
            role=role,
            action="chat",
            resource=f"session:{chat_sess.id}",
            outcome="denied" if final_state.get("permission_denied_reason") else "allowed",
            details={
                "response_id": str(prov_id),
                "intent": final_state.get("intent"),
                "status": agent_resp.status,
                "confidence": agent_resp.confidence,
            },
        )
        return prov_id

    async def ask(self, session: AsyncSession, payload: ChatRequest) -> ChatResponse:
        """Execute a complete non-streaming chat turn and persist both messages."""
        chat_sess = await self._ensure_session(session, payload)
        user_msg = ChatMessage(
            session_id=chat_sess.id,
            role="user",
            content=payload.question,
            structured_response=None,
            trace=[],
        )
        session.add(user_msg)
        await session.flush()

        final_state = await invoke_agent(
            self.graph,
            self.runtime,
            question=payload.question,
            session_id=str(chat_sess.id),
            user_context=_merged_user_context(payload),
        )
        agent_resp = _extract_agent_response(final_state)
        trace_list = [TraceStep.model_validate(t) for t in (final_state.get("trace") or [])]

        if not agent_resp.response_id:
            agent_resp.response_id = str(uuid.uuid4())
        asst_msg = ChatMessage(
            session_id=chat_sess.id,
            role="assistant",
            content=agent_resp.answer,
            structured_response=agent_resp.model_dump(mode="json"),
            trace=[t.model_dump(mode="json") for t in trace_list],
        )
        session.add(asst_msg)
        await session.commit()
        await session.refresh(asst_msg)
        await self._persist_provenance_and_audit(
            session,
            chat_sess=chat_sess,
            asst_msg=asst_msg,
            payload=payload,
            agent_resp=agent_resp,
            final_state=final_state,
            trace_list=trace_list,
        )

        return ChatResponse(
            **agent_resp.model_dump(),
            session_id=chat_sess.id,
            message_id=asst_msg.id,
            intent=final_state.get("intent", "metric_definition"),
            decision=final_state.get("decision", "answer"),
            trace=trace_list,
        )

    async def stream(
        self,
        session: AsyncSession,
        payload: ChatRequest,
    ) -> AsyncIterator[str]:
        """Yield SSE frames (`node_complete`, `final`) while running LangGraph astream."""
        chat_sess = await self._ensure_session(session, payload)
        user_msg = ChatMessage(
            session_id=chat_sess.id,
            role="user",
            content=payload.question,
            structured_response=None,
            trace=[],
        )
        session.add(user_msg)
        await session.commit()

        final_state: dict[str, Any] = {}
        try:
            async for event_name, event_payload in stream_agent(
                self.graph,
                self.runtime,
                question=payload.question,
                session_id=str(chat_sess.id),
                user_context=_merged_user_context(payload),
            ):
                if event_name == "state_complete":
                    final_state = event_payload
                else:
                    yield f"event: {event_name}\ndata: {json.dumps(event_payload)}\n\n"
        except Exception as exc:
            err_resp = AgentResponse(
                answer=f"Agent stream degraded safely after error: {exc}",
                status="error",
                confidence=None,
                warnings=[str(exc)],
            )
            final_state = {
                "intent": "out_of_scope",
                "decision": "abstain",
                "response": err_resp.model_dump(mode="json"),
                "trace": [],
            }

        agent_resp = _extract_agent_response(final_state)
        trace_list = [TraceStep.model_validate(t) for t in (final_state.get("trace") or [])]

        if not agent_resp.response_id:
            agent_resp.response_id = str(uuid.uuid4())
        asst_msg = ChatMessage(
            session_id=chat_sess.id,
            role="assistant",
            content=agent_resp.answer,
            structured_response=agent_resp.model_dump(mode="json"),
            trace=[t.model_dump(mode="json") for t in trace_list],
        )
        session.add(asst_msg)
        await session.commit()
        await session.refresh(asst_msg)
        await self._persist_provenance_and_audit(
            session,
            chat_sess=chat_sess,
            asst_msg=asst_msg,
            payload=payload,
            agent_resp=agent_resp,
            final_state=final_state,
            trace_list=trace_list,
        )

        chat_resp = ChatResponse(
            **agent_resp.model_dump(),
            session_id=chat_sess.id,
            message_id=asst_msg.id,
            intent=final_state.get("intent", "metric_definition"),
            decision=final_state.get("decision", "answer"),
            trace=trace_list,
        )
        yield f"event: final\ndata: {chat_resp.model_dump_json()}\n\n"

    async def list_sessions(
        self, session: AsyncSession, *, limit: int = 50
    ) -> list[ChatSessionSummary]:
        """List recent persisted chat sessions."""
        rows = (
            await session.scalars(
                select(ChatSession).order_by(desc(ChatSession.updated_at)).limit(limit)
            )
        ).all()
        return [
            ChatSessionSummary(
                id=r.id,
                title=r.title,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in rows
        ]

    async def get_session_detail(
        self, session: AsyncSession, session_id: UUID
    ) -> ChatSessionDetail:
        """Retrieve session metadata and chronological messages."""
        row = await session.get(ChatSession, session_id)
        if row is None:
            raise ChatSessionNotFoundError(f"Chat session '{session_id}' not found")
        msgs = (
            await session.scalars(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id)
                .order_by(ChatMessage.created_at)
            )
        ).all()
        return ChatSessionDetail(
            id=row.id,
            title=row.title,
            created_at=row.created_at,
            updated_at=row.updated_at,
            messages=[
                ChatMessageRecord(
                    id=m.id,
                    session_id=m.session_id,
                    role=m.role,  # type: ignore[arg-type]
                    content=m.content,
                    structured_response=m.structured_response,
                    trace=m.trace,
                    created_at=m.created_at,
                )
                for m in msgs
            ],
        )
