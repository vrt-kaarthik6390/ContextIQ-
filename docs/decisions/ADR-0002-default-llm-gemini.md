# ADR-0002: Default LLM Provider — Gemini Free Tier Behind an Abstraction Layer

- **Status:** Accepted
- **Date:** 2026-12-04
- **Supersedes / Amends:** [ADR-0001](ADR-0001-frozen-architecture.md) (Decision 3: Agent Orchestration & LLM)

## Context
ContextIQ was originally scaffolded with OpenAI GPT assumed as the default LLM provider. To support
cost-free local development and testing without paid API keys while keeping the architecture
enterprise-flexible, the default LLM and embedding strategy needed to shift away from a single paid
cloud vendor.

## Decision
1. **Default LLM Provider:** Google Gemini API (free tier) behind a dedicated, provider-agnostic
   abstraction layer in `backend/app/llm/`.
2. **Default Embeddings:** Local `sentence-transformers` models by default (free, offline, zero
   external quota or egress cost).
3. **Multi-Provider Portability:** Support OpenAI, xAI Grok, Groq, OpenRouter, and local Ollama via
   a generic `openai_compatible` provider selectable purely via configuration (`LLM_PROVIDER`,
   `LLM_MODEL`, `LLM_BASE_URL`).
4. **SDK Isolation:** No external LLM or embedding provider SDK may be imported outside
   `backend/app/llm/`.
5. **Quota & Privacy Safeguards:**
   - Rate-limiting with retry/backoff honoring HTTP `429` and `Retry-After`, plus an on-disk
     development response cache.
   - Strict per-question LLM call budget (`LLM_MAX_CALLS_PER_QUESTION=4` by default), preferring
     deterministic rules/code over LLM invocations wherever possible.
   - Free-tier prompt privacy discipline: send only synthetic demo data in development—never
     secrets, PII, or raw database rows.
   - Model identifiers always reside in configuration settings (never hardcoded), checked against
     current Gemini documentation before use.

## Consequences
- **Positive:** Zero API cost during development and CI testing; seamless one-env-var switch to
  paid/enterprise endpoints or local Ollama models; clean decoupling of orchestration from vendor SDKs.
- **Trade-offs:** Requires careful rate-limit handling, caching, and low call budgets on the free
  tier, plus verifying current Gemini model IDs and structured-output capabilities before implementing
  Phase 6.
