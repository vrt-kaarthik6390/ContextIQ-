# Business Semantics & Governance

## Overview

Phase 5 introduces ContextIQ's business semantics and governance layer under
`backend/app/governance/` and exposes it via `/api/v1/governance/*`. It sits directly on top of
the Canonical Enterprise Context Graph (`cg_entities`, `cg_relationships`, `cg_provenance`) and
imports catalog metadata through the Phase 2 `MetadataAdapter` abstraction.

This layer answers a single critical question deterministically (without LLM guesswork):
**How authoritative is a piece of context?**

---

## Domain Model & Graph Integration

| Governance Table | CECG Node Type | Automatic CECG Edges |
| --- | --- | --- |
| `gov_owners` | `owner` | `OWNED_BY` (`attributes={"role": "owner" \| "steward"}`) |
| `gov_glossary_terms` | `glossary_term` | `OWNED_BY` owner; `TAGGED_WITH` from linked datasets; `DEFINED_BY` from metrics |
| `gov_metrics` & `gov_metric_sources` | `business_metric` | `COMPUTED_FROM` datasets/columns; `DEFINED_BY` glossary terms; `DERIVED_FROM` upstream metrics; `OWNED_BY` owner/steward |
| `gov_policies` & `gov_classifications` | `policy` | `GOVERNED_BY` from governed columns/datasets/metrics |
| `gov_approvals_history` | — | Immutable transition audit trail (`from_status`, `to_status`, `changed_by`, `comment`) |
| `gov_conflicts` | — | First-class conflict records with evidence and resolution status |

### Relationship to Phase 2 Local Registry (`registry_*`)

Phase 2 introduced `registry_owners`, `registry_glossary_terms`, `registry_assets`, and
`registry_approvals` specifically to back `LocalRegistryAdapter` when no external metadata catalog
exists. Phase 5 keeps those tables intact and builds `gov_*` as the unified governance engine that
imports from **both** OpenMetadata and `LocalRegistryAdapter` cleanly.

---

## Lifecycle & Approval Rules

Valid statuses: `draft`, `in_review`, `approved`, `deprecated`.

Allowed transitions:
- `draft` -> `in_review` | `approved` | `deprecated`
- `in_review` -> `draft` | `approved` | `deprecated`
- `approved` -> `deprecated`
- `deprecated` -> `draft`

Transition guards enforced deterministically (`422 Unprocessable Entity` on violation):
1. A metric cannot transition to `approved` without an assigned `owner_id`.
2. A metric cannot transition to `approved` without at least one source (`gov_metric_sources`).
3. A metric cannot transition to `approved` with an empty `formula_text`.
4. A `deprecated` entity cannot jump straight to `approved`; it must re-enter `draft` first.

Every transition appends an immutable row to `gov_approvals_history`.

---

## Catalog Import & Non-Clobbering Field Origins

`import_from_metadata_adapter()` imports glossary terms, asset owners, and explicit tags from
OpenMetadata or `LocalRegistryAdapter`.

- Every mutable descriptive field tracks provenance in `field_origins` (e.g.,
  `{"description": "openmetadata", "synonyms": "local"}`).
- When a user edits a field locally via `PATCH /api/v1/governance/glossary/{id}` or `metrics/{id}`,
  its origin switches to `"local"`.
- On subsequent catalog imports, fields with origin `"local"` are **never overwritten**; differing
  catalog values are stored in `pending_catalog_updates` and surfaced as an `open`
  `cross_provider_mismatch` conflict for human review.

---

## Conflict Taxonomy & Resolution Rules

`detect_all_conflicts()` identifies five conflict classes:

| Conflict Type | Trigger Condition | Default Severity |
| --- | --- | --- |
| `conflicting_definition` | Two non-deprecated metrics/terms share a `normalized_name` or overlapping `synonyms`, within the same provider, with differing formula/grain/SQL/description | `high` if open, `medium` if resolved by rule |
| `cross_provider_mismatch` | Same normalized definition diverges across `source_provider`s, or a local edit conflicts with `pending_catalog_updates` | `high` / `medium` (`open`) |
| `deprecated_referenced` | A `deprecated` metric or glossary term is still referenced by an active/draft metric or CECG relationship | `high` (`open`) |
| `missing_owner` | A non-deprecated metric has `owner_id = NULL` | `medium` (`open`) |
| `stale_source` | An `approved` metric depends on a `stale`, `removed`, or TTL-expired CECG dataset | `high` (`open`) |

### Deterministic Resolution Rules (`evaluate_definition_precedence`)

