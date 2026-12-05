"""Deterministic, monotonic confidence scoring grounded in retrieved evidence and validation."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import Settings


class ConfidenceWeights(BaseModel):
    """Normalized confidence scoring component weights loaded from application settings."""

    authority: float = 0.30
    freshness: float = 0.20
    agreement: float = 0.20
    coverage: float = 0.15
    validation: float = 0.15
    verified_threshold: float = 0.75
    partial_threshold: float = 0.40

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> ConfidenceWeights:
        """Build normalized weights from runtime settings."""
        if settings is None:
            return cls()
        raw = [
            max(0.0, float(settings.CONFIDENCE_WEIGHT_AUTHORITY)),
            max(0.0, float(settings.CONFIDENCE_WEIGHT_FRESHNESS)),
            max(0.0, float(settings.CONFIDENCE_WEIGHT_AGREEMENT)),
            max(0.0, float(settings.CONFIDENCE_WEIGHT_COVERAGE)),
            max(0.0, float(settings.CONFIDENCE_WEIGHT_VALIDATION)),
        ]
        total = sum(raw) or 1.0
        return cls(
            authority=round(raw[0] / total, 6),
            freshness=round(raw[1] / total, 6),
            agreement=round(raw[2] / total, 6),
            coverage=round(raw[3] / total, 6),
            validation=round(raw[4] / total, 6),
            verified_threshold=float(settings.CONFIDENCE_VERIFIED_THRESHOLD),
            partial_threshold=float(settings.CONFIDENCE_PARTIAL_THRESHOLD),
        )


class ConfidenceComponents(BaseModel):
    """Individual deterministic factor scores in `[0.0, 1.0]`."""

    authority_score: float = Field(ge=0.0, le=1.0)
    freshness_score: float = Field(ge=0.0, le=1.0)
    agreement_score: float = Field(ge=0.0, le=1.0)
    coverage_score: float = Field(ge=0.0, le=1.0)
    validation_score: float = Field(ge=0.0, le=1.0)


class ConfidenceAssessment(BaseModel):
    """Computed deterministic confidence result, mapped status, and breakdown."""

    score: float = Field(ge=0.0, le=1.0)
    status: Literal["verified", "partial", "conflicting", "abstained", "error"]
    components: ConfidenceComponents
    weights: dict[str, float]
    explanation: str


def _authority_component(sources: list[dict[str, Any]]) -> float:
    if not sources:
        return 0.0
    mapping = {
        "authoritative": 1.0,
        "provisional": 0.65,
        "unreliable": 0.15,
    }
    scores = [mapping.get(str(s.get("authority_level") or "provisional"), 0.5) for s in sources]
    # Blend top authoritative signal with overall average so secondary docs don't erase primary
    top_score = max(scores)
    mean_score = sum(scores) / len(scores)
    return round(min(1.0, 0.5 * top_score + 0.5 * mean_score), 4)


def _freshness_component(
    sources: list[dict[str, Any]],
    stale_count: int,
) -> float:
    if not sources and stale_count <= 0:
        return 0.0
    if stale_count <= 0:
        return 1.0
    denom = max(len(sources), 1)
    stale_ratio = min(1.0, stale_count / denom)
    # Strictly monotonic decrease as stale_count rises
    penalty = min(0.90, 0.25 * stale_ratio + 0.15 * min(stale_count, 4))
    return round(max(0.10, 1.0 - penalty), 4)


def _agreement_component(conflicts: list[dict[str, Any]], *, blocked_conflicting: bool) -> float:
    n_conf = len(conflicts) + (1 if blocked_conflicting and not conflicts else 0)
    if n_conf == 0:
        return 1.0
    # Monotonically decreases with every additional conflict
    return round(max(0.05, 0.45 - 0.15 * min(n_conf - 1, 3)), 4)


def _coverage_component(sources: list[dict[str, Any]]) -> float:
    if not sources:
        return 0.0
    providers = {str(s.get("provider") or "unknown") for s in sources}
    n_prov = len(providers)
    if n_prov >= 3:
        prov_score = 1.0
    elif n_prov == 2:
        prov_score = 0.80
    else:
        prov_score = 0.55
    count_bonus = 0.10 if len(sources) >= 3 else 0.0
    return round(min(1.0, prov_score * 0.90 + count_bonus), 4)


def _validation_component(
    *,
    is_sql: bool,
    sql_validated: bool,
    sql_executed: bool,
    sql_truncated: bool,
    sql_failed: bool,
    stripped_citations: int,
    llm_degraded: bool,
) -> float:
    if is_sql:
        if sql_failed:
            return 0.15
        score = 0.0
        if sql_validated:
            score += 0.45
        if sql_executed:
            score += 0.45
        if sql_executed and not sql_truncated:
            score += 0.10
        return round(min(1.0, score), 4)
    base = 0.95
    if stripped_citations > 0:
        base -= min(0.45, 0.20 * stripped_citations)
    if llm_degraded:
        base -= 0.15
    return round(max(0.20, base), 4)


def compute_confidence(
    *,
    decision: str,
    sources: list[dict[str, Any]],
    conflicts: list[dict[str, Any]],
    stale_warnings_count: int = 0,
    is_sql: bool = False,
    sql_validated: bool = False,
    sql_executed: bool = False,
    sql_truncated: bool = False,
    sql_failed: bool = False,
    sql_blocked_status: str | None = None,
    stripped_citations: int = 0,
    llm_degraded: bool = False,
    weights: ConfidenceWeights | None = None,
) -> ConfidenceAssessment:
    """Compute bounded, monotonic confidence score from observable evidence signals."""
    w = weights or ConfidenceWeights()

    if decision in ("abstain", "clarify") or (not sources and not is_sql):
        zero_comp = ConfidenceComponents(
            authority_score=0.0,
            freshness_score=0.0,
            agreement_score=0.0,
            coverage_score=0.0,
            validation_score=0.0,
        )
        return ConfidenceAssessment(
            score=0.0,
            status="abstained",
            components=zero_comp,
            weights={
                "authority": w.authority,
                "freshness": w.freshness,
                "agreement": w.agreement,
                "coverage": w.coverage,
                "validation": w.validation,
            },
            explanation="Abstained/clarification required due to missing or ambiguous evidence.",
        )

    blocked_conflicting = sql_blocked_status == "conflicting"
    comp = ConfidenceComponents(
        authority_score=_authority_component(sources),
        freshness_score=_freshness_component(sources, stale_warnings_count),
        agreement_score=_agreement_component(conflicts, blocked_conflicting=blocked_conflicting),
        coverage_score=_coverage_component(sources),
        validation_score=_validation_component(
            is_sql=is_sql,
            sql_validated=sql_validated,
            sql_executed=sql_executed,
            sql_truncated=sql_truncated,
            sql_failed=sql_failed,
            stripped_citations=stripped_citations,
            llm_degraded=llm_degraded,
        ),
    )

    raw_score = (
        w.authority * comp.authority_score
        + w.freshness * comp.freshness_score
        + w.agreement * comp.agreement_score
        + w.coverage * comp.coverage_score
        + w.validation * comp.validation_score
    )
    # Monotonic ceiling when open conflicts exist so conflicts never read high confidence
    if conflicts or blocked_conflicting:
        n_conf = len(conflicts) + (1 if blocked_conflicting and not conflicts else 0)
        conflict_cap = max(0.35, 0.65 - 0.10 * min(n_conf - 1, 3))
        raw_score = min(raw_score, conflict_cap)
    if sql_failed:
        raw_score = min(raw_score, 0.35)

    score = round(max(0.0, min(1.0, raw_score)), 4)

    status_out: Literal["verified", "partial", "conflicting", "abstained", "error"]
    if sql_failed:
        status_out = "error"
    elif conflicts or blocked_conflicting:
        status_out = "conflicting"
    elif (
        sql_blocked_status == "partial"
        or llm_degraded
        or sql_truncated
        or score < w.verified_threshold
        or (not is_sql and not any(s.get("authority_level") == "authoritative" for s in sources))
    ):
        status_out = "partial" if score >= w.partial_threshold or is_sql or sources else "abstained"
    else:
        status_out = "verified"

    explanation = (
        f"score={score:.4f} = {w.authority:.2f}*auth({comp.authority_score:.2f}) + "
        f"{w.freshness:.2f}*fresh({comp.freshness_score:.2f}) + "
        f"{w.agreement:.2f}*agree({comp.agreement_score:.2f}) + "
        f"{w.coverage:.2f}*cov({comp.coverage_score:.2f}) + "
        f"{w.validation:.2f}*val({comp.validation_score:.2f}) -> status={status_out}"
    )
    return ConfidenceAssessment(
        score=score,
        status=status_out,
        components=comp,
        weights={
            "authority": w.authority,
            "freshness": w.freshness,
            "agreement": w.agreement,
            "coverage": w.coverage,
            "validation": w.validation,
        },
        explanation=explanation,
    )
