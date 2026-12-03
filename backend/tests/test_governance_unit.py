"""Unit & golden tests for governance rules, conflicts, PII classifier, and validate_context."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.governance.conflicts import evaluate_definition_precedence
from app.governance.pii import classify_column_pii
from app.governance.schemas import ConflictResponse
from app.governance.service import InvalidStatusTransitionError, validate_transition_rules
from app.governance.validation import ContextValidationInput, evaluate_context_bundle


# --- Status transition rule tests ---
def test_metric_approval_requires_owner_sources_and_formula() -> None:
    """Cannot approve a metric missing owner, source datasets, or formula."""
    with pytest.raises(InvalidStatusTransitionError, match="owner"):
        validate_transition_rules(
            object_kind="metric",
            from_status="draft",
            to_status="approved",
            has_owner=False,
            has_sources=True,
            formula_text="SUM(amount)",
        )

    with pytest.raises(InvalidStatusTransitionError, match="source dataset"):
        validate_transition_rules(
            object_kind="metric",
            from_status="draft",
            to_status="approved",
            has_owner=True,
            has_sources=False,
            formula_text="SUM(amount)",
        )

    with pytest.raises(InvalidStatusTransitionError, match="formula_text"):
        validate_transition_rules(
            object_kind="metric",
            from_status="draft",
            to_status="approved",
            has_owner=True,
            has_sources=True,
            formula_text="   ",
        )

    with pytest.raises(InvalidStatusTransitionError, match="not allowed"):
        validate_transition_rules(
            object_kind="metric",
            from_status="deprecated",
            to_status="approved",
            has_owner=True,
            has_sources=True,
            formula_text="SUM(amount)",
        )

    # Valid transition succeeds cleanly
    validate_transition_rules(
        object_kind="metric",
        from_status="in_review",
        to_status="approved",
        has_owner=True,
        has_sources=True,
        formula_text="SUM(amount)",
    )


# --- Conflict resolution rules ---
def test_resolution_rules_approved_beats_draft_and_dual_approved_stays_open() -> None:
    """Approved beats draft; superseded loses to newer approved; dual approved stays OPEN."""
    id1, id2 = str(uuid4()), str(uuid4())

    r1 = evaluate_definition_precedence(
        {"id": id1, "status": "approved", "superseded_by": None},
        {"id": id2, "status": "draft", "superseded_by": None},
    )
    assert r1.status == "resolved"
    assert str(r1.winning_id) == id1
    assert r1.rule_applied == "approved_beats_draft"

    r2 = evaluate_definition_precedence(
        {"id": id1, "status": "deprecated", "superseded_by": id2},
        {"id": id2, "status": "approved", "superseded_by": None},
    )
    assert r2.status == "resolved"
    assert str(r2.winning_id) == id2
    assert r2.rule_applied == "superseded_by_newer_approved"

    # Two approved definitions without supersession MUST remain OPEN
    r3 = evaluate_definition_precedence(
        {"id": id1, "status": "approved", "superseded_by": None},
        {"id": id2, "status": "approved", "superseded_by": None},
    )
    assert r3.status == "open"
    assert r3.winning_id is None
    assert r3.rule_applied == "ambiguous_remains_open"


# --- PII classifier ---
@pytest.mark.parametrize(
    ("column", "expected_type"),
    [
        ("customer_email", "email"),
        ("email", "email"),
        ("contact_phone", "phone"),
        ("mobile", "phone"),
        ("full_name", "name"),
        ("first_name", "name"),
        ("client_ip", "ip"),
        ("shipping_address", "address"),
        ("postal_code", "address"),
    ],
)
def test_pii_pattern_classifier_positive(column: str, expected_type: str) -> None:
    """Pattern PII detector flags email, phone, name, ip, and address as inferred."""
    res = classify_column_pii(column, qualified_name=f"core.customers.{column}")
    assert res is not None
    assert res.pii_type == expected_type
    assert res.inferred is True
    assert res.sensitivity_class == "pii"
    assert 0.75 <= res.confidence <= 1.0


def test_pii_pattern_classifier_negative() -> None:
    """Non-PII analytical columns do not produce false-positive PII alerts."""
    assert classify_column_pii("order_total", "core.orders.order_total") is None
    assert classify_column_pii("created_at", "core.orders.created_at") is None
    assert classify_column_pii("product_category", "core.products.product_category") is None


# --- 10 Golden Scenarios for validate_context / evaluate_context_bundle ---
def _make_conflict(ctype: str, severity: str = "high", status: str = "open") -> ConflictResponse:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    return ConflictResponse(
        id=uuid4(),
        conflict_key=f"{ctype}:{uuid4().hex[:6]}",
        conflict_type=ctype,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        involved_objects=[],
        evidence={},
        suggested_resolution="Resolve conflict",
        status=status,  # type: ignore[arg-type]
        winning_object_id=None,
        resolved_by=None,
        resolution_notes=None,
        resolved_at=None,
        detected_at=now,
        updated_at=now,
    )


def test_golden_01_empty_entities_unreliable() -> None:
    """Golden 1: Empty context bundle is unreliable."""
    rep = evaluate_context_bundle([])
    assert rep.authority_level == "unreliable"


def test_golden_02_missing_entity_unreliable() -> None:
    """Golden 2: Missing / unknown entity is unreliable."""
    rep = evaluate_context_bundle([ContextValidationInput(identifier="unknown.table", found=False)])
    assert rep.authority_level == "unreliable"
    assert "not found" in rep.reasons[0]


def test_golden_03_approved_owned_fresh_metric_authoritative() -> None:
    """Golden 3: Approved metric with owner, fresh source, and no conflicts is authoritative."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="Monthly Active Users",
                entity_type="business_metric",
                governance_status="approved",
                has_owner=True,
                has_sources=True,
                has_stale_source=False,
            )
        ]
    )
    assert rep.authority_level == "authoritative"
    assert rep.policy_violations == []


