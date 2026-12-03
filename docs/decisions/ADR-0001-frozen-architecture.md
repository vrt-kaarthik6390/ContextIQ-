# ADR-0001: Frozen Architecture Decisions

- **Status:** Accepted (Phase 0; LLM decision amended in ADR-0002)
- **Date:** 2026-11-30

## Context
ContextIQ is a Universal Context-Aware Enterprise Intelligence Platform: database-agnostic, metadata-agnostic, and MCP-enabled. Users ask business questions in chat, and the system answers with verifiable evidence (sources, owner, lineage, SQL, confidence, warnings) rather than guessing.

## Decisions
1. **Backend Stack:** Python 3.12 + FastAPI + Pydantic v2 + `pydantic-settings` for configuration.
2. **Frontend Stack:** Next.js (App Router) + React + TypeScript (strict) + Tailwind CSS. Lineage visualization in later phases will use React Flow.
3. **Agent Orchestration & LLM:** LangGraph (stateful, conditional graph). Default LLM: Google Gemini API (free tier) behind ContextIQ's provider-agnostic abstraction layer in `backend/app/llm/`, with local `sentence-transformers` embeddings by default (free, offline) and configuration-driven `openai_compatible` support for OpenAI, xAI Grok, Groq, OpenRouter, and Ollama (see [ADR-0002](ADR-0002-default-llm-gemini.md)). No provider SDK may be imported outside `backend/app/llm/`.
4. **Database Abstraction:** Adapter pattern with explicit capabilities declaration per adapter—SQLAlchemy (async) for relational databases, vendor SDKs for warehouses, and native SDKs for NoSQL. SQL generation and validation use SQLGlot in the connected database's dialect.
5. **Metadata & Transport:** Provider adapter pattern supporting DataHub, OpenMetadata, Microsoft Purview, Collibra, or a local ContextIQ registry when no external catalog is present. MCP is supported as a transport alongside native API fallbacks.
6. **Canonical Enterprise Context Graph (CECG):** Stored in PostgreSQL using relational tables and recursive queries (no Neo4j).
7. **Vector Store:** ChromaDB (introduced in its designated phase).
8. **Deployment & Environment:** Docker Compose v2 (`docker compose`) on WSL2 Ubuntu 24.04 with explicit memory limits on every container; heavy optional services (e.g., OpenMetadata) live in separate compose files.
9. **Security & Trust Boundaries:** Read-only database access, `SELECT`-only SQL, query timeouts and row limits, no unnecessary raw data sent to the LLM, evidence-computed confidence scores, and mandatory abstention when evidence is insufficient.
