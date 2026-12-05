"""Hybrid and baseline retrieval endpoint (`POST /api/v1/retrieve`) with RBAC filtering."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.rag.baseline import VectorOnlyBaselineRetriever
from app.rag.retrieval.hybrid import HybridRetriever
from app.rag.schemas import RetrievedContext, RetrieveRequest
from app.security.auth import AuthenticatedUser, require_roles
from app.security.permissions import extract_table_fqn, resolve_table_access_for_candidates

router = APIRouter(tags=["retrieval"])


@router.post("/retrieve", response_model=RetrievedContext)
async def retrieve_context(
    payload: RetrieveRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> RetrievedContext:
    """Run hybrid or vector-only retrieval filtered by the caller's access rules."""
    if payload.mode == "vector_only":
        baseline: VectorOnlyBaselineRetriever | None = getattr(
            request.app.state, "baseline_retriever", None
        )
        if baseline is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Baseline retriever is not initialized",
            )
        ctx = await baseline.retrieve(payload.query, top_k=payload.top_k)
    else:
        hybrid: HybridRetriever | None = getattr(request.app.state, "hybrid_retriever", None)
        if hybrid is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Hybrid retriever is not initialized",
            )
        ctx = await hybrid.retrieve(session, payload.query, top_k=payload.top_k)

    if user.role == "admin":
        return ctx

    candidates: list[str] = [g.title for g in ctx.graph_evidence if "." in g.title]
    for d in ctx.document_evidence:
        for ent in getattr(d, "matched_entities", []) or []:
            if "." in str(ent):
                candidates.append(str(ent))

    access = await resolve_table_access_for_candidates(
        session,
        username=user.username,
        role=user.role,
        candidate_names=candidates,
        settings=request.app.state.settings,
    )
    denied = set(access.denied_tables)
    if not denied:
        return ctx

    filtered_graph = [
        g
        for g in ctx.graph_evidence
        if (extract_table_fqn(g.title, is_column=(g.source_type == "column")) or "") not in denied
    ]
    filtered_docs = [
        d
        for d in ctx.document_evidence
        if not any(dt in f"{d.title} {d.section_path or ''} {d.content}".lower() for dt in denied)
    ]
    return ctx.model_copy(
        update={
            "graph_evidence": filtered_graph,
            "document_evidence": filtered_docs,
        }
    )
