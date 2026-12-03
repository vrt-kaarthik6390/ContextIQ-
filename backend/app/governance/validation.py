"""Deterministic context governance validation & authority scoring (no LLM)."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity, CGRelationship
from app.governance.models import (
    GovClassification,
    GovConflict,
    GovGlossaryTerm,
    GovMetric,
    GovMetricSource,
    GovPolicy,
)
from app.governance.pii import classify_column_pii
from app.governance.schemas import (
    AuthorityLevel,
    ConflictResponse,
    EntityAssessment,
    GovernanceReport,
    PiiDetectionResult,
    PolicyViolation,
)


@dataclass(slots=True)
class ContextValidationInput:
    """Normalized snapshot for deterministic offline or DB-backed governance validation."""

    identifier: str
    found: bool = True
    entity_type: str | None = None
    cg_status: str = "active"
    is_stale: bool = False
    governance_status: str | None = None  # draft | in_review | approved | deprecated
    has_owner: bool = False
    has_sources: bool = True
    has_stale_source: bool = False
    open_conflicts: list[ConflictResponse] = field(default_factory=list)
    resolved_conflicts: list[ConflictResponse] = field(default_factory=list)
    classifications: list[dict[str, object]] = field(default_factory=list)
    columns: list[tuple[str, str]] = field(default_factory=list)  # (qualified_name, column_name)
    applicable_policies: list[tuple[str, str]] = field(default_factory=list)  # (name, sensitivity)


def evaluate_context_bundle(
    items: list[ContextValidationInput],
    include_pii_scan: bool = True,
) -> GovernanceReport:
    """Compute deterministic GovernanceReport across one or more context entities.

    Rules (weakest-link aggregation across entities):
    - UNRELIABLE if:
        * empty input or any requested entity cannot be found
        * entity is stale/removed or TTL-expired
        * metric/term governance status is `deprecated`
        * approved metric has missing or stale source datasets
        * entity participates in an OPEN `conflicting_definition`, `cross_provider_mismatch`,
          `deprecated_referenced`, or `stale_source` (or high/critical) conflict
    - PROVISIONAL if (not unreliable and):
        * metric/term status is `draft` or `in_review`
        * entity has no owner (`missing_owner`) or dataset has no catalog/governance ownership
        * entity has remaining low/medium open conflicts
        * inferred PII column detected without an explicit governing policy
    - AUTHORITATIVE when all entities are active/fresh, owned, conflict-free (open), and
      governed targets are `approved`.
    """
    if not items:
        return GovernanceReport(
            authority_level="unreliable",
            reasons=["No context entities supplied for validation."],
        )

    all_reasons: list[str] = []
    all_warnings: list[str] = []
    violations: list[PolicyViolation] = []
    inferred_pii_list: list[PiiDetectionResult] = []
    assessments: list[EntityAssessment] = []
    seen_conflicts: dict[UUID, ConflictResponse] = {}
    levels: list[AuthorityLevel] = []

    for item in items:
        e_reasons: list[str] = []
        e_warnings: list[str] = []
        level: AuthorityLevel = "authoritative"

        if not item.found:
            level = "unreliable"
            e_reasons.append(f"Entity '{item.identifier}' was not found in the context graph.")
        else:
            if item.cg_status in ("stale", "removed") or item.is_stale:
                level = "unreliable"
                e_reasons.append(
                    f"Entity '{item.identifier}' is stale or removed (status={item.cg_status})."
                )

            if item.governance_status == "deprecated":
                level = "unreliable"
                e_reasons.append(f"Entity '{item.identifier}' is marked deprecated.")
            elif item.governance_status in ("draft", "in_review"):
                if level != "unreliable":
                    level = "provisional"
                e_warnings.append(
                    f"Entity '{item.identifier}' is '{item.governance_status}', not yet approved."
                )

            if item.entity_type in ("business_metric", "metric") and not item.has_sources:
                level = "unreliable"
                e_reasons.append(f"Metric '{item.identifier}' has no underlying source datasets.")

            if item.has_stale_source:
                level = "unreliable"
                e_reasons.append(
                    f"Metric '{item.identifier}' relies on one or more stale source datasets."
                )

            if not item.has_owner:
                if level == "authoritative":
                    level = "provisional"
                e_warnings.append(f"Entity '{item.identifier}' has no assigned owner.")

            for conflict in item.open_conflicts:
                seen_conflicts[conflict.id] = conflict
                blocking = conflict.conflict_type in (
                    "conflicting_definition",
                    "cross_provider_mismatch",
                    "deprecated_referenced",
                    "stale_source",
                ) or conflict.severity in ("high", "critical")
                if blocking:
                    level = "unreliable"
                    e_reasons.append(
                        f"Open {conflict.conflict_type} conflict ({conflict.severity}): "
                        f"{conflict.suggested_resolution}"
                    )
                else:
                    if level == "authoritative":
                        level = "provisional"
                    e_warnings.append(
                        f"Open {conflict.conflict_type} ({conflict.severity}): "
                        f"{conflict.suggested_resolution}"
                    )

            for conflict in item.resolved_conflicts:
                if conflict.conflict_type == "conflicting_definition":
                    note = conflict.resolution_notes or "approved wins"
                    e_warnings.append(f"Resolved competing definition exists ({note}).")

            # Policy & PII sensitivity checks
            classified_qns: set[str] = set()
            policy_classes = {cls.lower() for _, cls in item.applicable_policies}
            for cls in item.classifications:
                qn = str(cls.get("qualified_name") or item.identifier)
                sclass = str(cls.get("sensitivity_class") or "internal")
                inferred = bool(cls.get("inferred", False))
                conf = float(cls.get("confidence", 1.0))
                classified_qns.add(qn.lower())
                if sclass in ("pii", "confidential"):
                    has_policy = sclass in policy_classes or bool(item.applicable_policies)
                    if not has_policy:
                        if level == "authoritative":
                            level = "provisional"
                        violations.append(
                            PolicyViolation(
                                entity_identifier=qn,
                                policy_name=None,
                                sensitivity_class=sclass,  # type: ignore[arg-type]
                                reason=(
                                    f"Sensitive ({sclass}) field '{qn}' has no explicit "
                                    "governing policy."
                                ),
                                inferred=inferred,
                                confidence=conf,
                            )
                        )
                    else:
                        pname = item.applicable_policies[0][0]
                        e_warnings.append(
                            f"Protected by policy '{pname}' ({sclass}): mask/govern '{qn}'."
                        )

            if include_pii_scan:
                for col_qn, col_name in item.columns:
                    if col_qn.lower() in classified_qns:
                        continue
                    pii_res = classify_column_pii(col_name, qualified_name=col_qn)
                    if pii_res is not None:
                        inferred_pii_list.append(pii_res)
                        has_pii_policy = "pii" in policy_classes
                        if not has_pii_policy:
                            if level == "authoritative":
                                level = "provisional"
                            violations.append(
                                PolicyViolation(
                                    entity_identifier=pii_res.qualified_name,
                                    policy_name=None,
                                    sensitivity_class="pii",
                                    reason=(
                                        f"Inferred PII ({pii_res.pii_type}) column "
                                        f"'{pii_res.qualified_name}' lacks catalog tag/policy."
                                    ),
                                    inferred=True,
                                    confidence=pii_res.confidence,
                                )
                            )
                        else:
                            e_warnings.append(
                                f"Inferred PII ({pii_res.pii_type}) on '{pii_res.qualified_name}' "
                                f"(confidence={pii_res.confidence:.2f}) covered by policy."
                            )

        if level == "authoritative" and not e_reasons:
            e_reasons.append(f"Entity '{item.identifier}' is active, owned, and conflict-free.")

        levels.append(level)
        all_reasons.extend(e_reasons)
        all_warnings.extend(e_warnings)
        assessments.append(
            EntityAssessment(
                identifier=item.identifier,
                entity_type=item.entity_type,
                authority_level=level,
                status=item.governance_status or item.cg_status,
                has_owner=item.has_owner,
                is_stale=item.is_stale or item.cg_status in ("stale", "removed"),
                reasons=e_reasons,
                warnings=e_warnings,
            )
        )

    overall: AuthorityLevel
    if "unreliable" in levels:
        overall = "unreliable"
    elif "provisional" in levels:
        overall = "provisional"
    else:
        overall = "authoritative"

    return GovernanceReport(
        authority_level=overall,
        reasons=all_reasons,
        warnings=all_warnings,
        policy_violations=violations,
        conflicts=list(seen_conflicts.values()),
        inferred_pii=inferred_pii_list,
        assessments=assessments,
    )


async def validate_context(
    session: AsyncSession,
    identifiers: list[str],
    include_pii_scan: bool = True,
) -> GovernanceReport:
    """Resolve entity identifiers against PostgreSQL CECG + governance tables and validate."""
    all_entities = list((await session.scalars(select(CGEntity))).all())
    all_metrics = list((await session.scalars(select(GovMetric))).all())
    all_terms = list((await session.scalars(select(GovGlossaryTerm))).all())
    all_sources = list((await session.scalars(select(GovMetricSource))).all())
    all_policies = list((await session.scalars(select(GovPolicy))).all())
    all_classes = list((await session.scalars(select(GovClassification))).all())
    all_conflicts = list((await session.scalars(select(GovConflict))).all())
    all_rels = list((await session.scalars(select(CGRelationship))).all())

    by_id = {str(e.id): e for e in all_entities}
    by_ckey = {e.canonical_key.lower(): e for e in all_entities}
    by_qn = {e.qualified_name.lower(): e for e in all_entities}
    metrics_by_entity_id = {m.entity_id: m for m in all_metrics if m.entity_id is not None}
    metrics_by_id = {str(m.id): m for m in all_metrics}
    metrics_by_norm = {}
    for m in all_metrics:
        metrics_by_norm.setdefault(m.normalized_name, []).append(m)

    terms_by_entity_id = {t.entity_id: t for t in all_terms if t.entity_id is not None}
    terms_by_id = {str(t.id): t for t in all_terms}
    sources_by_metric: dict[UUID, list[GovMetricSource]] = {}
    for src in all_sources:
        sources_by_metric.setdefault(src.metric_id, []).append(src)

    owned_entity_ids = {r.source_id for r in all_rels if r.type == "OWNED_BY"}
    child_columns_by_dataset: dict[UUID, list[tuple[str, str]]] = {}
    for r in all_rels:
        if r.type == "CONTAINS":
            child = by_id.get(str(r.target_id))
            if child is not None and child.type == "column":
                child_columns_by_dataset.setdefault(r.source_id, []).append(
                    (child.qualified_name, child.name)
                )

    policies_by_target_id: dict[UUID, list[tuple[str, str]]] = {}
    policies_by_id = {p.entity_id: p for p in all_policies if p.entity_id is not None}
    for r in all_rels:
        if r.type == "GOVERNED_BY":
            pol = policies_by_id.get(r.target_id)
            if pol is not None:
                policies_by_target_id.setdefault(r.source_id, []).append(
                    (pol.name, pol.sensitivity_class)
                )

    validation_inputs: list[ContextValidationInput] = []
    for raw_ident in identifiers:
        ident = raw_ident.strip()
        lowered = ident.lower()

        metric_match = metrics_by_id.get(ident)
        term_match = terms_by_id.get(ident)
        ent = by_id.get(ident) or by_ckey.get(lowered) or by_qn.get(lowered)
        if ent is None and metric_match is not None and metric_match.entity_id is not None:
            ent = by_id.get(str(metric_match.entity_id))
        if ent is None and term_match is not None and term_match.entity_id is not None:
            ent = by_id.get(str(term_match.entity_id))
        if ent is None and lowered in metrics_by_norm:
            # Prefer approved metric, else first matching metric
            candidates = metrics_by_norm[lowered]
            chosen = next((c for c in candidates if c.status == "approved"), candidates[0])
            if chosen.entity_id is not None:
                ent = by_id.get(str(chosen.entity_id))
            metric_match = chosen

        if ent is None and metric_match is None and term_match is None:
            validation_inputs.append(ContextValidationInput(identifier=ident, found=False))
            continue

        if ent is not None and metric_match is None:
            metric_match = metrics_by_entity_id.get(ent.id)
        if ent is not None and term_match is None:
            term_match = terms_by_entity_id.get(ent.id)

        gov_status: str | None = None
        has_owner = bool(ent and ent.id in owned_entity_ids)
        has_sources = True
        has_stale_source = False
        match_ids = set()
        match_names = {lowered}
        if ent is not None:
            match_ids.add(str(ent.id))
            match_names.add(ent.qualified_name.lower())
            match_names.add(ent.name.lower())
        if metric_match is not None:
            gov_status = metric_match.status
            has_owner = has_owner or (metric_match.owner_id is not None)
            msources = sources_by_metric.get(metric_match.id, [])
            has_sources = len(msources) > 0
            for ms in msources:
                if ms.dataset_entity_id is not None:
                    ds_ent = by_id.get(str(ms.dataset_entity_id))
                    if ds_ent is not None and (
                        ds_ent.status in ("stale", "removed") or ds_ent.is_stale
                    ):
                        has_stale_source = True
            match_ids.add(str(metric_match.id))
            match_names.add(metric_match.normalized_name)
        if term_match is not None:
            gov_status = gov_status or term_match.status
            has_owner = has_owner or (term_match.owner_id is not None)
            match_ids.add(str(term_match.id))
            match_names.add(term_match.normalized_name)

        open_confs: list[ConflictResponse] = []
        resolved_confs: list[ConflictResponse] = []
        for c in all_conflicts:
            involved_ids = {
                str(v)
                for obj in (c.involved_objects or [])
                for k, v in obj.items()
                if k in ("id", "entity_id") and v
            }
            involved_names = {
                str(v).lower()
                for obj in (c.involved_objects or [])
                for k, v in obj.items()
                if k in ("name", "normalized_name") and v
            }
            if (involved_ids & match_ids) or (
                metric_match is None and term_match is None and (involved_names & match_names)
            ):
                serialized = ConflictResponse.model_validate(c)
                if c.status == "open":
                    open_confs.append(serialized)
                elif c.status == "resolved":
                    resolved_confs.append(serialized)

        cols = child_columns_by_dataset.get(ent.id, []) if ent else []
        if ent and ent.type == "column":
            cols = [(ent.qualified_name, ent.name)]

        relevant_qns = {ent.qualified_name.lower()} if ent else set()
        relevant_qns.update(cqn.lower() for cqn, _ in cols)
        cls_list = [
            {
                "qualified_name": cl.qualified_name,
                "sensitivity_class": cl.sensitivity_class,
                "inferred": cl.inferred,
                "confidence": cl.confidence,
            }
            for cl in all_classes
            if cl.qualified_name.lower() in relevant_qns
        ]

        app_policies: list[tuple[str, str]] = []
        if ent is not None:
            app_policies.extend(policies_by_target_id.get(ent.id, []))
        for col_qn, _ in cols:
            col_ent = by_qn.get(col_qn.lower())
            if col_ent is not None:
                app_policies.extend(policies_by_target_id.get(col_ent.id, []))
        for pol in all_policies:
            pol_targets = {t.strip().lower() for t in (pol.applies_to_entities or [])}
            if pol_targets & relevant_qns:
                app_policies.append((pol.name, pol.sensitivity_class))
            if any(cl["sensitivity_class"] in (pol.applies_to_classes or []) for cl in cls_list):
                app_policies.append((pol.name, pol.sensitivity_class))

        fallback_type = "business_metric" if metric_match else "glossary_term"
        validation_inputs.append(
            ContextValidationInput(
                identifier=ident,
                found=True,
                entity_type=ent.type if ent else fallback_type,
                cg_status=ent.status if ent else "active",
                is_stale=ent.is_stale if ent else False,
                governance_status=gov_status,
                has_owner=has_owner,
                has_sources=has_sources,
                has_stale_source=has_stale_source,
                open_conflicts=open_confs,
                resolved_conflicts=resolved_confs,
                classifications=cls_list,
                columns=cols,
                applicable_policies=list(dict.fromkeys(app_policies)),
            )
        )

    return evaluate_context_bundle(validation_inputs, include_pii_scan=include_pii_scan)