def test_golden_04_draft_metric_provisional() -> None:
    """Golden 4: Draft owned metric is provisional."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="Conversion Rate",
                entity_type="business_metric",
                governance_status="draft",
                has_owner=True,
                has_sources=True,
            )
        ]
    )
    assert rep.authority_level == "provisional"
    assert any("draft" in w for w in rep.warnings)


def test_golden_05_deprecated_metric_unreliable() -> None:
    """Golden 5: Deprecated metric is unreliable."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="Daily Active Users v1",
                entity_type="business_metric",
                governance_status="deprecated",
                has_owner=True,
                has_sources=True,
            )
        ]
    )
    assert rep.authority_level == "unreliable"
    assert any("deprecated" in r for r in rep.reasons)


def test_golden_06_stale_dataset_unreliable() -> None:
    """Golden 6: Stale source dataset marks report unreliable."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="legacy.checkout_events_v1",
                entity_type="dataset",
                cg_status="stale",
                is_stale=True,
                has_owner=True,
            )
        ]
    )
    assert rep.authority_level == "unreliable"


def test_golden_07_approved_dual_revenue_open_conflict_unreliable() -> None:
    """Golden 7: Open conflicting_definition conflict forces unreliable."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="Revenue",
                entity_type="business_metric",
                governance_status="approved",
                has_owner=True,
                has_sources=True,
                open_conflicts=[_make_conflict("conflicting_definition", severity="high")],
            )
        ]
    )
    assert rep.authority_level == "unreliable"
    assert len(rep.conflicts) == 1


def test_golden_08_unowned_dataset_provisional() -> None:
    """Golden 8: Active dataset with no owner is provisional."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="raw.raw_events",
                entity_type="dataset",
                cg_status="active",
                has_owner=False,
            )
        ]
    )
    assert rep.authority_level == "provisional"
    assert any("no assigned owner" in w for w in rep.warnings)


def test_golden_09_inferred_pii_without_policy_triggers_violation() -> None:
    """Golden 9: Inferred PII column without governing policy yields provisional + violation."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="core.customers",
                entity_type="dataset",
                cg_status="active",
                has_owner=True,
                columns=[("core.customers.email", "email")],
                applicable_policies=[],
            )
        ]
    )
    assert rep.authority_level == "provisional"
    assert len(rep.inferred_pii) == 1
    assert rep.inferred_pii[0].pii_type == "email"
    assert len(rep.policy_violations) == 1
    assert rep.policy_violations[0].inferred is True


def test_golden_10_weakest_link_across_mixed_entities() -> None:
    """Golden 10: One stale/unreliable entity downgrades a mixed authoritative bundle."""
    rep = evaluate_context_bundle(
        [
            ContextValidationInput(
                identifier="Monthly Active Users",
                entity_type="business_metric",
                governance_status="approved",
                has_owner=True,
                has_sources=True,
            ),
            ContextValidationInput(
                identifier="Legacy Checkout Conversion",
                entity_type="business_metric",
                governance_status="approved",
                has_owner=True,
                has_sources=True,
                has_stale_source=True,
            ),
        ]
    )
    assert rep.authority_level == "unreliable"
    assert len(rep.assessments) == 2
    assert rep.assessments[0].authority_level == "authoritative"
    assert rep.assessments[1].authority_level == "unreliable"
