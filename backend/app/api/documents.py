"""FastAPI routes for uploading, listing, deleting, and reindexing RAG documents."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.rag.ingestion.loaders import UnsupportedDocumentFormatError
from app.rag.ingestion.pipeline import DocumentIngestionService
from app.rag.schemas import DocumentIngestResult, DocumentResponse, ReindexResponse
from app.security.auth import AuthenticatedUser, require_roles

router = APIRouter(prefix="/documents", tags=["documents"])


def _get_ingestion(request: Request) -> DocumentIngestionService:
    svc = getattr(request.app.state, "document_ingestion_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document ingestion service is not initialized",
        )
    return svc


@router.post("", response_model=DocumentIngestResult, status_code=status.HTTP_201_CREATED)
async def upload_document(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    file: Annotated[UploadFile, File(...)],
) -> DocumentIngestResult:
    """Upload and ingest a .md, .txt, .pdf, or .docx document."""
    filename = file.filename or "untitled.txt"
    raw = await file.read()
    try:
        return await _get_ingestion(request).ingest_bytes(
            session,
            source_path=f"uploads/{filename}",
            raw_bytes=raw,
        )
    except UnsupportedDocumentFormatError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[DocumentResponse]:
    """List ingested documents."""
    return await _get_ingestion(request).list_documents(session)


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    doc_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> None:
    """Delete an ingested document from PostgreSQL, ChromaDB, and CECG."""
    deleted = await _get_ingestion(request).delete_document(session, doc_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


@router.post("/reindex", response_model=ReindexResponse)
async def reindex_documents(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> ReindexResponse:
    """Re-upsert all stored document chunks into ChromaDB using cached embeddings."""
    return await _get_ingestion(request).reindex_all(session)
