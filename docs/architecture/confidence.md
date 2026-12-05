# Deterministic Confidence & Provenance Architecture

ContextIQ **never asks the LLM to invent confidence numbers**. Every response confidence score is deterministically calculated in `backend/app/governance/confidence.py` (`compute_confidence`) from observable retrieval, governance, freshness, and validation signals, stored alongside the full provenance bundle in `response_provenance`.

## 1. Configurable Weights & Status Thresholds

Weights and thresholds live in `Settings` (`backend/app/core/config.py`) and normalize automatically via `ConfidenceWeights.from_settings`:

| Parameter | Setting Env Var | Default | Meaning |
| --- | --- | --- | --- |
| Authority weight ($w_A$) | `CONFIDENCE_WEIGHT_AUTHORITY` | `0.30` | Governance authority of cited evidence (`authoritative=1.0`, `provisional=0.65`, `unreliable=0.15`) |
| Freshness weight ($w_F$) | `CONFIDENCE_WEIGHT_FRESHNESS` | `0.20` | Penalizes stale CECG datasets or expired sync TTL warnings |
| Agreement weight ($w_G$) | `CONFIDENCE_WEIGHT_AGREEMENT` | `0.20` | Open governance/definition conflicts (`1.0` with 0 conflicts; decays with each conflict) |
| Coverage weight ($w_C$) | `CONFIDENCE_WEIGHT_COVERAGE` | `0.15` | Number & independence of contributing providers + evidence volume |
| Validation weight ($w_V$) | `CONFIDENCE_WEIGHT_VALIDATION` | `0.15` | SQL AST/EXPLAIN/execution validation OR citation grounding minus stripped claims & LLM degradation |
| Verified cutoff | `CONFIDENCE_VERIFIED_THRESHOLD` | `0.75` | Minimum score for `verified` status (also requires authoritative source or executed SQL) |
| Partial cutoff | `CONFIDENCE_PARTIAL_THRESHOLD` | `0.40` | Minimum score for `partial` status |

$$\text{score} = \text{round}\!\left(\text{clamp}_{[0,1]}\!\left(w_A A + w_F F + w_G G + w_C C + w_V V\right),\ 4\right)$$

Hard monotonic safety caps:
- **Abstained / Clarify / Out-of-scope / Permission Denied**: `score = 0.0`, `status = "abstained"`.
- **Open Conflicts (`conflicts` or SQL `blocked_conflicting`)**: `score <= max(0.35, 0.65 - 0.10 * min(conflicts - 1, 3))`, `status = "conflicting"`.
- **SQL Validation/Execution Failure (`sql_failed=True`)**: `score <= 0.35`, `status = "error"`.
- **Provisional-only non-SQL, SQL blocked-partial, truncated SQL, or LLM-fallback**: `status = "partial"`.

## 2. Worked Golden Examples

1. **Multi-provider Authoritative Definition (`verified`)**
   - Inputs: 3 authoritative sources across `governance`, `chromadb`, `openmetadata`, 0 conflicts, 0 stale sources, 0 stripped citations.
   - Components: `A = 1.0`, `F = 1.0`, `G = 1.0`, `C = 1.0`, `V = 0.95`.
   - Score: $0.30(1.0) + 0.20(1.0) + 0.20(1.0) + 0.15(1.0) + 0.15(0.95) = \mathbf{0.9925}$ (`verified`).

2. **Executed Read-Only Analytical SQL (`verified`)**
   - Inputs: 1 authoritative governance metric (`governance`), `is_sql=True`, `sql_validated=True`, `sql_executed=True`, `sql_truncated=False`, 0 conflicts.
   - Components: `A = 1.0`, `F = 1.0`, `G = 1.0`, `C = 0.495` (`0.55 * 0.90`), `V = 1.0` (`0.45 + 0.45 + 0.10`).
   - Score: $0.30 + 0.20 + 0.20 + 0.07425 + 0.15 = \mathbf{0.9242}$ (`verified`).

3. **Competing Definition Conflict (`conflicting`)**
   - Inputs: 1 authoritative + 1 provisional source across 2 providers, 1 active conflict.
   - Components: `A = 0.9125`, `F = 1.0`, `G = 0.45`, `C = 0.72`, `V = 0.95`.
   - Weighted sum $0.81425$, clamped by conflict cap to $\mathbf{0.65}$ (`conflicting`).

4. **SQL Validation / Execution Failure (`error`)**
   - Inputs: `sql_failed=True`, `V = 0.15`, capped by failure ceiling at $\mathbf{\le 0.35}$ (`error`).

5. **Insufficient Evidence / Permission Denial (`abstained`)**
   - Inputs: `decision="abstain"` -> $\mathbf{0.0}$ (`abstained`).

## 3. Claim-to-Evidence & Provenance API

- Every response gets a UUID `response_id` and `claims: list[ClaimAttribution]`.
- `extract_and_verify_claims` in `backend/app/agents/security.py` parses generated sentences, validates `[source:<id>]` citations against retrieved `sources`, removes claims whose only citations are fabricated, and flags uncited claims.
- Every assistant turn persists a `response_provenance` row inspected via `GET /api/v1/responses/{response_id}/provenance` (`backend/app/api/responses.py`).
