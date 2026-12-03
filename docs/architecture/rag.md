# Hybrid RAG Engine & Provider-Agnostic LLM Layer

## Overview

Phase 6 introduces two core subsystems:

1. **Provider-Agnostic LLM & Embedding Layer (`backend/app/llm/`)**:
   - **Default LLM:** Google Gemini API (`gemini-3.8-flash` via `LLM_MODEL` in settings) behind
     `LLMClient`, enforcing native JSON schema structured outputs + one Pydantic repair retry.
   - **Generic OpenAI-Compatible Provider:** `OpenAICompatibleLLMClient` driven purely by
     configuration (`LLM_PROVIDER=openai_compatible`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`)
     so OpenAI, xAI Grok, Groq, OpenRouter, and Ollama work without code changes.
   - **Default Embeddings:** Local CPU `sentence-transformers` (`BAAI/bge-small-en-v1.5`, 384-dim,
     free, offline), with optional `GeminiEmbeddingClient` off by default.
   - **Test Doubles:** `FakeLLMClient` and deterministic semantic `FakeEmbeddingClient` power the
     default test suite with zero network/API quota usage.
   - **Quota Middleware (`llm/middleware.py`):** Client-side RPM `SlidingWindowRateLimiter`,
     exponential backoff honoring HTTP `429` / `Retry-After` -> typed `LLMQuotaExceeded`,
     per-question call counter (`LLM_MAX_CALLS_PER_QUESTION=4`), and SHA-256 on-disk dev response
     cache.
   - **Strict SDK Isolation:** No module outside `backend/app/llm/` may import `google.genai`,
     `openai`, `sentence_transformers`, or `torch` (verified automatically by unit tests).

2. **Hybrid RAG Engine (`backend/app/rag/`)**:
   - **Vector Store (`rag/vectorstore.py`):** Abstract `VectorStore` interface backed by
     `ChromaVectorStore` talking to pinned `chromadb/chroma:1.5.9` (`mem_limit: 512m`) over HTTP.
   - **Document Ingestion (`rag/ingestion/`):** Heading-aware `.md`, `.txt`, `.pdf`, `.docx`
     loaders, overlapping chunker, `rag_embedding_cache` deduplication by `(content_hash, model)`,
     PostgreSQL metadata (`documents`, `document_chunks`), and CECG `document` node + `RELATES_TO`
     entity linking.
   - **Metadata-First Hybrid Retrieval (`rag/retrieval/hybrid.py`):** Resolves graph/governance
     entities first, expands context neighbors & conflict warnings, executes ChromaDB vector
     search, boosts chunks linked to resolved entities, and merges/reranks via RRF + authority
     weights.
   - **Vector-Only Baseline (`rag/baseline.py`):** Plain ChromaDB vector retrieval over identical
     chunks and embeddings without graph or governance metadata (reserved for Phase 11 evaluation).

---

## Hybrid Retrieval Pipeline

```mermaid
flowchart TD
    Q["User Query"] --> R1["1. Entity & Synonym Resolution (CECG + Metrics + Glossary)"]
    R1 --> R2["2. Graph Expansion (OWNED_BY, COMPUTED_FROM, DEFINED_BY, Conflicts)"]
    Q --> E["Query Embedding (Local CPU / Fake)"]
    E --> V1["3. ChromaDB Vector Search (top_k * 2 chunks)"]
    R1 -.->|"Entity-linked document boost"| RRF
    R2 --> RRF["4. Reciprocal Rank Fusion + Authority Weighting"]
    V1 --> RRF
    RRF --> OUT["RetrievedContext {graph_evidence[], document_evidence[], scores, warnings}"]
```

---

## Scoring & Authority Formula

Each candidate item at 1-indexed rank $r$ receives a **Reciprocal Rank Fusion** base term:

$$\text{RRF}_{\text{graph}}(r) = \frac{w_g}{k + r}, \qquad \text{RRF}_{\text{vector}}(r) = \frac{w_v}{k + r}$$

Default configurable weights (`backend/app/core/config.py`):
- $w_g = 0.55$ (`RAG_GRAPH_WEIGHT`)
- $w_v = 0.45$ (`RAG_VECTOR_WEIGHT`)
- $k = 60$ (`RAG_RRF_K`)

If a retrieved document chunk belongs to a `CGEntity(type="document")` linked via `RELATES_TO` to
any entity resolved in Stage 1, it receives an additional graph-boost term
$0.5 \cdot w_g / (k + 1)$.

Each item's score is then scaled by a deterministic **authority multiplier**:

| Condition | Multiplier | Effect |
| --- | --- | --- |
| `approved` & `authoritative` | `1.35` | Canonical metrics & glossary definitions rank first |
| `authoritative` (e.g., policy) | `1.15` | Strong preference over ungoverned context |
| `approved` with open conflict | `1.05` | Kept visible, accompanied by explicit conflict warning |
| `provisional` (fresh doc / `draft`) | `0.90` | Standard non-authoritative narrative/draft rank |
| `unreliable` (`deprecated` / `stale` / outdated doc) | `0.50` | Downranked and explicitly flagged in `warnings` |

Every returned evidence item includes non-empty `source_type`, `source_id`, `title`,
`section_path`, `provenance`, and `authority_level`.

---

## How to Add a New Document Loader

1. Open `backend/app/rag/ingestion/loaders.py`.
2. Add the extension and MIME mapping to `SUPPORTED_EXTENSIONS` and `infer_mime_type()`.
3. Implement `_parse_<format>(fallback_title, raw_bytes) -> tuple[str, list[LoadedSection]]`,
   emitting `LoadedSection(title, section_path, page, text)` objects preserving structural headings
   and page numbers where applicable.
4. Dispatch from `load_document_sections()`. Because downstream chunking, embedding caching,
   ChromaDB indexing, and entity linking consume `LoadedSection` directly, no changes to
   `DocumentIngestionService` or `HybridRetriever` are needed.

---

## API Reference

- `POST /api/v1/documents` — Upload `.md`, `.txt`, `.pdf`, or `.docx` (multipart `file`)
- `GET /api/v1/documents` — List ingested documents
- `DELETE /api/v1/documents/{doc_id}` — Remove document from PostgreSQL, ChromaDB, and CECG
- `POST /api/v1/documents/reindex` — Re-upsert chunks into ChromaDB using `rag_embedding_cache`
- `POST /api/v1/retrieve` — Debug/admin retrieval (`mode`: `"hybrid"` or `"vector_only"`)
