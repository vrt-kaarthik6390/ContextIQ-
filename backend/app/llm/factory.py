"""Factory constructing configured LLMClient and EmbeddingClient instances."""

from __future__ import annotations

from app.core.config import Settings
from app.llm.base import EmbeddingClient, LLMClient
from app.llm.embeddings.gemini_client import GeminiEmbeddingClient
from app.llm.embeddings.local_client import LocalSentenceTransformerEmbeddingClient
from app.llm.exceptions import LLMProviderError
from app.llm.fake_client import FakeEmbeddingClient, FakeLLMClient
from app.llm.gemini_client import GeminiLLMClient
from app.llm.middleware import DiskResponseCache, InstrumentedLLMClient
from app.llm.openai_compatible_client import OpenAICompatibleLLMClient


def create_llm_client(
    settings: Settings,
    *,
    force_fake: bool = False,
) -> LLMClient:
    """Build configured LLMClient wrapped with rate limiter, backoff, budget, and disk cache."""
    provider = "fake" if force_fake else settings.LLM_PROVIDER.strip().lower()
    if provider == "fake":
        inner: LLMClient = FakeLLMClient()
    elif provider == "gemini":
        inner = GeminiLLMClient(
            api_key=settings.GEMINI_API_KEY,
            model=settings.LLM_MODEL,
        )
    elif provider == "openai_compatible":
        inner = OpenAICompatibleLLMClient(
            model=settings.LLM_MODEL,
            api_key=settings.LLM_API_KEY or settings.GEMINI_API_KEY,
            base_url=settings.LLM_BASE_URL,
        )
    else:
        raise LLMProviderError(f"Unsupported LLM_PROVIDER '{settings.LLM_PROVIDER}'")

    cache_enabled = settings.LLM_CACHE_ENABLED and not settings.is_production
    cache = DiskResponseCache(settings.LLM_CACHE_DIR, enabled=cache_enabled)
    return InstrumentedLLMClient(
        inner,
        requests_per_minute=settings.LLM_REQUESTS_PER_MINUTE,
        cache=cache,
    )


def create_embedding_client(
    settings: Settings,
    *,
    force_fake: bool = False,
) -> EmbeddingClient:
    """Build configured EmbeddingClient (local sentence-transformers by default)."""
    provider = "fake" if force_fake else settings.EMBEDDING_PROVIDER.strip().lower()
    if provider == "fake":
        return FakeEmbeddingClient()
    if provider == "local":
        return LocalSentenceTransformerEmbeddingClient(
            model_name=settings.EMBEDDING_MODEL,
            batch_size=settings.EMBEDDING_BATCH_SIZE,
        )
    if provider == "gemini":
        return GeminiEmbeddingClient(
            api_key=settings.GEMINI_API_KEY,
            model_name=settings.EMBEDDING_MODEL or "gemini-embedding-001",
        )
    raise LLMProviderError(f"Unsupported EMBEDDING_PROVIDER '{settings.EMBEDDING_PROVIDER}'")
