"""Idempotent seeder for Phase 5 demo semantics, governance rules, and conflict test cases."""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

if "/app" not in sys.path and Path("/app/app").is_dir():
    sys.path.insert(0, "/app")

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity
from app.core.config import get_settings
from app.db.session import create_engine, create_session_factory
from app.governance.conflicts import detect_all_conflicts
from app.governance.graph_sync import (
    sync_glossary_term_to_graph,
    sync_metric_to_graph,
    sync_owner_to_graph,
    sync_policy_to_graph,
    upsert_cg_node,
)
from app.governance.models import (
    GovApprovalHistory,
    GovClassification,
    GovGlossaryTerm,
    GovMetric,
    GovMetricSource,
    GovOwner,
    GovPolicy,
)

NS = uuid.UUID("7f3b5f0c-9a91-4d1c-8d43-5c8b2c4e1234")


def _det_id(key: str) -> uuid.UUID:
    return uuid.uuid5(NS, key)


async def _ensure_owner(
    session: AsyncSession,
    *,
    key: str,
    name: str,
    owner_type: str = "team",
    role: str = "owner",
    contact: str | None = None,
) -> GovOwner:
    norm = " ".join(name.strip().lower().split())
    owner = await session.scalar(select(GovOwner).where(GovOwner.normalized_name == norm))
    if owner is None:
        owner = GovOwner(
            id=_det_id(f"owner:{key}"),
            name=name,
            normalized_name=norm,
            display_name=name,
            owner_type=owner_type,
            role=role,
            contact=contact,
            source_provider="local",
            field_origins={"display_name": "local", "contact": "local"},
        )
        session.add(owner)
    else:
        owner.display_name = name
        owner.owner_type = owner_type
        owner.role = role
        owner.contact = contact
    await session.flush()
    await sync_owner_to_graph(session, owner)
    return owner


async def _ensure_term(
    session: AsyncSession,
    *,
    key: str,
    name: str,
    description: str,
    synonyms: list[str],
    status: str,
    owner_id: uuid.UUID | None,
    source_provider: str = "local",
    linked_dataset_keys: list[str] | None = None,
) -> GovGlossaryTerm:
    tid = _det_id(f"term:{key}")
    term = await session.get(GovGlossaryTerm, tid)
    now = datetime.now(UTC)
    if term is None:
        term = GovGlossaryTerm(
            id=tid,
            name=name,
            normalized_name=" ".join(name.strip().lower().split()),
            glossary_name="Business Glossary",
            description=description,
            synonyms=synonyms,
            linked_dataset_keys=linked_dataset_keys or [],
            status=status,
            owner_id=owner_id,
            source_provider=source_provider,
            approved_by="data-steward" if status == "approved" else None,
            approved_at=now if status == "approved" else None,
            field_origins={"description": source_provider, "synonyms": source_provider},
        )
        session.add(term)
        session.add(
            GovApprovalHistory(
                object_kind="glossary_term",
                object_id=tid,
                from_status=None,
                to_status=status,
                changed_by="seed_semantics",
                comment="Seeded demo glossary term",
            )
        )
    else:
        term.name = name
        term.description = description
        term.synonyms = synonyms
        term.linked_dataset_keys = linked_dataset_keys or []
        term.status = status
        term.owner_id = owner_id
        term.source_provider = source_provider
        term.pending_catalog_updates = {}
    await session.flush()
    await sync_glossary_term_to_graph(session, term)
    return term


