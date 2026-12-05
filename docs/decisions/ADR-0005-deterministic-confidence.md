# ADR-0005: Deterministic Evidence-Computed Confidence Scores

- **Status:** Accepted
- **Date:** 2026-12-06

## Context
Allowing an LLM to self-report confidence produces poorly calibrated, non-monotonic scores and hides silent metric conflicts or stale metadata behind fluent prose.

## Decision
Compute every response's `confidence` score deterministically in [`backend/app/governance/confidence.py`](../../backend/app/governance/confidence.py) from explicit weighted inputs (`Authority`, `Freshness`, `Agreement`, `Coverage`, `Validation`) configured via `Settings`, never by LLM generation.

## Consequences
- **Monotonicity guaranteed:** Open conflicts, deprecated/stale sources, stripped fabricated citations, or unexecuted SQL strictly cannot increase confidence (enforced by property/monotonicity unit tests).
- **Explainable transparency:** The UI `ConfidenceMeter` exposes exact component weights and scores (`GET /api/v1/responses/{id}/provenance`).
- **Mandatory abstention:** Insufficient evidence or unresolved conflicts on queried metrics deterministically clamp/abstain rather than guessing.
