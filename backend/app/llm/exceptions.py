"""Typed exceptions raised by ContextIQ's LLM and embedding abstraction layer."""

from __future__ import annotations


class LLMError(Exception):
    """Base error for all LLM and embedding client operations."""


class LLMQuotaExceeded(LLMError):
    """Raised when provider rate/quota limits or per-question call budgets are exhausted."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "unknown",
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.retry_after_seconds = retry_after_seconds


class LLMProviderError(LLMError):
    """Raised when an upstream LLM provider returns a non-quota error."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMStructuredOutputError(LLMError):
    """Raised when structured JSON output fails Pydantic validation even after retry."""