async def _ensure_metric(
    session: AsyncSession,
    *,
    key: str,
    name: str,
    display_name: str,
    description: str,
    formula_text: str,
    sql_expression: str,
    grain: str,
    time_dimension: str,
    unit: str,
    domain: str,
    status: str,
    owner_id: uuid.UUID | None,
    sources: list[tuple[str, str | None]],
    glossary_term_ids: list[uuid.UUID] | None = None,
    depends_on_metric_ids: list[uuid.UUID] | None = None,
    superseded_by: uuid.UUID | None = None,
    source_provider: str = "local",
) -> GovMetric:
    mid = _det_id(f"metric:{key}")
    metric = await session.get(GovMetric, mid)
    now = datetime.now(UTC)
    if metric is None:
        metric = GovMetric(
            id=mid,
            name=name,
            normalized_name=" ".join(name.strip().lower().split()),
            display_name=display_name,
            description=description,
            formula_text=formula_text,
            sql_expression=sql_expression,
            sql_dialect="postgresql",
            grain=grain,
            time_dimension=time_dimension,
            unit=unit,
            domain=domain,
            status=status,
            owner_id=owner_id,
            glossary_term_ids=[str(x) for x in (glossary_term_ids or [])],
            depends_on_metric_ids=[str(x) for x in (depends_on_metric_ids or [])],
            approved_by="finance-lead" if status == "approved" else None,
            approved_at=now if status == "approved" else None,
            superseded_by=superseded_by,
            source_provider=source_provider,
            field_origins={"formula_text": source_provider},
        )
        session.add(metric)
        session.add(
            GovApprovalHistory(
                object_kind="metric",
                object_id=mid,
                from_status=None,
                to_status=status,
                changed_by="seed_semantics",
                comment="Seeded demo metric",
            )
        )
    else:
        metric.display_name = display_name
        metric.description = description
        metric.formula_text = formula_text
        metric.sql_expression = sql_expression
        metric.grain = grain
        metric.time_dimension = time_dimension
        metric.unit = unit
        metric.domain = domain
        metric.status = status
        metric.owner_id = owner_id
        metric.glossary_term_ids = [str(x) for x in (glossary_term_ids or [])]
        metric.depends_on_metric_ids = [str(x) for x in (depends_on_metric_ids or [])]
        metric.superseded_by = superseded_by
        metric.source_provider = source_provider
    await session.flush()

    existing_srcs = list(
        (
            await session.scalars(select(GovMetricSource).where(GovMetricSource.metric_id == mid))
        ).all()
    )
    existing_map = {(s.dataset_qualified_name, s.column_name): s for s in existing_srcs}
    src_rows: list[GovMetricSource] = []
    for ds_qn, col_name in sources:
        norm_ds = ds_qn.strip().lower()
        norm_col = col_name.strip().lower() if col_name else None
        srow = existing_map.get((norm_ds, norm_col))
        if srow is None:
            srow = GovMetricSource(
                id=_det_id(f"metricsrc:{key}:{norm_ds}:{norm_col}"),
                metric_id=mid,
                dataset_qualified_name=norm_ds,
                column_name=norm_col,
                role="input",
            )
            session.add(srow)
        src_rows.append(srow)
    await session.flush()
    await sync_metric_to_graph(session, metric, src_rows)
    return metric


