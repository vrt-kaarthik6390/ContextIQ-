"""Deterministic conflict detection and resolution rules for ContextIQ governance."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity, CGRelationship
from app.governance.models import (
    GovConflict,
    GovGlossaryTerm,
    GovMetric,
    GovMetricSource,
)


@dataclass(slots=True)
class ResolutionDecision:
    """Outcome of applying ContextIQ governance resolution rules to two competing items."""

    status: str  # "open" | "resolved"
    winning_id: UUID | None
    rule_applied: str
    explanation: str


def evaluate_definition_precedence(
    first: dict[str, Any],
    second: dict[str, Any],
) -> ResolutionDecision:
    """Apply explicit conflict resolution rules between two competing definitions.

    Rules:
    1. Approved beats draft / in_review.
    2. Newer approved beats older approved ONLY if the older is marked superseded
       (or deprecated with superseded_by pointing to the newer one).
    3. Otherwise the conflict remains OPEN and the agent must flag it rather than pick a winner.
    """
    s1 = str(first["status"])
    s2 = str(second["status"])
    id1 = UUID(str(first["id"]))
    id2 = UUID(str(second["id"]))

    if s1 == "deprecated" and first.get("superseded_by") == str(id2) and s2 == "approved":
        return ResolutionDecision(
            status="resolved",
            winning_id=id2,
            rule_applied="superseded_by_newer_approved",
            explanation="Older definition is marked superseded by newer approved definition.",
        )
    if s2 == "deprecated" and second.get("superseded_by") == str(id1) and s1 == "approved":
        return ResolutionDecision(
            status="resolved",
            winning_id=id1,
            rule_applied="superseded_by_newer_approved",
            explanation="Older definition is marked superseded by newer approved definition.",
        )

    if s1 == "approved" and s2 in ("draft", "in_review"):
        return ResolutionDecision(
            status="resolved",
            winning_id=id1,
            rule_applied="approved_beats_draft",
            explanation="Approved definition takes precedence over draft/in_review definition.",
        )
    if s2 == "approved" and s1 in ("draft", "in_review"):
        return ResolutionDecision(
            status="resolved",
            winning_id=id2,
            rule_applied="approved_beats_draft",
            explanation="Approved definition takes precedence over draft/in_review definition.",
        )

    return ResolutionDecision(
        status="open",
        winning_id=None,
        rule_applied="ambiguous_remains_open",
        explanation=(
            "Both definitions share active standing without supersession; "
            "conflict stays OPEN and must be surfaced to users."
        ),
    )


def _norm_words(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


def _term_alias_set(term: GovGlossaryTerm) -> set[str]:
    aliases = {_norm_words(term.normalized_name), _norm_words(term.name)}
    for syn in term.synonyms or []:
        cleaned = _norm_words(str(syn))
        if cleaned:
            aliases.add(cleaned)
    aliases.discard("")
    return aliases


def _metrics_diverge(a: GovMetric, b: GovMetric) -> bool:
    return (
        _norm_words(a.formula_text) != _norm_words(b.formula_text)
        or _norm_words(a.grain) != _norm_words(b.grain)
        or _norm_words(a.sql_expression) != _norm_words(b.sql_expression)
    )


def _terms_diverge(a: GovGlossaryTerm, b: GovGlossaryTerm) -> bool:
    return _norm_words(a.description) != _norm_words(b.description)


async def detect_all_conflicts(session: AsyncSession) -> list[GovConflict]:
    """Scan governed metrics, glossary terms, and CECG sources for all 5 conflict types."""
    metrics = list((await session.scalars(select(GovMetric).order_by(GovMetric.created_at))).all())
    terms = list(
        (await session.scalars(select(GovGlossaryTerm).order_by(GovGlossaryTerm.created_at))).all()
    )
    sources = list((await session.scalars(select(GovMetricSource))).all())
    entities_by_id = {e.id: e for e in (await session.scalars(select(CGEntity))).all()}
    relationships = list((await session.scalars(select(CGRelationship))).all())

    sources_by_metric: dict[UUID, list[GovMetricSource]] = {}
    for src in sources:
        sources_by_metric.setdefault(src.metric_id, []).append(src)

    metrics_by_id = {m.id: m for m in metrics}
    terms_by_id = {t.id: t for t in terms}

    detected: list[dict[str, Any]] = []

    # (a) & (b): Conflicting metric definitions + cross-provider mismatches
    for i in range(len(metrics)):
        for j in range(i + 1, len(metrics)):
            m1, m2 = metrics[i], metrics[j]
            if m1.status == "deprecated" or m2.status == "deprecated":
                continue
            if m1.normalized_name != m2.normalized_name:
                continue
            if not _metrics_diverge(m1, m2):
                continue

            is_cross_provider = m1.source_provider != m2.source_provider
            ctype = "cross_provider_mismatch" if is_cross_provider else "conflicting_definition"
            decision = evaluate_definition_precedence(
                {
                    "id": str(m1.id),
                    "status": m1.status,
                    "superseded_by": str(m1.superseded_by) if m1.superseded_by else None,
                },
                {
                    "id": str(m2.id),
                    "status": m2.status,
                    "superseded_by": str(m2.superseded_by) if m2.superseded_by else None,
                },
            )
            if is_cross_provider:
                # Cross-provider divergence always stays open for explicit review unless superseded
                status = "open"
                winning_id = None
                suggestion = (
                    f"Reconcile differing '{m1.name}' metric definitions between "
                    f"'{m1.source_provider}' and '{m2.source_provider}'."
                )
            else:
                status = decision.status
                winning_id = decision.winning_id
                suggestion = decision.explanation

            severity = "high" if status == "open" else "medium"
            pair_ids = sorted([str(m1.id), str(m2.id)])
            detected.append(
                {
                    "conflict_key": f"{ctype}:metric:{pair_ids[0]}:{pair_ids[1]}",
                    "conflict_type": ctype,
                    "severity": severity,
                    "involved_objects": [
                        {
                            "kind": "metric",
                            "id": str(m1.id),
                            "entity_id": str(m1.entity_id) if m1.entity_id else None,
                            "name": m1.display_name,
                            "normalized_name": m1.normalized_name,
                            "status": m1.status,
                            "provider": m1.source_provider,
                            "formula": m1.formula_text,
                            "grain": m1.grain,
                        },
                        {
                            "kind": "metric",
                            "id": str(m2.id),
                            "entity_id": str(m2.entity_id) if m2.entity_id else None,
                            "name": m2.display_name,
                            "normalized_name": m2.normalized_name,
                            "status": m2.status,
                            "provider": m2.source_provider,
                            "formula": m2.formula_text,
                            "grain": m2.grain,
                        },
                    ],
                    "evidence": {
                        "normalized_name": m1.normalized_name,
                        "rule": decision.rule_applied,
                        "formula_a": m1.formula_text,
                        "formula_b": m2.formula_text,
                        "grain_a": m1.grain,
                        "grain_b": m2.grain,
                    },
                    "suggested_resolution": suggestion,
                    "auto_status": status,
                    "auto_winner": winning_id,
                    "auto_notes": decision.explanation if status == "resolved" else None,
                }
            )

    # (a) & (b): Conflicting glossary terms (same name OR overlapping synonyms) + pending updates
    for i in range(len(terms)):
        t1 = terms[i]
        if t1.pending_catalog_updates:
            for prov, cat_val in t1.pending_catalog_updates.items():
                detected.append(
                    {
                        "conflict_key": f"cross_provider_mismatch:pending:{t1.id}:{prov}",
                        "conflict_type": "cross_provider_mismatch",
                        "severity": "medium",
                        "involved_objects": [
                            {
                                "kind": "glossary_term",
                                "id": str(t1.id),
                                "entity_id": str(t1.entity_id) if t1.entity_id else None,
                                "name": t1.name,
                                "normalized_name": t1.normalized_name,
                                "status": t1.status,
                                "provider": "local",
                            }
                        ],
                        "evidence": {
                            "normalized_name": t1.normalized_name,
                            "local_description": t1.description,
                            "catalog_provider": prov,
                            "catalog_description": cat_val.get("description"),
                        },
                        "suggested_resolution": (
                            f"Review local edit on '{t1.name}' vs incoming '{prov}' definition."
                        ),
                        "auto_status": "open",
                        "auto_winner": None,
                        "auto_notes": None,
                    }
                )

        for j in range(i + 1, len(terms)):
            t2 = terms[j]
            if t1.status == "deprecated" or t2.status == "deprecated":
                continue
            overlap = _term_alias_set(t1) & _term_alias_set(t2)
            if not overlap or not _terms_diverge(t1, t2):
                continue

            is_cross_provider = t1.source_provider != t2.source_provider
            ctype = "cross_provider_mismatch" if is_cross_provider else "conflicting_definition"
            decision = evaluate_definition_precedence(
                {
                    "id": str(t1.id),
                    "status": t1.status,
                    "superseded_by": str(t1.superseded_by) if t1.superseded_by else None,
                },
                {
                    "id": str(t2.id),
                    "status": t2.status,
                    "superseded_by": str(t2.superseded_by) if t2.superseded_by else None,
                },
            )
            status = "open" if is_cross_provider else decision.status
            winning_id = None if is_cross_provider else decision.winning_id
            pair_ids = sorted([str(t1.id), str(t2.id)])
            detected.append(
                {
                    "conflict_key": f"{ctype}:glossary:{pair_ids[0]}:{pair_ids[1]}",
                    "conflict_type": ctype,
                    "severity": "high" if status == "open" else "medium",
                    "involved_objects": [
                        {
                            "kind": "glossary_term",
                            "id": str(t1.id),
                            "entity_id": str(t1.entity_id) if t1.entity_id else None,
                            "name": t1.name,
                            "normalized_name": t1.normalized_name,
                            "status": t1.status,
                            "provider": t1.source_provider,
                            "description": t1.description,
                        },
                        {
                            "kind": "glossary_term",
                            "id": str(t2.id),
                            "entity_id": str(t2.entity_id) if t2.entity_id else None,
                            "name": t2.name,
                            "normalized_name": t2.normalized_name,
                            "status": t2.status,
                            "provider": t2.source_provider,
                            "description": t2.description,
                        },
                    ],
                    "evidence": {
                        "overlapping_aliases": sorted(overlap),
                        "rule": decision.rule_applied,
                        "description_a": t1.description,
                        "description_b": t2.description,
                    },
                    "suggested_resolution": decision.explanation,
                    "auto_status": status,
                    "auto_winner": winning_id,
                    "auto_notes": decision.explanation if status == "resolved" else None,
                }
            )

    # (c) Deprecated definition still referenced
    deprecated_metric_entity_ids = {
        m.entity_id: m for m in metrics if m.status == "deprecated" and m.entity_id is not None
    }
    deprecated_term_entity_ids = {
        t.entity_id: t for t in terms if t.status == "deprecated" and t.entity_id is not None
    }
    for m in metrics:
        if m.status == "deprecated":
            continue
        for dep_id_str in m.depends_on_metric_ids:
            try:
                dep_m = metrics_by_id.get(UUID(str(dep_id_str)))
            except ValueError:
                dep_m = None
            if dep_m is not None and dep_m.status == "deprecated":
                detected.append(
                    {
                        "conflict_key": f"deprecated_referenced:metric:{dep_m.id}<-{m.id}",
                        "conflict_type": "deprecated_referenced",
                        "severity": "high",
                        "involved_objects": [
                            {
                                "kind": "metric",
                                "id": str(dep_m.id),
                                "entity_id": str(dep_m.entity_id) if dep_m.entity_id else None,
                                "name": dep_m.display_name,
                                "normalized_name": dep_m.normalized_name,
                                "status": dep_m.status,
                            },
                            {
                                "kind": "metric",
                                "id": str(m.id),
                                "entity_id": str(m.entity_id) if m.entity_id else None,
                                "name": m.display_name,
                                "normalized_name": m.normalized_name,
                                "status": m.status,
                            },
                        ],
                        "evidence": {
                            "deprecated_name": dep_m.display_name,
                            "superseded_by": (
                                str(dep_m.superseded_by) if dep_m.superseded_by else None
                            ),
                            "referencing_metric": m.display_name,
                        },
                        "suggested_resolution": (
                            f"Migrate '{m.display_name}' off deprecated '{dep_m.display_name}'."
                        ),
                        "auto_status": "open",
                        "auto_winner": None,
                        "auto_notes": None,
                    }
                )
        for tid_str in m.glossary_term_ids:
            try:
                ref_t = terms_by_id.get(UUID(str(tid_str)))
            except ValueError:
                ref_t = None
            if ref_t is not None and ref_t.status == "deprecated":
                detected.append(
                    {
                        "conflict_key": f"deprecated_referenced:term:{ref_t.id}<-{m.id}",
                        "conflict_type": "deprecated_referenced",
                        "severity": "high",
                        "involved_objects": [
                            {
                                "kind": "glossary_term",
                                "id": str(ref_t.id),
                                "entity_id": str(ref_t.entity_id) if ref_t.entity_id else None,
                                "name": ref_t.name,
                                "status": ref_t.status,
                            },
                            {
                                "kind": "metric",
                                "id": str(m.id),
                                "entity_id": str(m.entity_id) if m.entity_id else None,
                                "name": m.display_name,
                                "status": m.status,
                            },
                        ],
                        "evidence": {
                            "deprecated_term": ref_t.name,
                            "referencing_metric": m.display_name,
                        },
                        "suggested_resolution": (
                            f"Update '{m.display_name}' to use a non-deprecated glossary term."
                        ),
                        "auto_status": "open",
                        "auto_winner": None,
                        "auto_notes": None,
                    }
                )

    for rel in relationships:
        is_dep_metric = rel.target_id in deprecated_metric_entity_ids
        is_dep_term = rel.target_id in deprecated_term_entity_ids
        if is_dep_metric or is_dep_term:
            src_ent = entities_by_id.get(rel.source_id)
            if src_ent is None:
                continue
            target_obj = deprecated_metric_entity_ids.get(
                rel.target_id
            ) or deprecated_term_entity_ids.get(rel.target_id)
            if target_obj is None:
                continue
            dep_kind = "metric" if is_dep_metric else "glossary_term"
            key = f"deprecated_referenced:cg:{target_obj.id}<-{src_ent.id}"
            seen_already = any(d["conflict_key"] == key for d in detected)
            if not seen_already and src_ent.id != target_obj.entity_id:
                # Only trigger if source is not also deprecated
                src_metric = next((mm for mm in metrics if mm.entity_id == src_ent.id), None)
                if src_metric is not None and src_metric.status == "deprecated":
                    continue
                detected.append(
                    {
                        "conflict_key": key,
                        "conflict_type": "deprecated_referenced",
                        "severity": "high",
                        "involved_objects": [
                            {
                                "kind": dep_kind,
                                "id": str(target_obj.id),
                                "entity_id": str(rel.target_id),
                                "name": target_obj.name,
                                "status": target_obj.status,
                            },
                            {
                                "kind": src_ent.type,
                                "id": str(src_ent.id),
                                "entity_id": str(src_ent.id),
                                "name": src_ent.qualified_name,
                                "status": src_ent.status,
                            },
                        ],
                        "evidence": {"relationship_type": rel.type},
                        "suggested_resolution": (
                            f"Remove or migrate '{src_ent.qualified_name}' reference to deprecated "
                            f"'{target_obj.name}'."
                        ),
                        "auto_status": "open",
                        "auto_winner": None,
                        "auto_notes": None,
                    }
                )

    # (d) Metric without owner & (e) Approved metric whose source dataset is stale/removed
    for m in metrics:
        if m.status != "deprecated" and m.owner_id is None:
            detected.append(
                {
                    "conflict_key": f"missing_owner:metric:{m.id}",
                    "conflict_type": "missing_owner",
                    "severity": "medium",
                    "involved_objects": [
                        {
                            "kind": "metric",
                            "id": str(m.id),
                            "entity_id": str(m.entity_id) if m.entity_id else None,
                            "name": m.display_name,
                            "normalized_name": m.normalized_name,
                            "status": m.status,
                        }
                    ],
                    "evidence": {"metric_name": m.display_name, "status": m.status},
                    "suggested_resolution": (
                        f"Assign an owner team or steward to '{m.display_name}' before approval."
                    ),
                    "auto_status": "open",
                    "auto_winner": None,
                    "auto_notes": None,
                }
            )

        if m.status == "approved":
            for src in sources_by_metric.get(m.id, []):
                ds_ent = (
                    entities_by_id.get(src.dataset_entity_id) if src.dataset_entity_id else None
                )
                is_stale = ds_ent is not None and (
                    ds_ent.status in ("stale", "removed") or ds_ent.is_stale
                )
                if is_stale:
                    detected.append(
                        {
                            "conflict_key": f"stale_source:metric:{m.id}:ds:{ds_ent.id}",
                            "conflict_type": "stale_source",
                            "severity": "high",
                            "involved_objects": [
                                {
                                    "kind": "metric",
                                    "id": str(m.id),
                                    "entity_id": str(m.entity_id) if m.entity_id else None,
                                    "name": m.display_name,
                                    "normalized_name": m.normalized_name,
                                    "status": m.status,
                                },
                                {
                                    "kind": "dataset",
                                    "id": str(ds_ent.id),
                                    "entity_id": str(ds_ent.id),
                                    "name": ds_ent.qualified_name,
                                    "status": ds_ent.status,
                                },
                            ],
                            "evidence": {
                                "metric_name": m.display_name,
                                "source_dataset": ds_ent.qualified_name,
                                "dataset_status": ds_ent.status,
                            },
                            "suggested_resolution": (
                                f"Re-sync or replace stale source dataset "
                                f"'{ds_ent.qualified_name}' used by approved metric "
                                f"'{m.display_name}'."
                            ),
                            "auto_status": "open",
                            "auto_winner": None,
                            "auto_notes": None,
                        }
                    )

    # Persist / sync conflict records idempotently (respecting human resolution/acceptance)
    existing_conflicts = {
        c.conflict_key: c for c in (await session.scalars(select(GovConflict))).all()
    }
    seen_keys: set[str] = set()
    now = datetime.now(UTC)

    for item in detected:
        ckey = item["conflict_key"]
        seen_keys.add(ckey)
        rec = existing_conflicts.get(ckey)
        if rec is None:
            rec = GovConflict(
                conflict_key=ckey,
                conflict_type=item["conflict_type"],
                severity=item["severity"],
                involved_objects=item["involved_objects"],
                evidence=item["evidence"],
                suggested_resolution=item["suggested_resolution"],
                status=item["auto_status"],
                winning_object_id=item["auto_winner"],
                resolution_notes=item["auto_notes"],
                resolved_at=now if item["auto_status"] == "resolved" else None,
            )
            session.add(rec)
            existing_conflicts[ckey] = rec
        else:
            rec.severity = item["severity"]
            rec.involved_objects = item["involved_objects"]
            rec.evidence = item["evidence"]
            rec.suggested_resolution = item["suggested_resolution"]
            if rec.status not in ("resolved", "accepted"):
                rec.status = item["auto_status"]
                rec.winning_object_id = item["auto_winner"]
                if item["auto_status"] == "resolved" and rec.resolved_at is None:
                    rec.resolved_at = now
                    rec.resolution_notes = item["auto_notes"]

    # Auto-close stale open conflicts whose underlying condition disappeared
    for ckey, rec in existing_conflicts.items():
        if ckey not in seen_keys and rec.status == "open":
            rec.status = "resolved"
            rec.resolved_at = now
            rec.resolution_notes = rec.resolution_notes or "Condition no longer present."

    await session.flush()
    return sorted(
        existing_conflicts.values(),
        key=lambda c: (0 if c.status == "open" else 1, c.conflict_type, c.conflict_key),
    )