1. **Approved beats draft**: If one competing definition is `approved` and the other is `draft` or
   `in_review`, the `approved` definition wins (`status = "resolved"`, rule
   `approved_beats_draft`).
2. **Supersession required for competing approved definitions**: A newer `approved` definition beats
   an older definition **only** if the older definition is explicitly marked `deprecated` with
   `superseded_by` pointing to the newer ID.
3. **Ambiguity stays OPEN**: When two active `approved` definitions conflict without supersession
   (e.g., Finance's Net `Revenue` vs Sales Ops's Gross `Revenue`), the conflict stays **`open`**
   (`winning_object_id = NULL`) and governance validation forces downstream agents to flag or
   abstain rather than guessing.

---

## Authority Scoring & Validation Rules (`validate_context`)

`validate_context(entities)` evaluates every entity deterministically and assigns the weakest
`authority_level` across the requested bundle:

- **`unreliable`**:
  - Empty input or requested entity missing from CECG/governance tables.
  - Entity `status` is `stale` or `removed`, or TTL expired (`is_stale`).
  - Metric or glossary term status is `deprecated`.
  - Approved metric lacks source datasets or relies on a stale source dataset.
  - Entity participates in an `open` conflict of type `conflicting_definition`,
    `cross_provider_mismatch`, `deprecated_referenced`, or `stale_source` (or `high`/`critical`
    severity).
- **`provisional`** *(when not unreliable)*:
  - Metric or glossary term status is `draft` or `in_review`.
  - Entity has no assigned owner.
  - Entity has remaining `low`/`medium` `open` conflicts (e.g., `missing_owner`).
  - Column has explicit `pii`/`confidential` classification or inferred PII without a governing
    `GovPolicy`.
- **`authoritative`**:
  - Entity is active/fresh, owned, conflict-free (no `open` conflicts), governed targets are
    `approved`, and sensitive columns are covered by applicable policies.

### Pattern-Based PII Fallback (`classify_column_pii`)

When catalog PII tags are absent on a column, deterministic regex rules inspect column names for
`email` (`0.92`), `phone` (`0.90`), `ip` (`0.90`), `name` (`0.82`), and `address` (`0.80`), marking
findings with `inferred=True` and emitting a `PolicyViolation` if no PII policy applies.

---

## Example Validation Reports

### Example 1: Ambiguous Dual-Approved Metric (`Revenue` -> `unreliable`)

```json
{
  "authority_level": "unreliable",
  "reasons": [
    "Open conflicting_definition conflict (high): Both definitions share active standing without supersession; conflict stays OPEN and must be surfaced to users."
  ],
  "warnings": [],
  "policy_violations": [],
  "conflicts": [
    {
      "conflict_type": "conflicting_definition",
      "severity": "high",
      "status": "open"
    }
  ]
}
```

### Example 2: Approved, Owned, Conflict-Free Metric (`Monthly Active Users` -> `authoritative`)

```json
{
  "authority_level": "authoritative",
  "reasons": [
    "Entity 'Monthly Active Users' is active, owned, and conflict-free."
  ],
  "warnings": [],
  "policy_violations": [],
  "conflicts": []
}
```

---

## API Reference (`/api/v1/governance`)

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` / `POST` | `/api/v1/governance/owners` | List or upsert owners/stewards |
| `GET` / `POST` | `/api/v1/governance/glossary` | List or create glossary terms |
| `PATCH` | `/api/v1/governance/glossary/{id}` | Update locally (marks edited fields `origin="local"`) |
| `POST` / `GET` | `/api/v1/governance/glossary/{id}/transition`, `/history` | Transition status / view audit history |
| `GET` / `POST` | `/api/v1/governance/metrics` | List or create business metrics + source links |
| `GET` / `PATCH` | `/api/v1/governance/metrics/{id}` | Retrieve or update metric locally |
| `POST` / `GET` | `/api/v1/governance/metrics/{id}/transition`, `/history` | Transition metric status / view history |
| `GET` / `POST` | `/api/v1/governance/policies` | List or upsert sensitivity policies |
| `GET` / `POST` | `/api/v1/governance/conflicts`, `/detect` | List or scan all 5 conflict types |
| `POST` | `/api/v1/governance/conflicts/{id}/resolve` | Resolve or accept conflict (optionally superseding loser) |
| `POST` | `/api/v1/governance/validate` | Deterministic `validate_context` report |
| `POST` | `/api/v1/governance/import` | Import glossary, owners, and PII tags safely |