async def seed_all(session: AsyncSession) -> dict[str, int]:
    """Seed all Phase 5 governance objects, test cases, and conflict records idempotently."""
    analytics_team = await _ensure_owner(
        session, key="analytics", name="Analytics Team", contact="analytics@contextiq.local"
    )
    finance_team = await _ensure_owner(
        session, key="finance", name="Finance Team", contact="finance@contextiq.local"
    )
    sales_ops = await _ensure_owner(
        session, key="sales_ops", name="Sales Ops", contact="sales-ops@contextiq.local"
    )
    governance_team = await _ensure_owner(
        session,
        key="governance",
        name="Data Governance",
        role="steward",
        contact="governance@contextiq.local",
    )

    # Deliberate Test Case (1): Active User — 30-day (approved) vs 28-day (draft)
    active_user_30d = await _ensure_term(
        session,
        key="active_user_30d",
        name="Active User",
        description="Distinct customer who generated at least one product event in the period.",
        synonyms=["MAU Eligible User", "Monthly Active Customer"],
        status="approved",
        owner_id=analytics_team.id,
        source_provider="local",
        linked_dataset_keys=["dataset:analytics.fact_user_activity"],
    )
    await _ensure_term(
        session,
        key="active_user_28d",
        name="Active User",
        description="Distinct customer with >= 1 event in trailing 28 days.",
        synonyms=["MAU Eligible User"],
        status="draft",
        owner_id=analytics_team.id,
        source_provider="local",
    )

    # Cross-provider mismatch test case: Customer Lifetime Value (openmetadata vs local)
    await _ensure_term(
        session,
        key="clv_om",
        name="Customer Lifetime Value",
        description="Net present contribution margin over projected customer tenure.",
        synonyms=["CLV", "LTV"],
        status="approved",
        owner_id=finance_team.id,
        source_provider="openmetadata",
        linked_dataset_keys=["dataset:analytics.customer_ltv"],
    )
    await _ensure_term(
        session,
        key="clv_local",
        name="Customer Lifetime Value",
        description="Total historical completed gross order spend per customer.",
        synonyms=["CLV"],
        status="approved",
        owner_id=analytics_team.id,
        source_provider="local",
        linked_dataset_keys=["dataset:analytics.customer_ltv"],
    )

    # Standard Metrics + Deliberate Test Case (2): Revenue Gross vs Net (both approved -> OPEN)
    await _ensure_metric(
        session,
        key="mau",
        name="Monthly Active Users",
        display_name="Monthly Active Users",
        description="Count of distinct active users per calendar month.",
        formula_text="COUNT(DISTINCT user_id) over active sessions in calendar month",
        sql_expression="SELECT month_start, COUNT(DISTINCT customer_id) FROM analytics.fact_user_activity GROUP BY 1",
        grain="monthly",
        time_dimension="activity_date",
        unit="users",
        domain="Growth",
        status="approved",
        owner_id=analytics_team.id,
        sources=[("analytics.fact_user_activity", None)],
        glossary_term_ids=[active_user_30d.id],
    )
    await _ensure_metric(
        session,
        key="revenue_net",
        name="Revenue",
        display_name="Revenue (Net)",
        description="Net recognized order revenue after discounts and refunds.",
        formula_text="SUM(order_total - discount_amount - refund_amount)",
        sql_expression="SELECT SUM(net_amount) FROM analytics.fct_orders",
        grain="daily",
        time_dimension="order_date",
        unit="USD",
        domain="Finance",
        status="approved",
        owner_id=finance_team.id,
        sources=[("analytics.fct_orders", None)],
    )
    await _ensure_metric(
        session,
        key="revenue_gross",
        name="Revenue",
        display_name="Revenue (Gross)",
        description="Gross booked order value prior to refunds or promotional discounts.",
        formula_text="SUM(gross_order_amount)",
        sql_expression="SELECT SUM(total_amount) FROM core.orders",
        grain="daily",
        time_dimension="created_at",
        unit="USD",
        domain="Sales",
        status="approved",
        owner_id=sales_ops.id,
        sources=[("core.orders", None)],
    )
    await _ensure_metric(
        session,
        key="aov",
        name="Average Order Value",
        display_name="Average Order Value",
        description="Mean net revenue per completed order.",
        formula_text="SUM(net_amount) / COUNT(DISTINCT order_id)",
        sql_expression="SELECT SUM(net_amount) / NULLIF(COUNT(DISTINCT order_id), 0) FROM analytics.fct_orders",
        grain="order",
        time_dimension="order_date",
        unit="USD",
        domain="Finance",
        status="approved",
        owner_id=finance_team.id,
        sources=[("analytics.fct_orders", None)],
    )
    await _ensure_metric(
        session,
        key="conversion_rate",
        name="Conversion Rate",
        display_name="Conversion Rate",
        description="Share of active users who place at least one order.",
        formula_text="COUNT(DISTINCT purchasing_users) / COUNT(DISTINCT active_users)",
        sql_expression="SELECT COUNT(DISTINCT customer_id) FROM analytics.fct_orders",
        grain="monthly",
        time_dimension="order_date",
        unit="ratio",
        domain="Growth",
        status="draft",
        owner_id=analytics_team.id,
        sources=[("analytics.fact_user_activity", None), ("analytics.fct_orders", None)],
    )

    # Deliberate Test Case (3): Deprecated metric DAU v1 + active reference triggering deprecated_referenced
    dau_v2 = await _ensure_metric(
        session,
        key="dau_v2",
        name="Daily Active Users",
        display_name="Daily Active Users v2",
        description="Daily distinct active users computed from curated activity table.",
        formula_text="COUNT(DISTINCT customer_id) per UTC day",
        sql_expression="SELECT activity_date, COUNT(DISTINCT customer_id) FROM analytics.fact_user_activity GROUP BY 1",
        grain="daily",
        time_dimension="activity_date",
        unit="users",
        domain="Growth",
        status="approved",
        owner_id=analytics_team.id,
        sources=[("analytics.fact_user_activity", None)],
    )
    dau_v1 = await _ensure_metric(
        session,
        key="dau_v1",
        name="Daily Active Users v1",
        display_name="Daily Active Users v1",
        description="Legacy raw-event DAU metric (superseded by v2).",
        formula_text="COUNT(DISTINCT user_id) from raw_events",
        sql_expression="SELECT DATE(event_time), COUNT(DISTINCT customer_id) FROM raw.raw_events GROUP BY 1",
        grain="daily",
        time_dimension="event_time",
        unit="users",
        domain="Growth",
        status="deprecated",
        owner_id=analytics_team.id,
        sources=[("raw.raw_events", None)],
        superseded_by=dau_v2.id,
    )
    await _ensure_metric(
        session,
        key="stickiness_ratio",
        name="DAU MAU Stickiness",
        display_name="DAU/MAU Stickiness",
        description="Engagement ratio still pointing to deprecated DAU v1.",
        formula_text="Daily Active Users v1 / Monthly Active Users",
        sql_expression="SELECT 0.25",
        grain="monthly",
        time_dimension="activity_date",
        unit="ratio",
        domain="Growth",
        status="draft",
        owner_id=analytics_team.id,
        sources=[("analytics.fact_user_activity", None)],
        depends_on_metric_ids=[dau_v1.id],
    )

    # Deliberate Test Case (4): Metric with no owner
    await _ensure_metric(
        session,
        key="unowned_bounce",
        name="Session Bounce Rate",
        display_name="Session Bounce Rate",
        description="Draft metric intentionally created without an assigned owner.",
        formula_text="single_event_sessions / total_sessions",
        sql_expression="SELECT 0.42",
        grain="session",
        time_dimension="event_time",
        unit="ratio",
        domain="Product",
        status="draft",
        owner_id=None,
        sources=[("raw.raw_events", None)],
    )

    # Deliberate stale-source test case (5th conflict type: stale_source)
    await upsert_cg_node(
        session,
        entity_type="dataset",
        name="checkout_events_v1",
        qualified_name="legacy.checkout_events_v1",
        canonical_key="dataset:legacy.checkout_events_v1",
        description="Retired legacy checkout table marked stale.",
        attributes={"retired": True},
        provider="governance",
        provider_asset_id="legacy.checkout_events_v1",
        status="stale",
    )
    await _ensure_metric(
        session,
        key="legacy_checkout_conv",
        name="Legacy Checkout Conversion",
        display_name="Legacy Checkout Conversion",
        description="Approved metric backed by stale legacy.checkout_events_v1 table.",
        formula_text="completed_checkouts / initiated_checkouts",
        sql_expression="SELECT 0.61",
        grain="daily",
        time_dimension="created_at",
        unit="ratio",
        domain="Commerce",
        status="approved",
        owner_id=analytics_team.id,
        sources=[("legacy.checkout_events_v1", None)],
    )

    # Deliberate Test Case (5): PII Access Policy governing core.customers.email / phone
    for col_name, pii_type in (("email", "email"), ("phone", "phone")):
        col_qn = f"core.customers.{col_name}"
        col_node = await upsert_cg_node(
            session,
            entity_type="column",
            name=col_name,
            qualified_name=col_qn,
            canonical_key=f"column:{col_qn}",
            description=f"Customer {col_name} contact attribute",
            attributes={"pii": True},
            provider="governance",
            provider_asset_id=col_qn,
        )
        cls_row = await session.scalar(
            select(GovClassification).where(
                GovClassification.qualified_name == col_qn,
                GovClassification.source_provider == "governance",
            )
        )
        if cls_row is None:
            session.add(
                GovClassification(
                    id=_det_id(f"class:{col_qn}"),
                    entity_id=col_node.id,
                    qualified_name=col_qn,
                    sensitivity_class="pii",
                    pii_type=pii_type,
                    inferred=False,
                    confidence=1.0,
                    source_provider="governance",
                    evidence={"source": "seed_semantics"},
                )
            )

    pol_norm = "pii access policy"
    pol = await session.scalar(select(GovPolicy).where(GovPolicy.normalized_name == pol_norm))
    if pol is None:
        pol = GovPolicy(
            id=_det_id("policy:pii_access"),
            name="PII Access Policy",
            normalized_name=pol_norm,
            sensitivity_class="pii",
            rule_text=(
                "Restrict unmasked reads on core.customers.email and core.customers.phone; "
                "require aggregation or role approval."
            ),
            applies_to_classes=["pii", "email", "phone"],
            applies_to_entities=["column:core.customers.email", "column:core.customers.phone"],
            owner_id=governance_team.id,
            source_provider="local",
            status="approved",
        )
        session.add(pol)
    else:
        pol.applies_to_entities = ["column:core.customers.email", "column:core.customers.phone"]
        pol.applies_to_classes = ["pii", "email", "phone"]
        pol.owner_id = governance_team.id
    await session.flush()
    await sync_policy_to_graph(session, pol)

    conflicts = await detect_all_conflicts(session)
    await session.commit()

    by_type: dict[str, int] = {}
    for c in conflicts:
        by_type[c.conflict_type] = by_type.get(c.conflict_type, 0) + 1
    return by_type


async def _run() -> int:
    settings = get_settings()
    engine = create_engine(settings.DATABASE_URL)
    sf = create_session_factory(engine)
    try:
        async with sf() as session:
            summary = await seed_all(session)
            print("Seeded Phase 5 semantics & governance successfully.")
            print("Detected conflict counts by type:", summary)
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
