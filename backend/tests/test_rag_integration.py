"""Integration tests for ChromaDB ingestion, hybrid vs vector-only retrieval, and live LLM."""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.llm.base import LLMMessage
from app.llm.factory import create_embedding_client, create_llm_client
from app.main import create_app
from tests.auth_helpers import auth_headers


def _is_tcp_reachable(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _resolve_chroma_host_port() -> tuple[str, int]:
    host = os.getenv("CHROMA_HOST", "chromadb")
    port = int(os.getenv("CHROMA_PORT", "8000"))
    if _is_tcp_reachable(host, port):
        return host, port
    if _is_tcp_reachable("localhost", 8001):
        return "localhost", 8001
    pytest.skip("ChromaDB container is not reachable")
    return host, port


@asynccontextmanager
async def _rag_api_client() -> AsyncIterator[tuple[httpx.AsyncClient, object]]:
    settings = get_settings()
    parsed = urlparse(settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://"))
    if not _is_tcp_reachable(parsed.hostname or "localhost", parsed.port or 5432):
        pytest.skip("ContextIQ app PostgreSQL is not reachable")
    chroma_host, chroma_port = _resolve_chroma_host_port()

    test_settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=settings.DATABASE_URL,
        CHROMA_HOST=chroma_host,
        CHROMA_PORT=chroma_port,
        CHROMA_COLLECTION=f"test_rag_{uuid.uuid4().hex[:8]}",
    )
    app = create_app(settings=test_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=auth_headers(app)
        ) as client:
            yield client, app


@pytest.mark.integration
async def test_ingest_demo_docs_chromadb_and_hybrid_vs_vector_only(tmp_path: Path) -> None:
    """Ingest demo docs into real ChromaDB, verify idempotency and Active User hybrid ranking."""
    import shutil
    import sys

    if "/" not in sys.path and Path("/infrastructure").is_dir():
        sys.path.insert(0, "/")

    from infrastructure.scripts.seed_semantics import seed_all

    src_docs = Path("/docs-demo")
    if not src_docs.is_dir():
        src_docs = Path(__file__).resolve().parents[2] / "docs-demo"
    if not src_docs.is_dir():
        pytest.skip("docs-demo directory not found")

    isolated_docs = tmp_path / "docs-demo-test"
    shutil.copytree(src_docs, isolated_docs)

    async with _rag_api_client() as (client, app):
        # Ensure Phase 5 semantics (Active User approved vs draft + conflicts) exist
        async with app.state.db_session_factory() as sess:
            await seed_all(sess)

        created_doc_ids: list[str] = []
        try:
            # Ingest all 6 demo documents against real ChromaDB (fake embeddings in APP_ENV='test')
            async with app.state.db_session_factory() as sess:
                results = await app.state.document_ingestion_service.ingest_directory(
                    sess, str(isolated_docs)
                )
                assert len(results) == 6
                assert all(r.chunks_created >= 1 for r in results)
                created_doc_ids = [str(r.document.id) for r in results]

                # Second ingest skips unchanged files cleanly (0 new embeddings)
                repeat = await app.state.document_ingestion_service.ingest_directory(
                    sess, str(isolated_docs)
                )
                assert all(r.skipped_unchanged is True for r in repeat)
                assert sum(r.embeddings_computed for r in repeat) == 0

            # Hybrid retrieval on "What is an active user?"
            hybrid_res = await client.post(
                "/api/v1/retrieve",
                json={"query": "What is an active user?", "top_k": 6, "mode": "hybrid"},
            )
            assert hybrid_res.status_code == 200
            hybrid = hybrid_res.json()
            assert hybrid["mode"] == "hybrid"
            assert len(hybrid["graph_evidence"]) >= 1
            assert len(hybrid["document_evidence"]) >= 1

            # First graph item MUST be the approved Active User definition
            first_graph = hybrid["graph_evidence"][0]
            assert first_graph["authority_level"] == "authoritative"
            assert first_graph["governance_status"] == "approved"
            assert "active user" in first_graph["title"].lower()
            assert first_graph["provenance"]["provider"]

            # Conflicting/outdated context is surfaced in warnings
            joined_warnings = " ".join(hybrid["warnings"]).lower()
            assert "competing" in joined_warnings or "outdated" in joined_warnings

            # Every evidence item carries attribution
            for item in hybrid["graph_evidence"] + hybrid["document_evidence"]:
                assert item["source_type"]
                assert item["source_id"]
                assert item["title"]
                assert item["provenance"]["provider"]

            # Vector-only baseline returns chunks without graph evidence or governance warnings
            vec_res = await client.post(
                "/api/v1/retrieve",
                json={"query": "What is an active user?", "top_k": 4, "mode": "vector_only"},
            )
            assert vec_res.status_code == 200
            vec_body = vec_res.json()
            assert vec_body["mode"] == "vector_only"
            assert vec_body["graph_evidence"] == []
            assert vec_body["warnings"] == []
            assert len(vec_body["document_evidence"]) >= 1
        finally:
            async with app.state.db_session_factory() as sess:
                for did in created_doc_ids:
                    await app.state.document_ingestion_service.delete_document(sess, uuid.UUID(did))


@pytest.mark.integration
async def test_documents_upload_list_reindex_and_delete_api() -> None:
    """Exercise POST /documents upload, GET /documents, POST /reindex, and DELETE /documents."""
    suffix = uuid.uuid4().hex[:6]
    async with _rag_api_client() as (client, _app):
        up = await client.post(
            "/api/v1/documents",
            files={
                "file": (
                    f"notes_{suffix}.md",
                    b"# Runbook Notes\n\nMonthly Active Users tracks distinct active accounts.\n",
                    "text/markdown",
                )
            },
        )
        assert up.status_code == 201
        doc_id = up.json()["document"]["id"]
        assert up.json()["chunks_created"] >= 1

        try:
            listed = await client.get("/api/v1/documents")
            assert listed.status_code == 200
            assert any(d["id"] == doc_id for d in listed.json())

            reidx = await client.post("/api/v1/documents/reindex")
            assert reidx.status_code == 200
            assert reidx.json()["documents_processed"] >= 1
            assert reidx.json()["cache_hits"] >= 1
        finally:
            deleted = await client.delete(f"/api/v1/documents/{doc_id}")
            assert deleted.status_code == 204


@pytest.mark.slow
@pytest.mark.integration
async def test_local_sentence_transformer_cpu_embeddings() -> None:
    """Verify real local CPU sentence-transformers model produces normalized 384-d vectors."""
    settings = Settings(_env_file=None, APP_ENV="development", EMBEDDING_PROVIDER="local")
    emb = create_embedding_client(settings)
    try:
        vec = await emb.embed_query("Monthly Active Users definition")
        assert len(vec) == 384
        assert any(abs(v) > 0.01 for v in vec)
    finally:
        await emb.close()


class _GeminiPingSchema(BaseModel):
    topic: str
    ok: bool


@pytest.mark.live_llm
async def test_live_gemini_structured_output_optional() -> None:
    """Optional live Gemini structured completion check (run with RUN_LIVE_LLM=1)."""
    if os.getenv("RUN_LIVE_LLM") != "1":
        pytest.skip("Set RUN_LIVE_LLM=1 to execute live Gemini API test")
    settings = get_settings()
    if not settings.GEMINI_API_KEY:
        pytest.skip("GEMINI_API_KEY unset")

    client = create_llm_client(settings)
    try:
        resp = await client.complete_structured(
            [LLMMessage(role="user", content="Reply with topic='contextiq' and ok=true.")],
            _GeminiPingSchema,
        )
        assert isinstance(resp.parsed, _GeminiPingSchema)
        assert resp.usage.total_tokens > 0
    finally:
        await client.close()
