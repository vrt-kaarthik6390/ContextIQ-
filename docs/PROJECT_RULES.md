# ContextIQ: Project Rules

## Product
ContextIQ is a Universal Context-Aware Enterprise Intelligence Platform: database-agnostic, metadata-agnostic, MCP-enabled. Users ask business questions in chat; the system answers with evidence (sources, owner, lineage, SQL, confidence, warnings) instead of guessing. Principle: no mandatory database vendor, no mandatory metadata catalog, one unified intelligence layer.

## Frozen architecture decisions (do not change without asking me)
- Backend: Python 3.12 + FastAPI. Frontend: Next.js (App Router) + React + TypeScript + Tailwind CSS.
- Agent orchestration: LangGraph (stateful, conditional graph, not one giant agent).
- LLM: Google Gemini API (free tier) is the default provider, behind our own provider-agnostic abstraction layer in backend/app/llm/. Embeddings: LOCAL sentence-transformers by default (free, offline). OpenAI, xAI Grok, Groq, OpenRouter and Ollama must work through a generic openai_compatible provider by configuration only. No provider SDK may be imported outside backend/app/llm/.
- Databases: adapter pattern, with a capabilities declaration per adapter. SQLAlchemy for relational, vendor SDKs for warehouses, native SDKs for NoSQL.
- Metadata: provider adapter pattern (DataHub, OpenMetadata, Purview, Collibra, or none with a local ContextIQ registry).
- MCP is one transport, not the foundation of everything: always keep a native API fallback.
- Internal representation: Canonical Enterprise Context Graph (CECG) stored in PostgreSQL (relational tables + recursive queries). Do NOT introduce Neo4j.
- Vector store: ChromaDB. SQL parsing/validation: SQLGlot. Validation/schemas: Pydantic.
- Deployment: Docker Compose (v2 syntax: `docker compose`, never `docker-compose`).
- Lineage visualization (later): React Flow.

## Engineering rules
1. Work phase by phase. Only build what the current phase asks for. Do not create folders/modules for future phases.
2. Every phase must end with: working code, automated tests (pytest for backend), all tests passing, a short docs update, and a git commit.
3. Never hardcode secrets. Use .env (git-ignored) and .env.example. Use pydantic-settings for config.
4. Security from day one: read-only DB access, SELECT-only SQL, timeouts and row limits, never send raw DB records to the LLM unnecessarily, never bypass user permissions, audit logging where relevant.
5. Confidence scores are computed from evidence (quality, freshness, agreement, validation), never invented by the LLM.
6. The system must abstain when evidence is insufficient.
7. Claim support only for integrations that are actually tested.
8. Generate SQL in the connected database's dialect; never assume one SQL dialect.
9. Type hints everywhere in Python, strict TypeScript, async where I/O is involved, small focused modules, clear docstrings.
10. Pin dependency versions. Before adding a dependency, check the current stable version rather than relying on memory.
11. Free-tier quotas are a design constraint: every LLM call goes through a rate limiter with retry/backoff that honors 429 and retry-after, plus an on-disk response cache for development.
12. Per-question LLM call budget (default max 4 calls per user question, configurable via LLM_MAX_CALLS_PER_QUESTION); prefer rule-based logic and deterministic code over LLM calls wherever possible.
13. Free-tier prompts may be used by the provider for training: in development send only synthetic demo data; never secrets, PII or raw database rows.
14. Always check the CURRENT Gemini documentation for model names, limits and structured-output support. Never rely on memory. Model names live in settings, never hardcoded.
15. Wherever an earlier phase prompt mentions OpenAI, OPENAI_API_KEY or live_openai, interpret it as: provider-agnostic LLM layer, GEMINI_API_KEY, and the pytest marker live_llm.

## Environment
- Windows 11 + WSL2 Ubuntu 24.04. All files live under ~/projects/contextiq on the Linux filesystem, never /mnt/c.
- Docker Engine + Docker Compose v2 are installed natively in WSL (no Docker Desktop).
- Machine has 16 GB RAM, about 10 GB available to WSL/Docker. Every container in every compose file must have a memory limit. Heavy services (OpenMetadata) live in a separate compose file and are started only when needed.

## How to work with me
- Run commands yourself in the terminal and verify the results. Show me concise output summaries.
- If something needs me (sudo password, secrets, GUI action, Windows-side setting), stop and give me an exact numbered list of manual steps, then wait.
- At the end of each phase, give me: (a) what was built, (b) how to run it, (c) a testing checklist with exact commands and expected output, (d) any manual steps, (e) any decisions or deviations.
- If a requirement is ambiguous, ask one concise question rather than guessing on anything architectural.
