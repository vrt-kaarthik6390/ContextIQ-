"""Unit tests for deterministic confidence formula, monotonicity, claim mapping & PII scrubbing."""

from __future__ import annotations

from pathlib import Path

from app.agents.security import extract_and_verify_claims
from app.core.config import Settings
from app.core.logging import _redact_pii_processor
from app.governance.confidence import ConfidenceWeights, compute_confidence
from app.llm.base import LLMClient, LLMMessage, LLMResponse, TokenUsage
from app.llm.middleware import DiskResponseCache, InstrumentedLLMClient


class _RecordingLLMClient(LLMClient):
    """Test double capturing scrubbed messages passed into provider."""

    provider_name = "recording"
    model_name = "recording-1"

    def __init__(self) -> None:
        self.recorded_messages: list[list[LLMMessage]] = []

    async def complete(self, messages: list[LLMMessage], **_kwargs: object) -> LLMResponse:
        self.recorded_messages.append(messages)
        return LLMResponse(
            text="ok",
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            model=self.model_name,
            provider=self.provider_name,
        )

    async def complete_structured(
        self, messages: list[LLMMessage], response_model: type, **_kwargs: object
    ) -> LLMResponse:
        self.recorded_messages.append(messages)
        parsed = response_model.model_validate({})
        return LLMResponse(
            text="{}",
            parsed=parsed,
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            model=self.model_name,
            provider=self.provider_name,
        )


def _src(sid: str, authority: str = "authoritative", provider: str = "cecg") -> dict[str, str]:
    return {
        "source_id": sid,
        "source_type": "metric",
        "title": sid,
        "authority_level": authority,
        "provider": provider,
    }


def test_confidence_golden_worked_examples() -> None:
    """Verify worked golden scores for authoritative, SQL, conflicting, error & abstained."""
    weights = ConfidenceWeights.from_settings(Settings(_env_file=None, APP_ENV="test"))

    abstained = compute_confidence(decision="abstain", sources=[], conflicts=[], weights=weights)
    assert abstained.score == 0.0
    assert abstained.status == "abstained"

    high = compute_confidence(
        decision="answer",
        sources=[
            _src("m1", "authoritative", "governance"),
            _src("d1", "authoritative", "chromadb"),
            _src("c1", "authoritative", "openmetadata"),
        ],
        conflicts=[],
        weights=weights,
    )
    assert high.status == "verified"
    assert high.score >= 0.90

    sql_ok = compute_confidence(
        decision="needs_sql",
        sources=[_src("m1", "authoritative", "governance")],
        conflicts=[],
        is_sql=True,
        sql_validated=True,
        sql_executed=True,
        sql_truncated=False,
        weights=weights,
    )
    assert sql_ok.status == "verified"
    assert sql_ok.score >= 0.75

    conflicting = compute_confidence(
        decision="answer",
        sources=[
            _src("m1", "authoritative", "governance"),
            _src("d1", "provisional", "chromadb"),
        ],
        conflicts=[{"conflict_type": "conflicting_definition"}],
        weights=weights,
    )
    assert conflicting.status == "conflicting"
    assert conflicting.score <= 0.65

    sql_err = compute_confidence(
        decision="needs_sql",
        sources=[_src("m1", "authoritative", "governance")],
        conflicts=[],
        is_sql=True,
        sql_validated=False,
        sql_executed=False,
        sql_failed=True,
        weights=weights,
    )
    assert sql_err.status == "error"
    assert sql_err.score <= 0.35


