"""RBAC capability matrix and user-level table/column access policy resolution."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.security.models import UserSourceAccess
from app.security.pii import (
    PiiPolicyMode,
    identify_pii_columns,
    resolve_pii_policy_for_role,
)

ROLE_MATRIX: dict[str, set[str]] = {
    "admin": {
        "data_sources:read",
        "data_sources:scan",
        "data_sources:query",
        "data_sources:admin",
        "metadata:read",
        "metadata:admin",
        "mcp:read",
        "mcp:admin",
        "governance:read",
        "governance:author",
        "governance:admin",
        "context:read",
        "context:sync",
        "documents:read",
        "documents:write",
        "retrieve:run",
        "chat:run",
        "provenance:read",
        "audit:read",
        "access_rules:admin",
    },
    "analyst": {
        "data_sources:read",
        "data_sources:scan",
        "data_sources:query",
        "metadata:read",
        "mcp:read",
        "governance:read",
        "governance:author",
        "context:read",
        "documents:read",
        "documents:write",
        "retrieve:run",
        "chat:run",
        "provenance:read",
    },
    "viewer": {
        "data_sources:read",
        "metadata:read",
        "governance:read",
        "context:read",
        "documents:read",
        "retrieve:run",
        "chat:run",
        "provenance:read",
    },
}


class ResolvedUserAccess(BaseModel):
    """Effective per-user schema allowlist, denied tables, and PII enforcement mode."""

    username: str
    role: str
    rules_evaluated: int = 0
    allowed_tables: dict[str, list[str]] = Field(default_factory=dict)
    denied_tables: list[str] = Field(default_factory=list)
    denied_columns: dict[str, list[str]] = Field(default_factory=dict)
    pii_columns: dict[str, str] = Field(default_factory=dict)
    pii_mode: PiiPolicyMode = "mask"
    break_glass_used: bool = False
    explicit_pii_allowed: bool = False


def _rule_matches_table(rule: UserSourceAccess, schema: str, table: str) -> bool:
    rs = (rule.schema_name or "*").strip().lower()
    rt = (rule.table_name or "*").strip().lower()
    return rs in ("*", schema.lower()) and rt in ("*", table.lower())


def _rule_matches_column(rule: UserSourceAccess, col: str) -> bool:
    rc = (rule.column_name or "*").strip().lower()
    return rc in ("*", col.lower())


async def resolve_user_source_access(
    session: AsyncSession,
    *,
    username: str,
    role: str,
    discovered_schema: dict[str, list[str]],
    data_source_id: UUID | None = None,
    settings: Settings | None = None,
    break_glass_requested: bool = False,
    catalog_pii_columns: set[str] | None = None,
) -> ResolvedUserAccess:
    """Compute user-specific allowed schemas/tables/columns from `user_source_access`."""
    stmt = select(UserSourceAccess).where(
        or_(
            (UserSourceAccess.subject_type == "user")
            & (UserSourceAccess.subject_value == username),
            (UserSourceAccess.subject_type == "role") & (UserSourceAccess.subject_value == role),
        )
    )
    if data_source_id is not None:
        stmt = stmt.where(
            or_(
                UserSourceAccess.data_source_id.is_(None),
                UserSourceAccess.data_source_id == data_source_id,
            )
        )
    rules = list((await session.scalars(stmt)).all())

    # If a user has explicit user-scoped rules, combine with role rules; deny always wins
    allowed_tables: dict[str, list[str]] = {}
    denied_tables: list[str] = []
    denied_columns: dict[str, list[str]] = {}
    explicit_pii = False

    if not rules:
        # Fallback when DB has zero seeded rules: viewer denies raw/customers/payments
        for fqn, cols in discovered_schema.items():
            low_fqn = fqn.lower()
            sch, tbl = [*low_fqn.split(".", 1), ""][:2]
            if role == "viewer" and (sch == "raw" or tbl in ("customers", "payments")):
                denied_tables.append(low_fqn)
            else:
                allowed_tables[low_fqn] = [c.lower() for c in cols]
    else:
        for fqn, cols in discovered_schema.items():
            low_fqn = fqn.lower()
            sch, tbl = [*low_fqn.split(".", 1), ""][:2]
            matching = [r for r in rules if _rule_matches_table(r, sch, tbl)]
            # Table-level deny (`column_name` wildcard/null with effect='deny') blocks whole table
            table_denied = any(
                r.effect == "deny" and (r.column_name is None or r.column_name.strip() == "*")
                for r in matching
            )
            table_allowed = any(r.effect == "allow" for r in matching)
            if table_denied or not table_allowed:
                denied_tables.append(low_fqn)
                continue

            if any(r.effect == "allow" and r.allow_pii for r in matching):
                explicit_pii = True

            permitted_cols: list[str] = []
            col_denies: list[str] = []
            for col in cols:
                col_low = col.lower()
                c_rules = [r for r in matching if _rule_matches_column(r, col_low)]
                if any(r.effect == "deny" for r in c_rules):
                    col_denies.append(col_low)
                elif any(r.effect == "allow" for r in c_rules):
                    permitted_cols.append(col_low)
                else:
                    col_denies.append(col_low)

            if permitted_cols:
                allowed_tables[low_fqn] = permitted_cols
                if col_denies:
                    denied_columns[low_fqn] = col_denies
            else:
                denied_tables.append(low_fqn)

    pii_map = identify_pii_columns(discovered_schema, catalog_pii_columns)
    pii_mode, break_glass_used = resolve_pii_policy_for_role(
        role=role,
        explicit_allow_pii=explicit_pii,
        break_glass_requested=break_glass_requested,
        admin_break_glass_enabled=bool(settings.PII_ALLOW_ADMIN_UNMASKED) if settings else False,
    )

    return ResolvedUserAccess(
        username=username,
        role=role,
        rules_evaluated=len(rules),
        allowed_tables=allowed_tables,
        denied_tables=sorted(set(denied_tables)),
        denied_columns=denied_columns,
        pii_columns=pii_map,
        pii_mode=pii_mode,
        break_glass_used=break_glass_used,
        explicit_pii_allowed=explicit_pii,
    )


async def is_table_accessible(
    session: AsyncSession,
    *,
    username: str,
    role: str,
    qualified_name: str,
    data_source_id: UUID | None = None,
) -> bool:
    """Quick permission check for filtering metadata/graph/context assets per user."""
    parts = qualified_name.strip().lower().split(".", 1)
    if len(parts) != 2:
        return True
    schema, table = parts
    resolved = await resolve_user_source_access(
        session,
        username=username,
        role=role,
        discovered_schema={f"{schema}.{table}": ["*"]},
        data_source_id=data_source_id,
    )
    return f"{schema}.{table}" in resolved.allowed_tables


def filter_asset_names_for_role(
    qualified_names: list[str],
    access: ResolvedUserAccess,
) -> list[str]:
    """Return subset of `qualified_names` permitted by ResolvedUserAccess."""
    denied = set(access.denied_tables)
    allowed = set(access.allowed_tables.keys())
    out: list[str] = []
    for q in qualified_names:
        low = q.strip().lower()
        if low in denied:
            continue
        if allowed and "." in low and low not in allowed:
            continue
        out.append(q)
    return out


def extract_user_identity(user_context: dict[str, Any] | None) -> tuple[str, str, bool]:
    """Read `(username, role, break_glass_pii)` from LangGraph `user_context` safely."""
    ctx = user_context or {}
    username = str(ctx.get("username") or "anonymous")
    role = str(ctx.get("role") or "viewer").lower()
    break_glass = bool(ctx.get("break_glass_pii", False))
    return username, role, break_glass


def extract_table_fqn(raw_name: str, *, is_column: bool = False) -> str | None:
    """Normalize `schema.table` or `source.schema.table` into lowercase `schema.table`."""
    cleaned = (raw_name or "").strip().lower()
    if not cleaned or "." not in cleaned:
        return None
    parts = [p for p in cleaned.split(".") if p]
    if is_column:
        if len(parts) < 3:
            return None
        return f"{parts[-3]}.{parts[-2]}"
    if len(parts) < 2:
        return None
    return f"{parts[-2]}.{parts[-1]}"


async def resolve_table_access_for_candidates(
    session: AsyncSession,
    *,
    username: str,
    role: str,
    candidate_names: Iterable[str],
    settings: Settings | None = None,
    break_glass_requested: bool = False,
) -> ResolvedUserAccess:
    """Resolve access across a collection of qualified entity/table names in one query."""
    discovered: dict[str, list[str]] = {}
    for raw in candidate_names:
        fqn = extract_table_fqn(raw)
        if fqn and fqn not in discovered:
            discovered[fqn] = ["*"]
    for baseline in ("core.customers", "raw.raw_orders", "core.payments"):
        discovered.setdefault(baseline, ["*"])
    return await resolve_user_source_access(
        session,
        username=username,
        role=role,
        discovered_schema=discovered,
        settings=settings,
        break_glass_requested=break_glass_requested,
    )


def find_denied_table_in_question(
    question: str,
    *,
    denied_tables: Iterable[str],
    allowed_tables: Iterable[str] = (),
) -> str | None:
    """Return denied table FQN explicitly named in `question`, without false-positiving."""
    q_low = (question or "").lower()
    allowed_shorts = {t.split(".", 1)[-1].lower() for t in allowed_tables}
    for d in sorted({t.strip().lower() for t in denied_tables if t and t.strip()}):
        if d in q_low:
            return d
        short = d.split(".", 1)[-1]
        if (
            short
            and short not in allowed_shorts
            and re.search(rf"\b{re.escape(short)}\b", q_low)
        ):
            return d
    return None
