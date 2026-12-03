"""Orchestration service for ContextIQ business semantics, approvals, and governance."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity
from app.governance.conflicts import detect_all_conflicts
from app.governance.graph_sync import (
    sync_glossary_term_to_graph,
    sync_metric_to_graph,
    sync_owner_to_graph,
    sync_policy_to_graph,
)
from app.governance.importer import import_from_metadata_adapter
from app.governance.models import (
    GovApprovalHistory,
    GovConflict,
    GovGlossaryTerm,
    GovMetric,
    GovMetricSource,
    GovOwner,
    GovPolicy,
)
from app.governance.schemas import (
    ApprovalHistoryResponse,
    CatalogImportResponse,
    ConflictResolveRequest,
    ConflictResponse,
    GlossaryTermCreate,
    GlossaryTermResponse,
    GlossaryTermUpdate,
    GovernanceReport,
    MetricCreate,
    MetricResponse,
    MetricSourceResponse,
    MetricUpdate,
    OwnerCreate,
    OwnerResponse,
    PolicyCreate,
    PolicyResponse,
    StatusTransitionRequest,
)
from app.governance.validation import validate_context
from app.metadata.base.adapter import MetadataAdapter
from app.metadata.providers.factory import MetadataProviderFactory
from app.metadata.providers.models import MetadataProviderConfig

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"in_review", "approved", "deprecated"},
    "in_review": {"draft", "approved", "deprecated"},
    "approved": {"deprecated"},
    "deprecated": {"draft"},
}


class GovernanceError(Exception):
    """Base error for governance validation and workflow rules."""


class InvalidStatusTransitionError(GovernanceError):
    """Raised when a status transition violates governance lifecycle rules."""


class GovernanceNotFoundError(GovernanceError):
    """Raised when a requested governance entity does not exist."""


def _norm(val: str) -> str:
    return " ".join(val.strip().lower().split())


def validate_transition_rules(
    *,
    object_kind: str,
    from_status: str,
    to_status: str,
    has_owner: bool,
    has_sources: bool = True,
    formula_text: str | None = None,
) -> None:
    """Enforce deterministic lifecycle transitions and approval prerequisites."""
    if from_status == to_status:
        raise InvalidStatusTransitionError(f"{object_kind} is already in status '{to_status}'.")
    allowed = ALLOWED_TRANSITIONS.get(from_status, set())
    if to_status not in allowed:
        raise InvalidStatusTransitionError(
            f"Transition '{from_status}' -> '{to_status}' is not allowed for {object_kind}."
        )
    if to_status == "approved":
        if not has_owner:
            raise InvalidStatusTransitionError(
                f"Cannot approve {object_kind}: an owner must be assigned first."
            )
        if object_kind == "metric":
            if not has_sources:
                raise InvalidStatusTransitionError(
                    "Cannot approve metric: at least one source dataset or column is required."
                )
            if not (formula_text and formula_text.strip()):
                raise InvalidStatusTransitionError(
                    "Cannot approve metric: non-empty formula_text is required."
                )


class GovernanceService:
    """Coordinates governance CRUD, approval transitions, catalog imports, and validation."""

    def __init__(self, metadata_factory: MetadataProviderFactory) -> None:
        self.metadata_factory = metadata_factory

    # --- Owners ---
    async def upsert_owner(self, session: AsyncSession, payload: OwnerCreate) -> OwnerResponse:
        """Create or update an owner/steward and sync to CECG."""
        norm_name = _norm(payload.name)
        owner = await session.scalar(select(GovOwner).where(GovOwner.normalized_name == norm_name))
        if owner is None:
            owner = GovOwner(
                name=payload.name.strip(),
                normalized_name=norm_name,
                display_name=payload.display_name or payload.name.strip(),
                owner_type=payload.owner_type,
                role=payload.role,
                contact=payload.contact,
                source_provider="local",
                field_origins={"display_name": "local", "contact": "local"},
            )
            session.add(owner)
        else:
            origins = dict(owner.field_origins or {})
            if payload.display_name is not None:
                owner.display_name = payload.display_name
                origins["display_name"] = "local"
            if payload.contact is not None:
                owner.contact = payload.contact
                origins["contact"] = "local"
            owner.owner_type = payload.owner_type
            owner.role = payload.role
            owner.field_origins = origins
        await session.flush()
        await sync_owner_to_graph(session, owner)
        await session.commit()
        await session.refresh(owner)
        return OwnerResponse.model_validate(owner)

    async def list_owners(self, session: AsyncSession) -> list[OwnerResponse]:
        """List all owners and stewards."""
        rows = (await session.scalars(select(GovOwner).order_by(GovOwner.name))).all()
        return [OwnerResponse.model_validate(r) for r in rows]

    # --- Glossary ---
    async def create_glossary_term(
        self,
        session: AsyncSession,
        payload: GlossaryTermCreate,
        changed_by: str = "system",
    ) -> GlossaryTermResponse:
        """Create a glossary term, record approval history, link graph, and run conflicts."""
        if payload.status == "approved" and payload.owner_id is None:
            raise InvalidStatusTransitionError(
                "Cannot create glossary_term directly as approved without owner_id."
            )
        norm = _norm(payload.name)
        origins: dict[str, str] = {}
        if payload.description:
            origins["description"] = payload.source_provider
        if payload.synonyms:
            origins["synonyms"] = payload.source_provider

        term = GovGlossaryTerm(
            name=payload.name.strip(),
            normalized_name=norm,
            glossary_name=payload.glossary_name,
            description=payload.description,
            synonyms=list(payload.synonyms),
            related_term_ids=[str(tid) for tid in payload.related_term_ids],
            linked_dataset_keys=list(payload.linked_dataset_keys),
            status=payload.status,
            owner_id=payload.owner_id,
            source_provider=payload.source_provider,
            approved_by=changed_by if payload.status == "approved" else None,
            approved_at=datetime.now(UTC) if payload.status == "approved" else None,
            field_origins=origins,
        )
        session.add(term)
        await session.flush()
        session.add(
            GovApprovalHistory(
                object_kind="glossary_term",
                object_id=term.id,
                from_status=None,
                to_status=term.status,
                changed_by=changed_by,
                comment="Initial creation",
            )
        )
        await sync_glossary_term_to_graph(session, term)
        await detect_all_conflicts(session)
        await session.commit()
        await session.refresh(term)
        return GlossaryTermResponse.model_validate(term)

    async def update_glossary_term(
        self,
        session: AsyncSession,
        term_id: UUID,
        payload: GlossaryTermUpdate,
    ) -> GlossaryTermResponse:
        """Update glossary term locally (marking edited fields origin='local')."""
        term = await session.get(GovGlossaryTerm, term_id)
        if term is None:
            raise GovernanceNotFoundError(f"Glossary term '{term_id}' not found")
        origins = dict(term.field_origins or {})
        if payload.description is not None:
            term.description = payload.description
            origins["description"] = "local"
        if payload.synonyms is not None:
            term.synonyms = list(payload.synonyms)
            origins["synonyms"] = "local"
        if payload.related_term_ids is not None:
            term.related_term_ids = [str(x) for x in payload.related_term_ids]
        if payload.linked_dataset_keys is not None:
            term.linked_dataset_keys = list(payload.linked_dataset_keys)
        if payload.owner_id is not None:
            term.owner_id = payload.owner_id
            origins["owner"] = "local"
        term.field_origins = origins
        await sync_glossary_term_to_graph(session, term)
        await detect_all_conflicts(session)
        await session.commit()
        await session.refresh(term)
        return GlossaryTermResponse.model_validate(term)

    async def list_glossary_terms(
        self,
        session: AsyncSession,
        q: str | None = None,
        status: str | None = None,
    ) -> list[GlossaryTermResponse]:
        """List glossary terms with optional query and status filters."""
        stmt = select(GovGlossaryTerm).order_by(GovGlossaryTerm.name, GovGlossaryTerm.created_at)
        if status:
            stmt = stmt.where(GovGlossaryTerm.status == status)
        rows = list((await session.scalars(stmt)).all())
        if q:
            needle = q.strip().lower()
            rows = [
                r
                for r in rows
                if needle in r.name.lower()
                or (r.description and needle in r.description.lower())
                or any(needle in s.lower() for s in (r.synonyms or []))
            ]
        return [GlossaryTermResponse.model_validate(r) for r in rows]

    async def transition_glossary_status(
        self,
        session: AsyncSession,
        term_id: UUID,
        payload: StatusTransitionRequest,
    ) -> GlossaryTermResponse:
        """Transition a glossary term's approval status with validation and audit history."""
        term = await session.get(GovGlossaryTerm, term_id)
        if term is None:
            raise GovernanceNotFoundError(f"Glossary term '{term_id}' not found")

        validate_transition_rules(
            object_kind="glossary_term",
            from_status=term.status,
            to_status=payload.to_status,
            has_owner=term.owner_id is not None,
        )
        old_status = term.status
        term.status = payload.to_status
        if payload.superseded_by is not None:
            term.superseded_by = payload.superseded_by
        if payload.to_status == "approved":
            term.approved_by = payload.changed_by
            term.approved_at = datetime.now(UTC)
            term.version += 1

        session.add(
            GovApprovalHistory(
                object_kind="glossary_term",
                object_id=term.id,
                from_status=old_status,
                to_status=payload.to_status,
                changed_by=payload.changed_by,
                comment=payload.comment,
            )
        )
        await sync_glossary_term_to_graph(session, term)
        await detect_all_conflicts(session)
        await session.commit()
        await session.refresh(term)
        return GlossaryTermResponse.model_validate(term)

    # --- Metrics ---
    async def create_metric(
        self,
        session: AsyncSession,
        payload: MetricCreate,
        changed_by: str = "system",
    ) -> MetricResponse:
        """Create a business metric, link sources & glossary terms, and scan conflicts."""
        if payload.status == "approved":
            validate_transition_rules(
                object_kind="metric",
                from_status="draft",
                to_status="approved",
                has_owner=payload.owner_id is not None,
                has_sources=len(payload.sources) > 0,
                formula_text=payload.formula_text,
            )

        norm = _norm(payload.name)
        metric = GovMetric(
            name=payload.name.strip(),
            normalized_name=norm,
            display_name=(payload.display_name or payload.name).strip(),
            description=payload.description,
            formula_text=payload.formula_text.strip(),
            sql_expression=payload.sql_expression,
            sql_dialect=payload.sql_dialect,
            grain=payload.grain,
            time_dimension=payload.time_dimension,
            unit=payload.unit,
            domain=payload.domain,
            status=payload.status,
            version=payload.version,
            source_provider=payload.source_provider,
            owner_id=payload.owner_id,
            steward_id=payload.steward_id,
            glossary_term_ids=[str(x) for x in payload.glossary_term_ids],
            depends_on_metric_ids=[str(x) for x in payload.depends_on_metric_ids],
            approved_by=changed_by if payload.status == "approved" else None,
            approved_at=datetime.now(UTC) if payload.status == "approved" else None,
            superseded_by=payload.superseded_by,
            field_origins={"formula_text": payload.source_provider},
        )
        session.add(metric)
        await session.flush()

        src_rows: list[GovMetricSource] = []
        for s in payload.sources:
            row = GovMetricSource(
                metric_id=metric.id,
                dataset_qualified_name=s.dataset_qualified_name.strip().lower(),
                column_name=s.column_name.strip().lower() if s.column_name else None,
                role=s.role,
            )
            session.add(row)
            src_rows.append(row)
        await session.flush()

        session.add(
            GovApprovalHistory(
                object_kind="metric",
                object_id=metric.id,
                from_status=None,
                to_status=metric.status,
                changed_by=changed_by,
                comment="Initial creation",
            )
        )
        await sync_metric_to_graph(session, metric, src_rows)
        await detect_all_conflicts(session)
        await session.commit()
        return await self.get_metric(session, metric.id)

    async def get_metric(self, session: AsyncSession, metric_id: UUID) -> MetricResponse:
        """Fetch a single metric with its source links."""
        metric = await session.get(GovMetric, metric_id)
        if metric is None:
            raise GovernanceNotFoundError(f"Metric '{metric_id}' not found")
        srcs = list(
            (
                await session.scalars(
                    select(GovMetricSource).where(GovMetricSource.metric_id == metric.id)
                )
            ).all()
        )
        return self._serialize_metric(metric, srcs)

    async def list_metrics(
        self,
        session: AsyncSession,
        q: str | None = None,
        status: str | None = None,
        domain: str | None = None,
    ) -> list[MetricResponse]:
        """List governed business metrics with optional search and status filters."""
        stmt = select(GovMetric).order_by(GovMetric.name, GovMetric.created_at)
        if status:
            stmt = stmt.where(GovMetric.status == status)
        if domain:
            stmt = stmt.where(GovMetric.domain == domain)
        metrics = list((await session.scalars(stmt)).all())
        if q:
            needle = q.strip().lower()
            metrics = [
                m
                for m in metrics
                if needle in m.name.lower()
                or needle in m.display_name.lower()
                or (m.description and needle in m.description.lower())
            ]
        all_srcs = list((await session.scalars(select(GovMetricSource))).all())
        by_mid: dict[UUID, list[GovMetricSource]] = {}
        for s in all_srcs:
            by_mid.setdefault(s.metric_id, []).append(s)
        return [self._serialize_metric(m, by_mid.get(m.id, [])) for m in metrics]

    async def update_metric(
        self,
        session: AsyncSession,
        metric_id: UUID,
        payload: MetricUpdate,
    ) -> MetricResponse:
        """Update metric fields and mark edited fields as local."""
        metric = await session.get(GovMetric, metric_id)
        if metric is None:
            raise GovernanceNotFoundError(f"Metric '{metric_id}' not found")
        origins = dict(metric.field_origins or {})
        for field_name in (
            "display_name",
            "description",
            "formula_text",
            "sql_expression",
            "sql_dialect",
            "grain",
            "time_dimension",
            "unit",
            "domain",
            "owner_id",
            "steward_id",
            "superseded_by",
        ):
            val = getattr(payload, field_name)
            if val is not None:
                setattr(metric, field_name, val)
                origins[field_name] = "local"
        if payload.glossary_term_ids is not None:
            metric.glossary_term_ids = [str(x) for x in payload.glossary_term_ids]
        metric.field_origins = origins
        srcs = list(
            (
                await session.scalars(
                    select(GovMetricSource).where(GovMetricSource.metric_id == metric.id)
                )
            ).all()
        )
        await sync_metric_to_graph(session, metric, srcs)
        await detect_all_conflicts(session)
        await session.commit()
        return await self.get_metric(session, metric.id)

    async def transition_metric_status(
        self,
        session: AsyncSession,
        metric_id: UUID,
        payload: StatusTransitionRequest,
    ) -> MetricResponse:
        """Validate and execute metric status transition with immutable history."""
        metric = await session.get(GovMetric, metric_id)
        if metric is None:
            raise GovernanceNotFoundError(f"Metric '{metric_id}' not found")
        srcs = list(
            (
                await session.scalars(
                    select(GovMetricSource).where(GovMetricSource.metric_id == metric.id)
                )
            ).all()
        )
        validate_transition_rules(
            object_kind="metric",
            from_status=metric.status,
            to_status=payload.to_status,
            has_owner=metric.owner_id is not None,
            has_sources=len(srcs) > 0,
            formula_text=metric.formula_text,
        )
        old_status = metric.status
        metric.status = payload.to_status
        if payload.superseded_by is not None:
            metric.superseded_by = payload.superseded_by
        if payload.to_status == "approved":
            metric.approved_by = payload.changed_by
            metric.approved_at = datetime.now(UTC)
            metric.version += 1

        session.add(
            GovApprovalHistory(
                object_kind="metric",
                object_id=metric.id,
                from_status=old_status,
                to_status=payload.to_status,
                changed_by=payload.changed_by,
                comment=payload.comment,
            )
        )
        await sync_metric_to_graph(session, metric, srcs)
        await detect_all_conflicts(session)
        await session.commit()
        return await self.get_metric(session, metric.id)

    async def list_approval_history(
        self,
        session: AsyncSession,
        object_kind: str,
        object_id: UUID,
    ) -> list[ApprovalHistoryResponse]:
        """List chronological approval history for a governance object."""
        rows = (
            await session.scalars(
                select(GovApprovalHistory)
                .where(
                    GovApprovalHistory.object_kind == object_kind,
                    GovApprovalHistory.object_id == object_id,
                )
                .order_by(desc(GovApprovalHistory.changed_at))
            )
        ).all()
        return [ApprovalHistoryResponse.model_validate(r) for r in rows]

    # --- Policies ---
    async def upsert_policy(self, session: AsyncSession, payload: PolicyCreate) -> PolicyResponse:
        """Create or update a governance policy and link GOVERNED_BY edges in CECG."""
        norm = _norm(payload.name)
        pol = await session.scalar(select(GovPolicy).where(GovPolicy.normalized_name == norm))
        if pol is None:
            pol = GovPolicy(
                name=payload.name.strip(),
                normalized_name=norm,
                sensitivity_class=payload.sensitivity_class,
                rule_text=payload.rule_text,
                applies_to_classes=list(payload.applies_to_classes),
                applies_to_entities=list(payload.applies_to_entities),
                owner_id=payload.owner_id,
                status=payload.status,
                source_provider="local",
            )
            session.add(pol)
        else:
            pol.sensitivity_class = payload.sensitivity_class
            pol.rule_text = payload.rule_text
            pol.applies_to_classes = list(payload.applies_to_classes)
            pol.applies_to_entities = list(payload.applies_to_entities)
            pol.owner_id = payload.owner_id
            pol.status = payload.status
        await session.flush()

        # Also link matching entities by applies_to_classes/entities into CECG
        await sync_policy_to_graph(session, pol)
        # Link policy targets that already exist in CECG
        for target_ref in pol.applies_to_entities:
            cleaned = target_ref.strip().lower()
            node = await session.scalar(
                select(CGEntity).where(
                    (CGEntity.canonical_key == cleaned) | (CGEntity.qualified_name == cleaned)
                )
            )
            if node is not None:
                await sync_policy_to_graph(session, pol)
                break

        await session.commit()
        await session.refresh(pol)
        return PolicyResponse.model_validate(pol)

    async def list_policies(self, session: AsyncSession) -> list[PolicyResponse]:
        """List all governance and classification policies."""
        rows = (await session.scalars(select(GovPolicy).order_by(GovPolicy.name))).all()
        return [PolicyResponse.model_validate(r) for r in rows]

    # --- Conflicts ---
    async def scan_conflicts(self, session: AsyncSession) -> list[ConflictResponse]:
        """Run full conflict detection scan and return all conflict records."""
        rows = await detect_all_conflicts(session)
        await session.commit()
        return [ConflictResponse.model_validate(r) for r in rows]

    async def list_conflicts(
        self,
        session: AsyncSession,
        status: str | None = None,
        conflict_type: str | None = None,
    ) -> list[ConflictResponse]:
        """List conflicts filtered by status or conflict_type."""
        stmt = select(GovConflict).order_by(GovConflict.status, desc(GovConflict.detected_at))
        if status:
            stmt = stmt.where(GovConflict.status == status)
        if conflict_type:
            stmt = stmt.where(GovConflict.conflict_type == conflict_type)
        rows = (await session.scalars(stmt)).all()
        return [ConflictResponse.model_validate(r) for r in rows]

    async def resolve_conflict(
        self,
        session: AsyncSession,
        conflict_id: UUID,
        payload: ConflictResolveRequest,
    ) -> ConflictResponse:
        """Resolve or accept a conflict, optionally marking non-winning metrics superseded."""
        conflict = await session.get(GovConflict, conflict_id)
        if conflict is None:
            raise GovernanceNotFoundError(f"Conflict '{conflict_id}' not found")
        conflict.status = payload.status
        conflict.winning_object_id = payload.winning_object_id
        conflict.resolved_by = payload.resolved_by
        conflict.resolution_notes = payload.resolution_notes
        conflict.resolved_at = datetime.now(UTC)

        # If a winning metric was explicitly selected, mark competing metric superseded
        if payload.status == "resolved" and payload.winning_object_id is not None:
            for obj in conflict.involved_objects or []:
                oid = obj.get("id")
                kind = obj.get("kind")
                if not oid or str(oid) == str(payload.winning_object_id):
                    continue
                if kind == "metric":
                    loser = await session.get(GovMetric, UUID(str(oid)))
                    if loser is not None and loser.status != "deprecated":
                        old_st = loser.status
                        loser.status = "deprecated"
                        loser.superseded_by = payload.winning_object_id
                        session.add(
                            GovApprovalHistory(
                                object_kind="metric",
                                object_id=loser.id,
                                from_status=old_st,
                                to_status="deprecated",
                                changed_by=payload.resolved_by,
                                comment=f"Superseded resolving conflict {conflict.id}",
                            )
                        )
                elif kind == "glossary_term":
                    loser_t = await session.get(GovGlossaryTerm, UUID(str(oid)))
                    if loser_t is not None and loser_t.status != "deprecated":
                        old_st = loser_t.status
                        loser_t.status = "deprecated"
                        loser_t.superseded_by = payload.winning_object_id
                        session.add(
                            GovApprovalHistory(
                                object_kind="glossary_term",
                                object_id=loser_t.id,
                                from_status=old_st,
                                to_status="deprecated",
                                changed_by=payload.resolved_by,
                                comment=f"Superseded resolving conflict {conflict.id}",
                            )
                        )

        await detect_all_conflicts(session)
        await session.commit()
        await session.refresh(conflict)
        return ConflictResponse.model_validate(conflict)

    # --- Catalog Import ---
    async def import_from_provider(
        self,
        session: AsyncSession,
        provider_id: UUID | None = None,
        adapter_override: MetadataAdapter | None = None,
    ) -> CatalogImportResponse:
        """Import glossary terms, owners, and PII tags from OpenMetadata or LocalRegistry."""
        adapter = adapter_override
        owns_adapter = False
        if adapter is None:
            if provider_id is not None:
                cfg = await session.get(MetadataProviderConfig, provider_id)
                if cfg is None:
                    raise GovernanceNotFoundError(f"MetadataProvider '{provider_id}' not found")
                adapter = self.metadata_factory.build_from_config(cfg)
                owns_adapter = True
            else:
                adapter = await self.metadata_factory.resolve_adapter(session)
                owns_adapter = True

        try:
            summary = await import_from_metadata_adapter(session, adapter)
            await detect_all_conflicts(session)
            await session.commit()
            return summary
        finally:
            if owns_adapter:
                await adapter.close()

    # --- Validation ---
    async def validate_entities(
        self,
        session: AsyncSession,
        entities: list[str],
        include_pii_scan: bool = True,
    ) -> GovernanceReport:
        """Run deterministic governance validation on the requested entities."""
        await detect_all_conflicts(session)
        await session.commit()
        return await validate_context(session, entities, include_pii_scan=include_pii_scan)

    @staticmethod
    def _serialize_metric(
        metric: GovMetric,
        srcs: list[GovMetricSource],
    ) -> MetricResponse:
        data = {
            "id": metric.id,
            "entity_id": metric.entity_id,
            "name": metric.name,
            "normalized_name": metric.normalized_name,
            "display_name": metric.display_name,
            "description": metric.description,
            "formula_text": metric.formula_text,
            "sql_expression": metric.sql_expression,
            "sql_dialect": metric.sql_dialect,
            "grain": metric.grain,
            "time_dimension": metric.time_dimension,
            "unit": metric.unit,
            "domain": metric.domain,
            "status": metric.status,
            "version": metric.version,
            "effective_from": metric.effective_from,
            "effective_to": metric.effective_to,
            "source_provider": metric.source_provider,
            "owner_id": metric.owner_id,
            "steward_id": metric.steward_id,
            "glossary_term_ids": metric.glossary_term_ids,
            "depends_on_metric_ids": metric.depends_on_metric_ids,
            "approved_by": metric.approved_by,
            "approved_at": metric.approved_at,
            "superseded_by": metric.superseded_by,
            "field_origins": metric.field_origins,
            "sources": [MetricSourceResponse.model_validate(s) for s in srcs],
            "created_at": metric.created_at,
            "updated_at": metric.updated_at,
        }
        return MetricResponse.model_validate(data)