def test_confidence_monotonicity_properties() -> None:
    """Confidence changes monotonically with conflicts, staleness, validation & citations."""
    base_sources = [
        _src("s1", "authoritative", "governance"),
        _src("s2", "authoritative", "chromadb"),
    ]
    c0 = compute_confidence(decision="answer", sources=base_sources, conflicts=[])
    c1 = compute_confidence(
        decision="answer",
        sources=base_sources,
        conflicts=[{"conflict_type": "c1"}],
    )
    c2 = compute_confidence(
        decision="answer",
        sources=base_sources,
        conflicts=[{"conflict_type": "c1"}, {"conflict_type": "c2"}],
    )
    assert c0.score > c1.score > c2.score

    fresh = compute_confidence(
        decision="answer", sources=base_sources, conflicts=[], stale_warnings_count=0
    )
    stale1 = compute_confidence(
        decision="answer", sources=base_sources, conflicts=[], stale_warnings_count=1
    )
    stale2 = compute_confidence(
        decision="answer", sources=base_sources, conflicts=[], stale_warnings_count=2
    )
    assert fresh.score > stale1.score >= stale2.score

    sql_val_only = compute_confidence(
        decision="needs_sql",
        sources=base_sources,
        conflicts=[],
        is_sql=True,
        sql_validated=True,
        sql_executed=False,
    )
    sql_trunc = compute_confidence(
        decision="needs_sql",
        sources=base_sources,
        conflicts=[],
        is_sql=True,
        sql_validated=True,
        sql_executed=True,
        sql_truncated=True,
    )
    sql_full = compute_confidence(
        decision="needs_sql",
        sources=base_sources,
        conflicts=[],
        is_sql=True,
        sql_validated=True,
        sql_executed=True,
        sql_truncated=False,
    )
    assert sql_val_only.score < sql_trunc.score < sql_full.score

    clean = compute_confidence(
        decision="answer", sources=base_sources, conflicts=[], stripped_citations=0
    )
    stripped = compute_confidence(
        decision="answer", sources=base_sources, conflicts=[], stripped_citations=2
    )
    assert clean.score > stripped.score


def test_claim_to_evidence_removes_fabricated_and_flags_uncited() -> None:
    """Claims backed by invalid citations are removed; valid & uncited claims handled properly."""
    answer = (
        "Monthly Active Users counts distinct customers in 30 days [source:m-1]. "
        "Profit margin doubled yesterday [source:fake-999]. "
        "Additional unverified note without source."
    )
    cleaned, claims, stripped, ungrounded = extract_and_verify_claims(
        answer,
        {"m-1"},
        sql_executed=False,
    )
    assert "fake-999" in stripped
    assert "Profit margin doubled" not in cleaned
    assert "Monthly Active Users" in cleaned
    assert ungrounded >= 1
    assert any(c["grounded"] and c["evidence_ids"] == ["m-1"] for c in claims)
    assert any((not c["grounded"]) for c in claims)


async def test_llm_middleware_and_logger_scrub_pii(tmp_path: Path) -> None:
    """Both LLM prompts and structlog records must never contain raw email/SSN/phone/IPv4."""
    inner = _RecordingLLMClient()
    client = InstrumentedLLMClient(
        inner=inner,
        requests_per_minute=60,
        cache=DiskResponseCache(cache_dir=str(tmp_path / "cache"), enabled=False),
    )
    await client.complete(
        [
            LLMMessage(
                role="user",
                content=(
                    "Customer alice@example.com phone 555-123-4567 SSN 123-45-6789 "
                    "logged from 192.168.10.22"
                ),
            )
        ]
    )
    sent = inner.recorded_messages[0][0].content
    for raw_pii in ("alice@example.com", "555-123-4567", "123-45-6789", "192.168.10.22"):
        assert raw_pii not in sent
    assert "[EMAIL_REDACTED]" in sent
    assert "[PII_REDACTED]" in sent

    redacted_event = _redact_pii_processor(
        None,
        "info",
        {
            "event": "query_failed_for alice@example.com",
            "meta": {"phone": "555-123-4567", "ip": "10.0.0.5"},
        },
    )
    assert "alice@example.com" not in str(redacted_event)
    assert "555-123-4567" not in str(redacted_event)
    assert "10.0.0.5" not in str(redacted_event)
