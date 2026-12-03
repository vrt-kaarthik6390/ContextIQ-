"""Debug/admin hybrid vs vector-only retrieval endpoint (`POST /api/v1/retrieve`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.rag.baseline import VectorOnlyBaselineRetriever
from app.rag.retrieval.hybrid import HybridRetriever
from app.rag.schemas import RetrievedContext, RetrieveRequest

router = APIRouter(tags=["retrieval"])


@router.post("/retrieve", response_model=RetrievedContext)
async def retrieve_context(
    payload: RetrieveRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RetrievedContext:
    """Run hybrid (metadata-first) or vector-only baseline retrieval with attribution."""
    if payload.mode == "vector_only":
        baseline: VectorOnlyBaselineRetriever | None = getattr(
            request.app.state, "baseline_retriever", None
        )
        if baseline is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Baseline retriever is not initialized",
            )
        return await baseline.retrieve(payload.query, top_k=payload.top_k)

    hybrid: HybridRetriever | None = getattr(request.app.state, "hybrid_retriever", None)
    if hybrid is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Hybrid retriever is not initialized",
        )
    return await hybrid.retrieve(session, payload.query, top_k=payload.top_k)
