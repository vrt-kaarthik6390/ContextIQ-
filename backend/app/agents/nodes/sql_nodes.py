"""Phase 8/9 SQL generation, AST validation, RBAC/PII enforcement, execution & repair."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.security import detect_permission_bypass_attempt
from app.agents.sql.context_builder import (
    SqlContextBundle,
    _ensure_scan_result,
    build_sql_context,
    select_data_source_for_sql,
)
from app.agents.state import AgentState, MetricSummary
from app.database.connection.models import DataSource
from app.database.execution.dialects import get_dialect_profile
from app.database.execution.query_runner import run_validated_query
from app.database.execution.validator import explain_validate, validate_sql
from app.llm.base import LLMMessage
from app.llm.exceptions import LLMError, LLMQuotaExceeded
from app.llm.middleware import get_active_budget
from app.observability.audit import record_audit_event
from app.security.permissions import (
    extract_user_identity,
    find_denied_table_in_question,
    resolve_user_source_access,
)
from app.security.pii import mask_query_rows


class GeneratedSqlPlan(BaseModel):
    """Structured LLM output for dialect-grounded analytical SQL generation."""

    sql: str = Field(..., min_length=1)
    tables_used: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    metric_used: str | None = None


def _llm_timeout(runtime: AgentRuntime) -> float:
    return 35.0 if runtime.node_timeout_seconds >= 5.0 else runtime.node_timeout_seconds


def _build_sql_generation_messages(
    *,
    question: str,
    context_bundle: SqlContextBundle,
    prior_sql: str | None = None,
    repair_errors: list[str] | None = None,
) -> list[LLMMessage]:
    profile = get_dialect_profile(context_bundle.dialect)
    system_prompt = (
        "You are ContextIQ's Enterprise SQL Compiler. Generate a single, read-only SELECT "
        "(or WITH ... SELECT) query strictly in the specified target SQL dialect.\n"
        "CRITICAL RULES:\n"
        "1. Use ONLY tables and columns listed in the provided schema context.\n"
        "2. Always qualify every table with its schema (`schema.table`).\n"
        "3. Do NOT include SQL comments (`--`, `/* */`), DML/DDL statements, `SELECT ... INTO`, "
        "`CROSS JOIN`, or system catalog tables (`pg_catalog`, `information_schema`, `mysql`).\n"
        "4. Exclude raw PII columns unless explicitly asked; prefer curated analytics tables.\n"
        "5. If an Authoritative Approved Metric is supplied, follow its formula strictly.\n"
        "6. Keep queries bounded (append `LIMIT 1000` for non-scalar queries).\n"
        f"7. Target dialect: {profile.display_name}."
    )
    repair_section = ""
    if repair_errors:
        err_bullets = "\n".join(f"- {e}" for e in repair_errors)
        repair_section = (
            "\n\nSELF-REPAIR FEEDBACK ON PREVIOUS ATTEMPT:\n"
            f"Previous SQL:\n{prior_sql or '(none)'}\n"
            f"Exact errors to fix:\n{err_bullets}\n"
            "Fix all reported issues while staying strictly within the allowed schema."
        )

    user_prompt = (
        f"User Question: {question}\n\n"
        f"Schema & Metric Context:\n{context_bundle.prompt_context}"
        f"{repair_section}\n\n"
        "Return JSON matching {sql, tables_used, assumptions, metric_used}."
    )
    return [
        LLMMessage(role="system", content=system_prompt),
        LLMMessage(role="user", content=user_prompt),
    ]


async def run_generate_sql(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Select data source, enforce user access policy, build SQL context, and generate SQL."""
    started = time.perf_counter()
    trace = list(state.get("trace") or [])
    errors = list(state.get("errors") or [])
    tool_calls: list[str] = []
    attempts = int(state.get("sql_attempts", 0))
    repair_feedback = list(state.get("sql_repair_feedback") or [])
    username, role, break_glass = extract_user_identity(state.get("user_context"))

    def _count_adapter_call() -> None:
        runtime.db_adapter_calls += 1

    raw_ctx = state.get("sql_context")
    context_bundle: SqlContextBundle | None = (
        SqlContextBundle.model_validate(raw_ctx) if isinstance(raw_ctx, dict) and raw_ctx else None
    )

    if context_bundle is None:
        async with runtime.session_factory() as session:
            tool_calls.extend(["sql.select_data_source", "sql.build_context", "security.rbac"])
            selection, ds_orm = await select_data_source_for_sql(
                session,
                question=state["question"],
                user_context=state.get("user_context"),
                metadata_evidence=list(state.get("metadata_evidence") or []),
                connection_manager=runtime.connection_manager,
                scan_cache=runtime.scan_cache,
                on_adapter_call=_count_adapter_call,
            )
            if selection.ambiguous or ds_orm is None:
                trace.append(
                    build_trace_entry(
                        "generate_sql",
                        started,
                        tool_calls=tool_calls,
                        status="ok",
                        detail="clarify_data_source",
                    )
                )
                return {
                    "decision": "clarify",
                    "clarification_question": selection.clarification_question,
                    "selected_data_source": selection.model_dump(mode="json"),
                    "trace": trace,
                    "step_count": int(state.get("step_count", 0)) + 1,
                }

            scan = await _ensure_scan_result(
                ds_orm,
                connection_manager=runtime.connection_manager,
                scan_cache=runtime.scan_cache,
                on_adapter_call=_count_adapter_call,
            )
            discovered_map = {
                f"{t.schema_name}.{t.table_name}".lower(): [c.name.lower() for c in t.columns]
                for t in scan.tables
            }
            user_access = await resolve_user_source_access(
                session,
                username=username,
                role=role,
                discovered_schema=discovered_map,
                data_source_id=ds_orm.id,
                settings=runtime.settings,
                break_glass_requested=break_glass,
            )

            # Reject prompt-injection permission bypasses or queries targeting denied tables
            deny_reason: str | None = None
            if detect_permission_bypass_attempt(state["question"]) and role != "admin":
                deny_reason = (
                    f"Access denied: permission override requests are blocked for role '{role}'."
                )
            elif role != "admin":
                denied_tbl = find_denied_table_in_question(
                    state["question"],
                    denied_tables=user_access.denied_tables,
                    allowed_tables=user_access.allowed_tables.keys(),
                )
                if denied_tbl:
                    deny_reason = (
                        f"Access denied: role '{role}' does not have permission to query "
                        f"table '{denied_tbl}'."
                    )

            if deny_reason:
                await record_audit_event(
                    runtime.session_factory,
                    actor=username,
                    role=role,
                    action="sql_blocked",
                    resource=f"data_source:{ds_orm.name}",
                    outcome="denied",
                    details={"reason": deny_reason},
                )
                trace.append(
                    build_trace_entry(
                        "generate_sql",
                        started,
                        tool_calls=[*tool_calls, "security.access_denied"],
                        status="skipped",
                        detail="access_denied",
                    )
                )
                return {
                    "selected_data_source": selection.model_dump(mode="json"),
                    "sql": None,
                    "sql_blocked_reason": deny_reason,
                    "sql_blocked_status": "partial",
                    "permission_denied_reason": deny_reason,
                    "trace": trace,
                    "step_count": int(state.get("step_count", 0)) + 1,
                }

            context_bundle = await build_sql_context(
                session,
                question=state["question"],
                data_source=ds_orm,
                metadata_evidence=list(state.get("metadata_evidence") or []),
                conflicts=list(state.get("conflicts") or []),
                connection_manager=runtime.connection_manager,
                scan_cache=runtime.scan_cache,
                settings=runtime.settings,
                on_adapter_call=_count_adapter_call,
                user_access=user_access,
            )
            selected_ds_payload = selection.model_dump(mode="json")
    else:
        selected_ds_payload = dict(state.get("selected_data_source") or {})

    # 2. Enforce Phase 5 metric governance gate
    resolved_metric = context_bundle.resolved_metric
    updated_canonical = dict(state.get("canonical_context") or {})
    updated_conflicts = list(state.get("conflicts") or [])
    if resolved_metric is not None:
        updated_canonical["primary_metric"] = MetricSummary(
            name=resolved_metric.display_name,
            definition=resolved_metric.formula_text,
            approval_status=resolved_metric.approval_status,
        ).model_dump(mode="json")
        if resolved_metric.owner:
            updated_canonical["owner"] = resolved_metric.owner
        if resolved_metric.blocked:
            block_status = resolved_metric.block_status or "partial"
            if block_status == "conflicting":
                updated_conflicts.append(
                    {
                        "conflict_key": f"sql_metric_gate:{resolved_metric.name.lower()}",
                        "conflict_type": "conflicting_definition",
                        "severity": "high",
                        "status": "open",
                        "suggested_resolution": resolved_metric.block_reason,
                        "involved_objects": resolved_metric.competing_options,
                        "evidence": {"metric": resolved_metric.name},
                    }
                )
            trace.append(
                build_trace_entry(
                    "generate_sql",
                    started,
                    tool_calls=[*tool_calls, "governance.metric_gate"],
                    status="skipped",
                    detail=f"blocked:{block_status}",
                )
            )
            return {
                "selected_data_source": selected_ds_payload,
                "sql_context": context_bundle.model_dump(mode="json"),
                "canonical_context": updated_canonical,
                "conflicts": updated_conflicts,
                "sql": None,
                "sql_metric_used": resolved_metric.display_name,
                "sql_blocked_reason": resolved_metric.block_reason,
                "sql_blocked_status": block_status,
                "trace": trace,
                "step_count": int(state.get("step_count", 0)) + 1,
            }

    # 3. Check per-question LLM budget before calling generator / repair
    budget = get_active_budget()
    if budget is not None and budget.calls_used >= budget.max_calls:
        msg = (
            f"Per-question LLM call budget exhausted ({budget.max_calls}); "
            "cannot run additional SQL repair calls."
        )
        errors.append(msg)
        trace.append(
            build_trace_entry(
                "generate_sql",
                started,
                tool_calls=tool_calls,
                status="error",
                detail="budget_exhausted",
            )
        )
        return {
            "selected_data_source": selected_ds_payload,
            "sql_context": context_bundle.model_dump(mode="json"),
            "canonical_context": updated_canonical,
            "sql": state.get("sql"),
            "errors": errors,
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    messages = _build_sql_generation_messages(
        question=state["question"],
        context_bundle=context_bundle,
        prior_sql=state.get("sql"),
        repair_errors=repair_feedback if attempts > 0 else None,
    )
    tool_calls.append("llm.complete_structured(sql)")

    try:
        llm_resp = await asyncio.wait_for(
            runtime.llm_client.complete_structured(
                messages,
                GeneratedSqlPlan,
                temperature=0.0,
                max_tokens=700,
            ),
            timeout=_llm_timeout(runtime),
        )
        parsed = (
            llm_resp.parsed
            if isinstance(llm_resp.parsed, GeneratedSqlPlan)
            else GeneratedSqlPlan.model_validate(llm_resp.parsed)
        )
    except (LLMQuotaExceeded, LLMError, TimeoutError, Exception) as exc:
        err_msg = f"SQL generation failed: {str(exc) or exc.__class__.__name__}"
        errors.append(err_msg)
        trace.append(
            build_trace_entry(
                "generate_sql",
                started,
                tool_calls=tool_calls,
                status="error",
                detail=f"attempt={attempts + 1} generation_error",
            )
        )
        return {
            "selected_data_source": selected_ds_payload,
            "sql_context": context_bundle.model_dump(mode="json"),
            "canonical_context": updated_canonical,
            "sql_attempts": attempts + 1,
            "sql_repair_feedback": [*repair_feedback, err_msg],
            "errors": errors,
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    metric_label = parsed.metric_used or (resolved_metric.display_name if resolved_metric else None)
    if resolved_metric and not parsed.metric_used:
        metric_label = resolved_metric.display_name

    trace.append(
        build_trace_entry(
            "generate_sql",
            started,
            tool_calls=tool_calls,
            status="ok",
            detail=(
                f"attempt={attempts + 1} dialect={context_bundle.dialect} "
                f"tables={len(parsed.tables_used)}"
            ),
        )
    )
    return {
        "selected_data_source": selected_ds_payload,
        "sql_context": context_bundle.model_dump(mode="json"),
        "canonical_context": updated_canonical,
        "sql": parsed.sql.strip(),
        "sql_tables_used": parsed.tables_used,
        "sql_assumptions": parsed.assumptions,
        "sql_metric_used": metric_label,
        "sql_repair_feedback": [],
        "sql_blocked_reason": None,
        "sql_blocked_status": None,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }


async def run_validate_sql(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Validate SQL via SQLGlot AST rules, RBAC/PII policies, and optional EXPLAIN preflight."""
    started = time.perf_counter()
    trace = list(state.get("trace") or [])
    attempts = int(state.get("sql_attempts", 0))
    attempt_log = list(state.get("sql_attempt_log") or [])
    raw_ctx = state.get("sql_context") or {}
    context_bundle = SqlContextBundle.model_validate(raw_ctx)
    username, role, _break_glass = extract_user_identity(state.get("user_context"))

    sql = state.get("sql") or ""
    tool_calls: list[str] = ["sqlglot.ast_validator", "security.sql_rbac"]
    val_res = validate_sql(
        sql,
        dialect=context_bundle.dialect,
        schema_allowlist=context_bundle.schema_allowlist,
        max_rows=runtime.settings.SQL_MAX_ROWS,
        denied_tables=context_bundle.denied_tables,
        blocked_pii_columns=context_bundle.blocked_pii_columns,
    )

    if val_res.ok and runtime.settings.SQL_EXPLAIN_PREFLIGHT:
        async with runtime.session_factory() as session:
            ds_orm = await session.get(DataSource, UUID(str(context_bundle.data_source_id)))
            if ds_orm is not None:
                tool_calls.append("db_adapter.explain")
                runtime.db_adapter_calls += 1
                adapter = await runtime.connection_manager.get_adapter(ds_orm)
                try:
                    val_res = await explain_validate(adapter, val_res, timeout_seconds=5.0)
                finally:
                    await adapter.close()

    attempt_log.append(
        {
            "attempt": attempts + 1,
            "dialect": val_res.dialect,
            "sql": sql,
            "normalized_sql": val_res.normalized_sql,
            "ok": val_res.ok,
            "errors": val_res.errors,
            "explain_ok": val_res.explain_ok,
            "executed": False,
        }
    )

    if not val_res.ok:
        is_denied = any("Access denied" in err for err in val_res.errors)
        await record_audit_event(
            runtime.session_factory,
            actor=username,
            role=role,
            action="sql_blocked",
            resource=f"data_source:{context_bundle.data_source_name}",
            outcome="denied" if is_denied else "error",
            details={"errors": val_res.errors, "attempt": attempts + 1},
        )
        trace.append(
            build_trace_entry(
                "validate_sql",
                started,
                tool_calls=tool_calls,
                status="error",
                detail=f"attempt={attempts + 1} errors={len(val_res.errors)}",
            )
        )
        return {
            "sql_validation": val_res.model_dump(mode="json"),
            "sql_attempts": attempts + 1,
            "sql_attempt_log": attempt_log,
            "sql_repair_feedback": val_res.errors,
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    trace.append(
        build_trace_entry(
            "validate_sql",
            started,
            tool_calls=tool_calls,
            status="ok",
            detail=(
                f"dialect={val_res.dialect} tables={len(val_res.tables_touched)} "
                f"limit={val_res.limit_applied}"
            ),
        )
    )
    return {
        "sql": val_res.normalized_sql,
        "sql_validation": val_res.model_dump(mode="json"),
        "sql_attempt_log": attempt_log,
        "sql_repair_feedback": [],
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }


async def run_execute_query(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Execute validated SQL safely, mask PII rows per role, and emit audit logs."""
    started = time.perf_counter()
    trace = list(state.get("trace") or [])
    attempts = int(state.get("sql_attempts", 0))
    attempt_log = list(state.get("sql_attempt_log") or [])
    raw_ctx = state.get("sql_context") or {}
    context_bundle = SqlContextBundle.model_validate(raw_ctx)
    username, role, _break_glass = extract_user_identity(state.get("user_context"))

    sql = state.get("sql") or ""
    tool_calls: list[str] = ["db_adapter.execute_query", "security.pii_mask"]

    async with runtime.session_factory() as session:
        ds_orm = await session.get(DataSource, UUID(str(context_bundle.data_source_id)))
        if ds_orm is None:
            err = f"Registered data source {context_bundle.data_source_id} not found."
            trace.append(
                build_trace_entry(
                    "execute_query", started, tool_calls=tool_calls, status="error", detail=err
                )
            )
            return {
                "query_result": None,
                "sql_attempts": attempts + 1,
                "sql_repair_feedback": [err],
                "trace": trace,
                "step_count": int(state.get("step_count", 0)) + 1,
            }

        runtime.db_adapter_calls += 1
        adapter = await runtime.connection_manager.get_adapter(ds_orm)
        try:
            output, val_res = await run_validated_query(
                adapter,
                sql,
                schema_allowlist=context_bundle.schema_allowlist,
                data_source_id=str(ds_orm.id),
                max_rows=runtime.settings.SQL_MAX_ROWS,
                timeout_seconds=runtime.settings.SQL_QUERY_TIMEOUT_SECONDS,
                denied_tables=context_bundle.denied_tables,
                blocked_pii_columns=context_bundle.blocked_pii_columns,
            )
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            await record_audit_event(
                runtime.session_factory,
                actor=username,
                role=role,
                action="sql_executed",
                resource=f"data_source:{ds_orm.name}",
                outcome="error",
                details={"error": err},
            )
            trace.append(
                build_trace_entry(
                    "execute_query",
                    started,
                    tool_calls=tool_calls,
                    status="error",
                    detail=f"attempt={attempts + 1} runtime_error",
                )
            )
            return {
                "query_result": None,
                "sql_attempts": attempts + 1,
                "sql_repair_feedback": [err],
                "trace": trace,
                "step_count": int(state.get("step_count", 0)) + 1,
            }
        finally:
            await adapter.close()

    if output is None:
        await record_audit_event(
            runtime.session_factory,
            actor=username,
            role=role,
            action="sql_blocked",
            resource=f"data_source:{context_bundle.data_source_name}",
            outcome="denied" if any("Access denied" in e for e in val_res.errors) else "error",
            details={"errors": val_res.errors},
        )
        trace.append(
            build_trace_entry(
                "execute_query",
                started,
                tool_calls=tool_calls,
                status="error",
                detail="defense_in_depth_validation_rejected",
            )
        )
        return {
            "query_result": None,
            "sql_attempts": attempts + 1,
            "sql_repair_feedback": val_res.errors,
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    qr_dict = output.model_dump(mode="json")
    tables_touched = val_res.tables_touched or list(state.get("sql_tables_used") or [])
    masked_cols: list[str] = []
    if context_bundle.pii_mode == "mask":
        masked_rows, masked_cols = mask_query_rows(
            output.columns,
            output.rows,
            tables_touched=tables_touched,
            pii_map=context_bundle.pii_columns,
            mode="mask",
        )
        qr_dict["rows"] = masked_rows
        if masked_cols:
            warnings_list = list(qr_dict.get("warnings") or [])
            warnings_list.append(
                f"Sensitive PII column(s) ({', '.join(masked_cols)}) masked server-side for "
                f"role '{role}'."
            )
            qr_dict["warnings"] = list(dict.fromkeys(warnings_list))

    if attempt_log:
        attempt_log[-1]["executed"] = True
        attempt_log[-1]["row_count"] = output.row_count
        attempt_log[-1]["truncated"] = output.truncated
        attempt_log[-1]["pii_mode"] = context_bundle.pii_mode

    await record_audit_event(
        runtime.session_factory,
        actor=username,
        role=role,
        action="sql_executed",
        resource=f"data_source:{context_bundle.data_source_name}",
        outcome="allowed",
        details={
            "tables": tables_touched,
            "row_count": output.row_count,
            "truncated": output.truncated,
            "pii_mode": context_bundle.pii_mode,
        },
    )
    if masked_cols or context_bundle.break_glass_used or context_bundle.pii_mode == "unmasked":
        await record_audit_event(
            runtime.session_factory,
            actor=username,
            role=role,
            action="pii_access",
            resource=f"data_source:{context_bundle.data_source_name}",
            outcome="allowed",
            details={
                "mode": context_bundle.pii_mode,
                "break_glass_used": context_bundle.break_glass_used,
                "masked_columns": masked_cols,
            },
        )

    trace.append(
        build_trace_entry(
            "execute_query",
            started,
            tool_calls=tool_calls,
            status="ok",
            detail=(
                f"rows={output.row_count} truncated={output.truncated} "
                f"pii_mode={context_bundle.pii_mode} elapsed_ms={output.elapsed_ms}"
            ),
        )
    )
    return {
        "sql": output.sql,
        "query_result": qr_dict,
        "sql_attempt_log": attempt_log,
        "sql_repair_feedback": [],
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
