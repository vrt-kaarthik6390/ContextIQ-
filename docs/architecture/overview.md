# ContextIQ System Architecture Overview

ContextIQ connects heterogeneous enterprise data stores and metadata catalogs into a single governance-enforced, evidence-grounded intelligence layer.

```mermaid
flowchart LR
  User["User Browser<br/>Next.js App Router + React Flow + TanStack"] -->|httpOnly Cookie + SSE| Proxy["Reverse Proxy / Next.js BFF"]
  Proxy -->|JWT + X-Request-ID| API["FastAPI Backend"]
  API --> Auth["RBAC & PII Policy Engine<br/>(Permissions + Append-Only Audit Log)"]
  API --> Graph["LangGraph Agent Workflow"]
  Graph --> Hybrid["Hybrid RAG<br/>ChromaDB Vectors + CECG Graph RRF"]
  Graph --> Gov["Governance Layer<br/>Confidence + Conflicts + Provenance"]
  Graph --> SQL["SQLGlot AST Dialect Validator<br/>& Safe Read-Only Runner"]
  Sync["CECG Sync Pipeline"] --> DBAdapters["DB Adapters<br/>PostgreSQL / MySQL"]
  Sync --> MetaAdapters["Metadata Adapters<br/>OpenMetadata / DataHub / LocalRegistry<br/>(Native + MCP Fallback)"]
  Sync --> CECG[("PostgreSQL CECG<br/>cg_entities / cg_relationships")]
  Graph --> LLM["Provider-Agnostic LLM Layer<br/>(Gemini / OpenAI-Compatible + Rate Limiter)"]
```

## Architecture & Subsystem Guides
- [Frozen Architecture Decisions](../decisions/ADR-0001-frozen-architecture.md)
- [Gemini Default LLM & Quotas](../decisions/ADR-0002-default-llm-gemini.md)
- [PostgreSQL CECG Before Neo4j](../decisions/ADR-0003-postgresql-cecg-over-neo4j.md)
- [MCP Transport with Native Fallback](../decisions/ADR-0004-mcp-with-native-fallback.md)
- [Deterministic Confidence Scoring](../decisions/ADR-0005-deterministic-confidence.md)
- [Database Adapter Framework & Demo ERD](database-adapters.md)
- [Metadata Adapter Framework](metadata-adapters.md)
- [MCP Integration Architecture](mcp.md)
- [Canonical Enterprise Context Graph (CECG)](context-graph.md)
- [Business Semantics & Governance](governance.md)
- [Hybrid RAG & LLM Layer](rag.md)
- [LangGraph Enterprise Intelligence Agent](agent.md)
- [Intelligent SQL Engine](sql-engine.md)
- [Deterministic Confidence & Provenance](confidence.md)
- [Security Architecture, RBAC & PII Governance](security.md)
- [Security Verification, Fuzzing & Audit Report](security-audit.md)
