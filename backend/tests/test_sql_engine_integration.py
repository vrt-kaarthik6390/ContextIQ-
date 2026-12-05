"""Integration tests for Phase 8 SQL Engine: Postgres/MySQL, metrics, repair, and privacy."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from sqlalchemy import delete, select

from app.agents.models import ChatSession
from app.agents.nodes.sql_nodes import GeneratedSqlPlan
from app.core.config import Settings, get_settings
from app.database.connection.models import DataSource
from app.database.execution.query_runner import run_validated_query
from app.llm.base import LLMClient, LLMMessage, LLMResponse, TModel, TokenUsage, ToolDefinition
from app.main import create_app
from tests.auth_helpers import auth_headers


class _ScriptedSqlLLM(LLMClient):
    """Deterministic fake LLM generating dialect-specific SQL, including repair sequences."""

    def __init__(self, *, simulate_repair: bool = False) -> None:
        self.calls: list[list[LLMMessage]] = []
        self.simulate_repair = simulate_repair
        self._sql_attempt = 0

    @property
    def provider_name(self) -> str:
        return "fake_scripted"

    @property
    def model_name(self) -> str:
        return "fake-sql-v1"

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(
            text="Executed SQL summary computed from verified aggregate statistics.",
            usage=TokenUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            model=self.model_name,
            provider=self.provider_name,
        )

    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        self.calls.append(messages)
        prompt_text = "\n".join(m.content for m in messages)
        q_line = next(
            (ln for ln in prompt_text.splitlines() if ln.startswith("User Question:")),
            prompt_text,
        )
        is_mysql = "Target dialect: MySQL" in prompt_text or "MySQL 8.4" in prompt_text

        if response_model is GeneratedSqlPlan:
            self._sql_attempt += 1
            if self.simulate_repair and self._sql_attempt == 1:
                # Deliberately trigger validation failure (unknown column net_amount)
                plan = GeneratedSqlPlan(
                    sql="SELECT SUM(net_amount) AS bad_col FROM analytics.fct_orders",
                    tables_used=["analytics.fct_orders"],
                    assumptions=["Intentional first-attempt mistake for self-repair test"],
                    metric_used="Average Order Value",
                )
            elif "Average Order Value" in q_line:
                sql = (
                    "SELECT SUM(net_revenue) / NULLIF(COUNT(DISTINCT order_id), 0) AS aov "
                    "FROM analytics.fct_orders"
                    if is_mysql
                    else "SELECT SUM(net_revenue)::NUMERIC / "
                    "NULLIF(COUNT(DISTINCT order_id), 0) AS aov "
                    "FROM analytics.fct_orders"
                )
                plan = GeneratedSqlPlan(
                    sql=sql,
                    tables_used=["analytics.fct_orders"],
                    assumptions=["Using approved AOV formula over net_revenue"],
                    metric_used="Average Order Value",
                )
            elif "month" in q_line.lower() or "monthly" in q_line.lower():
                sql = (
                    "SELECT CAST(DATE_FORMAT(order_date, '%Y-%m-01') AS DATE) AS month_start, "
                    "COUNT(*) AS order_count FROM analytics.fct_orders GROUP BY 1 ORDER BY 1"
                    if is_mysql
                    else "SELECT DATE_TRUNC('month', order_date)::DATE AS month_start, "
                    "COUNT(*) AS order_count FROM analytics.fct_orders GROUP BY 1 ORDER BY 1"
                )
                plan = GeneratedSqlPlan(
                    sql=sql,
                    tables_used=["analytics.fct_orders"],
                    assumptions=["Monthly bucketing over analytics.fct_orders"],
                )
            elif "countr" in q_line.lower() or "segment" in q_line.lower():
                plan = GeneratedSqlPlan(
                    sql=(
                        "SELECT country_code, COUNT(*) AS customer_cnt "
                        "FROM analytics.dim_customers GROUP BY country_code "
                        "ORDER BY customer_cnt DESC LIMIT 5"
                    ),
                    tables_used=["analytics.dim_customers"],
                    assumptions=["Grouped non-PII customer attributes cleanly"],
                )
            else:
                plan = GeneratedSqlPlan(
                    sql="SELECT COUNT(*) AS order_count FROM core.orders",
                    tables_used=["core.orders"],
                    assumptions=["Total order count"],
                )
            return LLMResponse(
                text=plan.model_dump_json(),
                parsed=plan,
                usage=TokenUsage(prompt_tokens=30, completion_tokens=18, total_tokens=48),
                model=self.model_name,
                provider=self.provider_name,
            )

        parsed = response_model.model_validate({})
        return LLMResponse(
            text=parsed.model_dump_json(),
            parsed=parsed,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            model=self.model_name,
            provider=self.provider_name,
        )


@asynccontextmanager
async def _sql_test_client(
    *, simulate_repair: bool = False
) -> AsyncIterator[tuple[httpx.AsyncClient, Any, _ScriptedSqlLLM]]:
    settings = get_settings()
    test_settings = Settings(
        DATABASE_URL=settings.DATABASE_URL,
        SECRETS_ENCRYPTION_KEY=settings.SECRETS_ENCRYPTION_KEY,
        CHROMA_HOST=settings.CHROMA_HOST,
        CHROMA_PORT=settings.CHROMA_PORT,
        CHROMA_COLLECTION=f"test_sql_{uuid.uuid4().hex[:8]}",
        APP_ENV="test",
        LLM_PROVIDER="fake",
        EMBEDDING_PROVIDER="fake",
        SQL_EXPLAIN_PREFLIGHT=True,
    )
    app = create_app(settings=test_settings)
    scripted_llm = _ScriptedSqlLLM(simulate_repair=simulate_repair)

    async with app.router.lifespan_context(app):
        # Swap scripted LLM cleanly onto shared runtime and rebuild compiled graph
        from app.agents.service import ChatAgentService

        app.state.agent_runtime.llm_client = scripted_llm
        app.state.chat_agent_service = ChatAgentService(
            runtime=app.state.agent_runtime,
            checkpointer=app.state.chat_agent_service.checkpointer,
        )
        parsed = urlparse(settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://"))
        assert parsed.hostname
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=auth_headers(app)
        ) as client:
            yield client, app, scripted_llm


@pytest.mark.integration
async def test_sql_execution_runner_caps_and_read_only_live() -> None:
    """Verify query runner limits, truncation flags, and audit metadata on live Postgres & MySQL."""
    settings = get_settings()
    app = create_app(
        settings=settings.model_copy(
            update={"APP_ENV": "test", "LLM_PROVIDER": "fake", "EMBEDDING_PROVIDER": "fake"}
        )
    )
    async with app.router.lifespan_context(app), app.state.db_session_factory() as sess:
        for name in ("demo-postgres", "demo-mysql"):
            ds = await sess.scalar(select(DataSource).where(DataSource.name == name))
            if ds is None:
                pytest.skip(f"Missing seeded data source {name}")
            adapter = await app.state.connection_manager.get_adapter(ds)
            try:
                out, val = await run_validated_query(
                    adapter,
                    "SELECT order_id, status, total_amount FROM core.orders ORDER BY order_id",
                    schema_allowlist={"core.orders": ["order_id", "status", "total_amount"]},
                    data_source_id=str(ds.id),
                    max_rows=5,
                )
                assert val.ok is True
                assert out is not None
                assert out.row_count == 5
                assert out.truncated is True
                assert out.execution_id
                assert any("truncated" in w.lower() for w in out.warnings)
            finally:
                await adapter.close()


@pytest.mark.integration
async def test_sql_agent_dialects_metrics_conflicts_repair_and_privacy() -> None:
    """Test Postgres/MySQL SQL dialects, approved metrics, conflicts, repair, and privacy."""
    import sys

    if "/" not in sys.path and Path("/infrastructure").is_dir():
        sys.path.insert(0, "/")
    from infrastructure.scripts.seed_semantics import seed_all

    created_sessions: list[str] = []

    # Part A: Dual-dialect SQL, governance gates, ambiguous source clarification, and privacy
    async with _sql_test_client(simulate_repair=False) as (client, app, fake_llm):
        async with app.state.db_session_factory() as sess:
            await seed_all(sess)

        try:
            # 1. Dialect divergence on same question: Postgres vs MySQL
            r_pg = await client.post(
                "/api/v1/chat",
                json={
                    "question": "Show me monthly order count in 2026.",
                    "dialect": "postgres",
                },
            )
            assert r_pg.status_code == 200
            b_pg = r_pg.json()
            created_sessions.append(b_pg["session_id"])
            assert b_pg["decision"] == "needs_sql"
            assert "DATE_TRUNC" in (b_pg["sql"] or "").upper()
            assert b_pg["query_result"]["row_count"] == 10

            r_my = await client.post(
                "/api/v1/chat",
                json={
                    "question": "Show me monthly order count in 2026.",
                    "dialect": "mysql",
                },
            )
            assert r_my.status_code == 200
            b_my = r_my.json()
            created_sessions.append(b_my["session_id"])
            assert "DATE_FORMAT" in (b_my["sql"] or "").upper()
            assert b_my["query_result"]["row_count"] == 10

            # 2. Approved metric executes grounded SQL cleanly
            r_aov = await client.post(
                "/api/v1/chat",
                json={
                    "question": "Calculate Average Order Value overall.",
                    "dialect": "postgres",
                },
            )
            assert r_aov.status_code == 200
            b_aov = r_aov.json()
            created_sessions.append(b_aov["session_id"])
            assert b_aov["status"] == "verified"
            assert b_aov["query_result"]["row_count"] == 1

            # 3. Conflicting metric (Revenue: Gross vs Net) MUST block execution
            r_rev = await client.post(
                "/api/v1/chat",
                json={"question": "Calculate total Revenue last month.", "dialect": "postgres"},
            )
            assert r_rev.status_code == 200
            b_rev = r_rev.json()
            created_sessions.append(b_rev["session_id"])
            assert b_rev["status"] == "conflicting"
            assert b_rev["query_result"] is None
            assert b_rev["sql"] is None

            # 4. Draft unapproved metric (Conversion Rate) MUST block silent execution
            r_draft = await client.post(
                "/api/v1/chat",
                json={"question": "Calculate Conversion Rate last month.", "dialect": "postgres"},
            )
            assert r_draft.status_code == 200
            b_draft = r_draft.json()
            created_sessions.append(b_draft["session_id"])
            assert b_draft["status"] == "partial"
            assert b_draft["query_result"] is None

            # 5. Multiple registered data sources without hint asks clarification
            r_ambig = await client.post(
                "/api/v1/chat",
                json={"question": "How many orders happened last quarter?"},
            )
            assert r_ambig.status_code == 200
            b_ambig = r_ambig.json()
            created_sessions.append(b_ambig["session_id"])
            assert b_ambig["decision"] == "clarify"
            assert "which data source" in b_ambig["answer"].lower()

            # 6. Privacy test: verify ZERO PII / row values appear in LLM prompts
            r_cust = await client.post(
                "/api/v1/chat",
                json={
                    "question": (
                        "Show top 5 countries by customer count from analytics.dim_customers."
                    ),
                    "dialect": "postgres",
                },
            )
            assert r_cust.status_code == 200
            b_cust = r_cust.json()
            created_sessions.append(b_cust["session_id"])
            rows = b_cust["query_result"]["rows"]
            assert len(rows) == 5
            all_prompts = "\n".join(m.content for call in fake_llm.calls for m in call)
            assert "@example.com" not in all_prompts
            # Country codes in returned rows must NOT appear inside LLM summary prompt
            top_country = str(rows[0]["country_code"])
            last_prompt = fake_llm.calls[-1][-1].content
            assert f"'{top_country}'" not in last_prompt
            assert "rows=" not in last_prompt
        finally:
            async with app.state.db_session_factory() as sess:
                for sid in set(created_sessions):
                    await sess.execute(delete(ChatSession).where(ChatSession.id == uuid.UUID(sid)))
                await sess.commit()

    # Part B: Self-repair loop recovers from bad column ('net_amount' -> 'net_revenue')
    repair_sessions: list[str] = []
    async with _sql_test_client(simulate_repair=True) as (client, app, fake_llm):
        try:
            r_rep = await client.post(
                "/api/v1/chat",
                json={"question": "Calculate Average Order Value.", "dialect": "postgres"},
            )
            assert r_rep.status_code == 200
            b_rep = r_rep.json()
            repair_sessions.append(b_rep["session_id"])
            assert b_rep["status"] == "verified"
            assert b_rep["query_result"]["row_count"] == 1
            gen_steps = [t for t in b_rep["trace"] if t["node"] == "generate_sql"]
            val_steps = [t for t in b_rep["trace"] if t["node"] == "validate_sql"]
            assert len(gen_steps) == 2
            assert val_steps[0]["status"] == "error"
            assert val_steps[1]["status"] == "ok"
            # Verify repair prompt actually carried the validator's column error
            assert any("net_amount" in m.content for m in fake_llm.calls[1])
        finally:
            async with app.state.db_session_factory() as sess:
                for sid in set(repair_sessions):
                    await sess.execute(delete(ChatSession).where(ChatSession.id == uuid.UUID(sid)))
                await sess.commit()
