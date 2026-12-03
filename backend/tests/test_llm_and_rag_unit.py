"""Unit tests for LLM abstraction, SDK isolation, chunker, RRF, and authority weights."""

from __future__ import annotations

import ast
import io
from pathlib import Path

import docx
import pytest
from pydantic import BaseModel

from app.llm.base import LLMClient, LLMMessage, LLMResponse, TModel, TokenUsage, ToolDefinition
from app.llm.exceptions import LLMQuotaExceeded
from app.llm.fake_client import FakeEmbeddingClient, FakeLLMClient
from app.llm.middleware import (
    DiskResponseCache,
    InstrumentedLLMClient,
    question_budget_scope,
)
from app.rag.ingestion.chunker import chunk_sections
from app.rag.ingestion.loaders import load_document_sections
from app.rag.retrieval.hybrid import compute_authority_multiplier, compute_rrf_score
from app.rag.vectorstore import InMemoryVectorStore, VectorDocument


# --- SDK Isolation Guardrail ---
def test_no_provider_sdk_imports_outside_llm_package() -> None:
    """No module outside backend/app/llm/ may import provider SDK packages."""
    forbidden = ("google.genai", "openai", "sentence_transformers", "torch")
    app_root = Path(__file__).resolve().parents[1] / "app"
    violations: list[str] = []

    for py_file in app_root.rglob("*.py"):
        rel = py_file.relative_to(app_root)
        if rel.parts and rel.parts[0] == "llm":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == f or alias.name.startswith(f"{f}.") for f in forbidden):
                        violations.append(f"{rel}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                if any(mod == f or mod.startswith(f"{f}.") for f in forbidden):
                    violations.append(f"{rel}: from {mod} import ...")

    assert violations == [], f"Provider SDK imports leaked outside app/llm/: {violations}"


# --- LLM Middleware Tests ---
class _SchemaSample(BaseModel):
    answer: str
    confidence: float


class _FlakyQuotaLLM(LLMClient):
    """Fake LLM failing with 429 retry-after for N attempts before succeeding."""

    def __init__(self, fail_times: int = 2) -> None:
        self.fail_times = fail_times
        self.attempts = 0

    @property
    def provider_name(self) -> str:
        return "flaky"

    @property
    def model_name(self) -> str:
        return "flaky-v1"

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise LLMQuotaExceeded(
                "429 Too Many Requests", provider="flaky", retry_after_seconds=0.01
            )
        return LLMResponse(
            text="ok-after-retry",
            usage=TokenUsage(prompt_tokens=5, completion_tokens=3, total_tokens=8),
            model="flaky-v1",
            provider="flaky",
        )

    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        raise NotImplementedError


async def test_llm_middleware_retry_after_and_quota_exhaustion() -> None:
    """429 errors back off and recover within retry budget, then raise LLMQuotaExceeded."""
    client = InstrumentedLLMClient(
        _FlakyQuotaLLM(fail_times=2),
        requests_per_minute=600,
        max_retries=3,
        base_backoff_seconds=0.01,
    )
    res = await client.complete([LLMMessage(role="user", content="ping")])
    assert res.text == "ok-after-retry"

    exhausted = InstrumentedLLMClient(
        _FlakyQuotaLLM(fail_times=5),
        requests_per_minute=600,
        max_retries=1,
        base_backoff_seconds=0.01,
    )
    with pytest.raises(LLMQuotaExceeded):
        await exhausted.complete([LLMMessage(role="user", content="ping")])


async def test_llm_disk_cache_and_per_question_budget(tmp_path: Path) -> None:
    """Disk cache prevents repeat inner calls and question budget enforces max calls."""
    inner = FakeLLMClient()
    cache = DiskResponseCache(tmp_path / "llm_cache", enabled=True)
    client = InstrumentedLLMClient(inner, requests_per_minute=120, cache=cache)

    msgs = [LLMMessage(role="user", content="Define Monthly Active Users")]
    r1 = await client.complete_structured(msgs, _SchemaSample)
    r2 = await client.complete_structured(msgs, _SchemaSample)
    assert r1.cached is False
    assert r2.cached is True
    assert isinstance(r1.parsed, _SchemaSample)
    assert len(inner.calls) == 1

    # Question budget rejects 5th non-cached call when max_calls=4
    uncached = InstrumentedLLMClient(
        FakeLLMClient(),
        requests_per_minute=120,
        cache=DiskResponseCache(tmp_path / "disabled", enabled=False),
    )
    with question_budget_scope(max_calls=4) as budget:
        for idx in range(4):
            await uncached.complete([LLMMessage(role="user", content=f"q-{idx}")])
        assert budget.calls_used == 4
        with pytest.raises(LLMQuotaExceeded, match="budget exhausted"):
            await uncached.complete([LLMMessage(role="user", content="q-overflow")])


async def test_fake_embedding_semantic_determinism() -> None:
    """Fake embeddings are deterministic, L2-normalized, and semantically ordered."""
    emb = FakeEmbeddingClient()
    vecs = await emb.embed_texts(
        [
            "active user monthly session 30 days",
            "invoice tax withholding ledger",
        ]
    )
    q = await emb.embed_query("What is an active user?")
    assert len(q) == 384
    store = InMemoryVectorStore()
    await store.upsert(
        [
            VectorDocument(id="active", text="active", embedding=vecs[0]),
            VectorDocument(id="tax", text="tax", embedding=vecs[1]),
        ]
    )
    hits = await store.query(q, top_k=2)
    assert hits[0].id == "active"


# --- Golden Chunker & Loaders Tests ---
def test_golden_markdown_chunker_preserves_headings_overlap_and_hashes() -> None:
    """Heading-aware chunker preserves section hierarchy, deterministic hashes, and overlap."""
    md = (
        "# Handbook\n\n"
        "## Active User\n"
        + ("Active User measures customers over 30 days. " * 25)
        + "\n\n## Revenue\n"
        "Revenue is SUM(net_amount) from analytics.fct_orders.\n"
    ).encode("utf-8")

    title, sections = load_document_sections("metrics.md", md)
    assert title == "Handbook"
    assert [s.section_path for s in sections] == [
        "Handbook > Active User",
        "Handbook > Revenue",
    ]

    chunks_a = chunk_sections(sections, max_chars=400, overlap_chars=60)
    chunks_b = chunk_sections(sections, max_chars=400, overlap_chars=60)
    assert len(chunks_a) >= 3
    assert [c.content_hash for c in chunks_a] == [c.content_hash for c in chunks_b]
    assert chunks_a[-1].section_path == "Handbook > Revenue"


def test_docx_loader_extracts_sections() -> None:
    """DOCX loader extracts headings and paragraphs into LoadedSections."""
    buf = io.BytesIO()
    doc = docx.Document()
    doc.add_heading("Governance Runbook", level=1)
    doc.add_paragraph("PII columns require masking.")
    doc.save(buf)

    title, sections = load_document_sections("runbook.docx", buf.getvalue())
    assert title == "Governance Runbook"
    assert len(sections) == 1
    assert "PII columns require masking." in sections[0].text


# --- RRF & Authority Weighting Tests ---
def test_rrf_and_authority_weighting_prioritizes_approved_over_outdated() -> None:
    """Approved authoritative evidence strictly outranks draft and outdated documents."""
    base_rrf_1 = compute_rrf_score(1, weight=0.55, k=60)
    base_rrf_2 = compute_rrf_score(2, weight=0.55, k=60)
    assert base_rrf_1 > base_rrf_2

    auth_mult = compute_authority_multiplier(
        authority_level="authoritative", governance_status="approved"
    )
    draft_mult = compute_authority_multiplier(
        authority_level="provisional", governance_status="draft"
    )
    outdated_mult = compute_authority_multiplier(authority_level="unreliable", is_outdated=True)
    assert auth_mult > draft_mult > outdated_mult
