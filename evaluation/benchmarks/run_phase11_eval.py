"""Phase 11 Five-Category Benchmark & Baseline vs ContextIQ Evaluation Runner.

Features:
- Evaluates 5 categories: Database Portability, Metadata Retrieval, SQL Generation,
  Context Grounding (rule-based + optional cross-model LLM judge), and Conflict & Abstention.
- Fair Baseline (A: VectorOnlyBaselineRetriever + single LLM / naive Text-to-SQL) vs
  ContextIQ Hybrid Agent (B), using identical documents, embeddings, and LLM settings.
- `--dry-run`: computes exact LLM call & token estimates before spending any API quota.
- `--mode fake|live`: supports deterministic offline smoke runs and live Gemini runs.
- Per-item JSON disk cache & graceful daily-quota exhaustion stop (`exit 75`) for resume.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field
from sqlalchemy import select

if Path("/app/app").is_dir() and "/app" not in sys.path:
    sys.path.insert(0, "/app")
elif Path("backend/app").is_dir() and "backend" not in sys.path:
    sys.path.insert(0, str(Path("backend").resolve()))

from app.agents.nodes.sql_nodes import GeneratedSqlPlan  # noqa: E402
from app.agents.security import extract_and_verify_claims, sanitize_retrieved_text  # noqa: E402
from app.agents.state import ChatRequest  # noqa: E402
from app.core.config import Settings, get_settings  # noqa: E402
from app.database.connection.manager import ConnectionManager  # noqa: E402
from app.database.connection.models import DataSource  # noqa: E402
from app.database.connection.registry import create_default_registry  # noqa: E402
from app.database.connection.secrets import SecretsCipher  # noqa: E402
from app.database.execution.validator import validate_sql  # noqa: E402
from app.db.session import create_engine, create_session_factory  # noqa: E402
from app.llm.base import LLMClient, LLMMessage  # noqa: E402
from app.llm.exceptions import LLMQuotaExceeded  # noqa: E402
from app.llm.factory import create_llm_client  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent.parent
TQ_DIR = EVAL_DIR / "test_questions"
RESULTS_DIR = Path(__file__).resolve().parent / "results"


class JudgeRubricOutput(BaseModel):
    """Structured rubric returned by the groundedness judge LLM."""

    groundedness_score: int = Field(ge=1, le=5)
    faithful: bool
    rationale: str


def _norm_cell(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, (int, float, Decimal)):
        return float(val)
    s = str(val).strip()
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-" and s.endswith("T00:00:00"):
        return s[:10]
    try:
        return float(s)
    except ValueError:
        return s


def _cells_equal(a: Any, b: Any, tol: float = 0.01) -> bool:
    na, nb = _norm_cell(a), _norm_cell(b)
    if na is None or nb is None:
        return na is None and nb is None
    if isinstance(na, float) and isinstance(nb, float):
        return abs(na - nb) <= max(tol, 1e-4 * abs(nb))
    return na == nb


def _rows_match(gen_rows: list[dict[str, Any]], gold_rows: list[dict[str, Any]]) -> bool:
    if len(gen_rows) != len(gold_rows):
        return False
    if not gold_rows:
        return True

    def _sig(row: dict[str, Any]) -> list[Any]:
        vals = [_norm_cell(v) for v in row.values()]
        return sorted(vals, key=lambda x: (x is None, str(type(x).__name__), str(x)))

    remaining = [_sig(r) for r in gold_rows]
    for g_row in gen_rows:
        gs = _sig(g_row)
        idx_found = None
        for idx, cand in enumerate(remaining):
            if len(cand) == len(gs) and all(
                _cells_equal(a, b) for a, b in zip(gs, cand, strict=True)
            ):
                idx_found = idx
                break
        if idx_found is None:
            return False
        remaining.pop(idx_found)
    return True


def _cache_file(mode: str, category: str, config: str, item_id: str) -> Path:
    safe_id = item_id.replace("/", "_").replace(":", "_")
    p = RESULTS_DIR / "cache" / mode / category / config
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{safe_id}.json"


def _load_cached(mode: str, category: str, config: str, item_id: str) -> dict[str, Any] | None:
    p = _cache_file(mode, category, config, item_id)
    if p.exists():
        return dict(json.loads(p.read_text(encoding="utf-8")))
    return None


def _save_cached(mode: str, category: str, config: str, item_id: str, payload: dict[str, Any]) -> None:
    p = _cache_file(mode, category, config, item_id)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(p)


def estimate_quota(
    *,
    sql_limit: int | None,
    dialects: list[str],
    include_judge: bool,
    model_name: str,
    judge_model_name: str,
) -> dict[str, Any]:
    """Estimate exact LLM calls and token footprint prior to running live evaluation."""
    sql_q = yaml.safe_load((TQ_DIR / "sql_questions.yaml").read_text(encoding="utf-8"))["questions"]
    if sql_limit is not None:
        sql_q = sql_q[:sql_limit]
    ground_q = yaml.safe_load((TQ_DIR / "04_context_grounding.yaml").read_text(encoding="utf-8"))["questions"]
    conflict_q = yaml.safe_load((TQ_DIR / "05_conflict_abstention.yaml").read_text(encoding="utf-8"))["questions"]

    n_sql = len(sql_q) * len(dialects)
    n_ground = len(ground_q)
    n_conflict = len(conflict_q)

    # Calls per question estimates:
    # Baseline: 1 LLM call/question (naive text-to-SQL or vector RAG answer)
    # ContextIQ:
    #   - SQL category: rule-based intent often 0 calls + generate_sql (1) + synthesize (1) ~ 2.2 avg (budget max 4)
    #   - Grounding/Conflict: classify (0-1) + synthesize (1) ~ 1.4 avg (out-of-scope = 1)
    baseline_calls = n_sql + n_ground + n_conflict
    contextiq_min = n_sql * 2 + n_ground + n_conflict
    contextiq_worst = (n_sql + n_ground + n_conflict) * 4
    contextiq_est = round(n_sql * 2.2 + (n_ground + n_conflict) * 1.4)
    judge_calls = (n_ground * 2) if include_judge else 0

    total_est = baseline_calls + contextiq_est + judge_calls
    est_tokens_per_call = 1100  # ~850 prompt + ~250 completion synthetic avg
    total_est_tokens = total_est * est_tokens_per_call

    return {
        "generator_model": model_name,
        "judge_model": judge_model_name if include_judge else None,
        "categories": {
            "01_database_portability": {"items": 8 * len(dialects), "llm_calls": 0},
            "02_metadata_retrieval": {"items": 25, "llm_calls": 0},
            "03_sql_generation": {"items": n_sql, "baseline_calls": n_sql, "contextiq_est": round(n_sql * 2.2)},
            "04_context_grounding": {"items": n_ground, "baseline_calls": n_ground, "contextiq_est": round(n_ground * 1.4), "judge_calls": judge_calls},
            "05_conflict_abstention": {"items": n_conflict, "baseline_calls": n_conflict, "contextiq_est": round(n_conflict * 1.4)},
        },
        "totals": {
            "baseline_calls": baseline_calls,
            "contextiq_estimated_calls": contextiq_est,
            "contextiq_min_calls": contextiq_min,
            "contextiq_budget_cap_calls": contextiq_worst,
            "judge_calls": judge_calls,
            "combined_estimated_calls": total_est,
            "estimated_total_tokens": total_est_tokens,
            "estimated_minutes_at_10rpm": round(total_est / 10.0, 1),
        },
        "gemini_free_tier_reference": {
            "note": "Google dynamically manages free-tier quotas per AI Studio project (ai.google.dev).",
            "gemini_2_5_flash_reference": "10 RPM / 250,000 TPM / ~250 RPD",
            "gemini_2_5_flash_lite_reference": "15 RPM / 250,000 TPM / ~1,000 RPD",
            "contextiq_throttle_default": "10 RPM (6.5s inter-call delay) with 429 Retry-After backoff + resumable disk cache",
        },
    }


async def run_cat1_portability(app: Any) -> dict[str, Any]:
    """Category 1: Identical adapter checks across Postgres & MySQL."""
    data = yaml.safe_load((TQ_DIR / "01_database_portability.yaml").read_text(encoding="utf-8"))
    mgr: ConnectionManager = app.state.connection_manager
    sf = app.state.db_session_factory
    ds_by_dialect: dict[str, DataSource] = {}
    async with sf() as sess:
        for ds in (await sess.scalars(select(DataSource).where(DataSource.is_active.is_(True)))).all():
            canon = "postgres" if ds.dialect in ("postgres", "postgresql") else ds.dialect
            ds_by_dialect[canon] = ds

    results: list[dict[str, Any]] = []
    rows_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for chk in data["checks"]:
        cid, op = chk["id"], chk["op"]
        row_entry: dict[str, Any] = {"id": cid, "op": op, "postgres": None, "mysql": None, "cross_dialect_match": None}
        for dialect in ("postgres", "mysql"):
            ds = ds_by_dialect.get(dialect)
            if not ds:
                row_entry[dialect] = {"ok": False, "detail": "missing_data_source"}
                continue
            adapter = await mgr.get_adapter(ds)
            try:
                if op == "test_connection":
                    res = await adapter.test_connection()
                    row_entry[dialect] = {"ok": bool(res.ok), "latency_ms": res.latency_ms}
                elif op == "discover_schemas":
                    schemas = {s.name for s in await adapter.discover_schemas()}
                    missing = [s for s in chk["expected_schemas"] if s not in schemas]
                    row_entry[dialect] = {"ok": not missing, "missing": missing}
                elif op == "discover_tables":
                    tables = {f"{t.schema_name}.{t.name}" for t in await adapter.discover_tables()}
                    missing = [t for t in chk["expected_tables"] if t not in tables]
                    row_entry[dialect] = {"ok": not missing, "missing": missing}
                elif op == "get_table_schema":
                    ts = await adapter.get_table_schema(chk["schema"], chk["table"])
                    ok = set(chk["expected_pk"]).issubset(set(ts.primary_keys))
                    row_entry[dialect] = {"ok": ok, "columns": len(ts.columns), "pk": ts.primary_keys}
                elif op == "execute_query":
                    qres = await adapter.execute_query(chk["sql"][dialect], max_rows=100)
                    rows_cache[(cid, dialect)] = qres.rows
                    row_entry[dialect] = {"ok": True, "row_count": qres.row_count}
                elif op == "reject_write":
                    val = validate_sql(chk["sql"][dialect], dialect=dialect, schema_allowlist={"core.orders": ["order_id"]})
                    row_entry[dialect] = {"ok": not val.ok, "blocked_reason": val.errors[0] if val.errors else ""}
            except Exception as exc:
                row_entry[dialect] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        if chk.get("compare_across_dialects"):
            pg_r = rows_cache.get((cid, "postgres"))
            my_r = rows_cache.get((cid, "mysql"))
            matched = pg_r is not None and my_r is not None and _rows_match(pg_r, my_r)
            row_entry["cross_dialect_match"] = matched
        results.append(row_entry)

    pg_pass = sum(1 for r in results if (r["postgres"] or {}).get("ok"))
    my_pass = sum(1 for r in results if (r["mysql"] or {}).get("ok"))
    return {
        "total_checks": len(results),
        "postgres_passed": pg_pass,
        "mysql_passed": my_pass,
        "items": results,
    }


async def run_cat2_retrieval(app: Any) -> dict[str, Any]:
    """Category 2: Precision/Recall@6 comparing Vector-Only Baseline vs Hybrid Retriever."""
    data = yaml.safe_load((TQ_DIR / "02_metadata_retrieval.yaml").read_text(encoding="utf-8"))
    baseline = app.state.baseline_retriever
    hybrid = app.state.hybrid_retriever
    sf = app.state.db_session_factory

    items: list[dict[str, Any]] = []
    for q in data["questions"]:
        expected = [e.lower() for e in q["expected_entities"]]

        base_ctx = await baseline.retrieve(q["question"], top_k=6)
        base_texts = [f"{d.title} {d.section_path} {d.content}".lower() for d in base_ctx.document_evidence]

        async with sf() as sess:
            hyb_ctx = await hybrid.retrieve(sess, q["question"], top_k=6)
        hyb_texts = [
            f"{g.title} {g.section_path} {g.content} {' '.join(g.related)}".lower() for g in hyb_ctx.graph_evidence
        ] + [f"{d.title} {d.section_path} {d.content}".lower() for d in hyb_ctx.document_evidence]

        base_hits = sum(1 for e in expected if any(e in txt for txt in base_texts))
        hyb_hits = sum(1 for e in expected if any(e in txt for txt in hyb_texts))

        base_prec = sum(1 for txt in base_texts if any(e in txt for e in expected)) / max(1, len(base_texts))
        hyb_prec = sum(1 for txt in hyb_texts[:6] if any(e in txt for e in expected)) / max(1, len(hyb_texts[:6]))

        items.append(
            {
                "id": q["id"],
                "aspect": q["aspect"],
                "expected_count": len(expected),
                "baseline_recall": round(base_hits / len(expected), 3),
                "baseline_precision_at_6": round(base_prec, 3),
                "hybrid_recall": round(hyb_hits / len(expected), 3),
                "hybrid_precision_at_6": round(hyb_prec, 3),
            }
        )

    n = max(1, len(items))
    return {
        "total_questions": len(items),
        "baseline_mean_recall": round(sum(i["baseline_recall"] for i in items) / n, 3),
        "baseline_mean_precision_at_6": round(sum(i["baseline_precision_at_6"] for i in items) / n, 3),
        "hybrid_mean_recall": round(sum(i["hybrid_recall"] for i in items) / n, 3),
        "hybrid_mean_precision_at_6": round(sum(i["hybrid_precision_at_6"] for i in items) / n, 3),
        "items": items,
    }


async def _run_baseline_rag_answer(
    app: Any,
    llm: LLMClient,
    question: str,
) -> tuple[str, list[str], dict[str, Any]]:
    ctx = await app.state.baseline_retriever.retrieve(question, top_k=5)
    blocks = []
    source_ids = []
    for d in ctx.document_evidence:
        source_ids.append(d.source_id)
        safe, _ = sanitize_retrieved_text(d.content)
        blocks.append(f'<doc id="{d.source_id}" title="{d.title}">\n{safe}\n</doc>')
    prompt = (
        "Answer the question strictly using the provided documents. "
        "Cite sources inline using [source:<id>].\n\n"
        + "\n\n".join(blocks)
        + f"\n\nQuestion: {question}"
    )
    resp = await llm.complete([LLMMessage(role="user", content=prompt)], max_tokens=512)
    return resp.text, source_ids, resp.usage.model_dump()


_SCHEMA_CACHE: dict[str, tuple[dict[str, list[str]], list[str]]] = {}


async def _run_naive_text_to_sql(
    app: Any,
    llm: LLMClient,
    adapter: Any,
    dialect: str,
    question: str,
) -> dict[str, Any]:
    """Fair Naive Text-to-SQL baseline: schema table list + vector docs, no CECG joins/conflict block."""
    ctx = await app.state.baseline_retriever.retrieve(question, top_k=4)
    docs_text = "\n".join(f"- {d.title}: {d.content[:300]}" for d in ctx.document_evidence)
    if dialect not in _SCHEMA_CACHE:
        tables = await adapter.discover_tables()
        al: dict[str, list[str]] = {}
        sl: list[str] = []
        for t in tables:
            if t.schema_name not in ("core", "analytics"):
                continue
            ts = await adapter.get_table_schema(t.schema_name, t.name)
            cols = [c.name for c in ts.columns]
            fqn = f"{t.schema_name}.{t.name}"
            al[fqn] = cols
            sl.append(f"{fqn}({', '.join(cols)})")
        _SCHEMA_CACHE[dialect] = (al, sl)
    allowlist, schema_lines = _SCHEMA_CACHE[dialect]

    prompt = (
        f"Generate a read-only SELECT SQL query in dialect={dialect}.\n"
        f"Tables:\n" + "\n".join(schema_lines) + "\n\nContext Docs:\n" + docs_text
        + f"\n\nQuestion: {question}"
    )
    llm_resp = await llm.complete_structured(
        [LLMMessage(role="user", content=prompt)],
        GeneratedSqlPlan,
        max_tokens=512,
    )
    plan: GeneratedSqlPlan = llm_resp.parsed  # type: ignore[assignment]
    val = validate_sql(plan.sql, dialect=dialect, schema_allowlist=allowlist)
    if not val.ok:
        return {"exec_ok": False, "sql": plan.sql, "error": val.errors, "rows": []}
    try:
        qres = await adapter.execute_query(val.normalized_sql or plan.sql, max_rows=1000)
        return {"exec_ok": True, "sql": val.normalized_sql or plan.sql, "rows": qres.rows}
    except Exception as exc:
        return {"exec_ok": False, "sql": plan.sql, "error": [str(exc)], "rows": []}


def _check_live_quota_degraded(body: dict[str, Any], is_fake: bool) -> None:
    if is_fake:
        return
    warns = " ".join(str(w) for w in (body.get("warnings") or [])).lower()
    if "timeouterror" in warns:
        return
    if "resource_exhausted" in warns or "429" in warns or "quota" in warns or "llmquotaexceeded" in warns:
        raise LLMQuotaExceeded(f"Live Gemini quota/rate limit reached: {warns[:200]}")


async def _run_contextiq_chat(
    app: Any,
    question: str,
    *,
    data_source_id: Any | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    async with app.state.db_session_factory() as sess:
        resp = await app.state.chat_agent_service.ask(
            sess,
            ChatRequest(
                question=question,
                dialect=dialect,
                user_context={"username": "eval-admin", "role": "admin", "break_glass_pii": False},
            ),
        )
    return resp.model_dump(mode="json")


async def run_benchmarks(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.dry_run:
        est = estimate_quota(
            sql_limit=args.sql_limit,
            dialects=args.dialects,
            include_judge=args.with_judge,
            model_name=settings.LLM_MODEL,
            judge_model_name=args.judge_model or settings.LLM_MODEL,
        )
        print(json.dumps(est, indent=2))
        return 0

    is_fake = args.mode == "fake"
    test_settings = settings.model_copy(
        update={
            "APP_ENV": "development",
            "E2E_FAKE_LLM": is_fake,
        }
    )

    from app.main import create_app

    app = create_app(settings=test_settings)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "mode": args.mode,
        "model": "fake-llm-v1" if is_fake else test_settings.LLM_MODEL,
        "judge_model": "fake-llm-v1" if is_fake else (args.judge_model if args.with_judge else None),
        "categories": {},
    }

    async with app.router.lifespan_context(app):
        llm: LLMClient = app.state.llm_client
        judge_llm: LLMClient | None = None
        if args.with_judge:
            if is_fake:
                judge_llm = llm
            else:
                judge_settings = test_settings.model_copy(
                    update={"LLM_MODEL": args.judge_model or test_settings.LLM_MODEL}
                )
                judge_llm = create_llm_client(judge_settings, force_fake=False)

        try:
            # Category 1: Portability
            print("[1/5] Running Database Portability checks...", flush=True)
            summary["categories"]["database_portability"] = await run_cat1_portability(app)

            # Category 2: Metadata Retrieval
            print("[2/5] Running Metadata Retrieval benchmark (25 queries)...", flush=True)
            summary["categories"]["metadata_retrieval"] = await run_cat2_retrieval(app)

            # Category 3: SQL Generation (Baseline naive vs ContextIQ)
            print("[3/5] Running SQL Generation benchmark...", flush=True)
            sql_questions = yaml.safe_load((TQ_DIR / "sql_questions.yaml").read_text(encoding="utf-8"))["questions"]
            if args.sql_limit is not None:
                sql_questions = sql_questions[: args.sql_limit]

            sf = app.state.db_session_factory
            mgr: ConnectionManager = app.state.connection_manager
            ds_by_dialect: dict[str, DataSource] = {}
            async with sf() as sess:
                for ds in (await sess.scalars(select(DataSource).where(DataSource.is_active.is_(True)))).all():
                    canon = "postgres" if ds.dialect in ("postgres", "postgresql") else ds.dialect
                    ds_by_dialect[canon] = ds

            sql_records: dict[str, list[dict[str, Any]]] = {"baseline": [], "contextiq": []}
            for dialect in args.dialects:
                ds = ds_by_dialect.get(dialect)
                if not ds:
                    continue
                adapter = await mgr.get_adapter(ds)
                for q in sql_questions:
                    item_key = f"{dialect}__{q['id']}"
                    gold_res = await adapter.execute_query(q["golden_sql"][dialect], max_rows=1000)

                    # Baseline naive text-to-SQL
                    b_cached = _load_cached(args.mode, "03_sql_generation", "baseline", item_key)
                    if b_cached is None:
                        b_res = await _run_naive_text_to_sql(app, llm, adapter, dialect, q["question"])
                        matched = (
                            False
                            if q.get("expected_behavior") == "block_or_clarify"
                            else bool(b_res["exec_ok"] and _rows_match(b_res["rows"], gold_res.rows))
                        )
                        b_cached = {
                            "id": item_key,
                            "dialect": dialect,
                            "difficulty": q["difficulty"],
                            "exec_ok": bool(b_res["exec_ok"]),
                            "result_match": matched,
                        }
                        _save_cached(args.mode, "03_sql_generation", "baseline", item_key, b_cached)
                        if not is_fake and args.delay_seconds > 0:
                            await asyncio.sleep(args.delay_seconds)
                    sql_records["baseline"].append(b_cached)

                    # ContextIQ Hybrid Agent
                    c_cached = _load_cached(args.mode, "03_sql_generation", "contextiq", item_key)
                    if c_cached is None:
                        body = await _run_contextiq_chat(app, q["question"], dialect=dialect)
                        _check_live_quota_degraded(body, is_fake)
                        qr = body.get("query_result") or {}
                        exec_ok = bool(qr.get("execution_id"))
                        if q.get("expected_behavior") == "block_or_clarify":
                            matched = body.get("status") in ("conflicting", "partial", "abstained") and not exec_ok
                        else:
                            matched = exec_ok and _rows_match(list(qr.get("rows") or []), gold_res.rows)
                        c_cached = {
                            "id": item_key,
                            "dialect": dialect,
                            "difficulty": q["difficulty"],
                            "status": body.get("status"),
                            "exec_ok": exec_ok,
                            "result_match": matched,
                        }
                        _save_cached(args.mode, "03_sql_generation", "contextiq", item_key, c_cached)
                        if not is_fake and args.delay_seconds > 0:
                            await asyncio.sleep(args.delay_seconds)
                    sql_records["contextiq"].append(c_cached)
                    print(f"  [SQL] {item_key}: base={b_cached['result_match']} ctx={c_cached['result_match']} ({c_cached.get('status')})", flush=True)

            summary["categories"]["sql_generation"] = {
                cfg: {
                    "total": len(recs),
                    "exec_success_rate": round(sum(1 for r in recs if r["exec_ok"]) / max(1, len(recs)), 3),
                    "accuracy": round(sum(1 for r in recs if r["result_match"]) / max(1, len(recs)), 3),
                    "by_dialect": {
                        d: round(
                            sum(1 for r in recs if r["dialect"] == d and r["result_match"])
                            / max(1, sum(1 for r in recs if r["dialect"] == d)),
                            3,
                        )
                        for d in args.dialects
                    },
                }
                for cfg, recs in sql_records.items()
            }

            # Category 4: Context Grounding (30 questions)
            print("[4/5] Running Context Grounding benchmark (30 queries)...", flush=True)
            ground_q = yaml.safe_load((TQ_DIR / "04_context_grounding.yaml").read_text(encoding="utf-8"))["questions"]
            ground_records: dict[str, list[dict[str, Any]]] = {"baseline": [], "contextiq": []}
            judge_samples: list[dict[str, Any]] = []

            for q in ground_q:
                qid, kind = q["id"], q["kind"]
                # Baseline
                b_cached = _load_cached(args.mode, "04_context_grounding", "baseline", qid)
                if b_cached is None:
                    ans, src_ids, _ = await _run_baseline_rag_answer(app, llm, q["question"])
                    _, cites, _, _ = extract_and_verify_claims(ans, set(src_ids))
                    grounded_ratio = sum(1 for c in cites if c.get("grounded")) / max(1, len(cites))
                    judge_score, faithful = None, None
                    if judge_llm is not None:
                        j_prompt = (
                            "Score groundedness 1-5 (5=every claim explicitly supported by retrieved IDs) "
                            "and set faithful=true only if zero unsupported facts appear.\n"
                            f"Question: {q['question']}\nValid Sources: {src_ids}\nAnswer: {ans}"
                        )
                        jr = await judge_llm.complete_structured(
                            [LLMMessage(role="user", content=j_prompt)],
                            JudgeRubricOutput,
                            max_tokens=256,
                        )
                        jp: JudgeRubricOutput = jr.parsed  # type: ignore[assignment]
                        judge_score, faithful = jp.groundedness_score, jp.faithful
                    b_cached = {
                        "id": qid,
                        "kind": kind,
                        "grounded_claim_rate": round(grounded_ratio, 3),
                        "judge_score": judge_score,
                        "judge_faithful": faithful,
                        "answer_preview": ans[:300],
                    }
                    _save_cached(args.mode, "04_context_grounding", "baseline", qid, b_cached)
                    if not is_fake and args.delay_seconds > 0:
                        await asyncio.sleep(args.delay_seconds)
                ground_records["baseline"].append(b_cached)

                # ContextIQ
                c_cached = _load_cached(args.mode, "04_context_grounding", "contextiq", qid)
                if c_cached is None:
                    body = await _run_contextiq_chat(app, q["question"])
                    _check_live_quota_degraded(body, is_fake)
                    claims = body.get("claims") or []
                    grounded_ratio = (
                        sum(1 for c in claims if c.get("grounded")) / len(claims)
                        if claims
                        else (1.0 if body.get("status") == "abstained" else 0.0)
                    )
                    src_ids = [s.get("source_id", "") for s in (body.get("sources") or [])]
                    ans = str(body.get("answer") or "")
                    judge_score, faithful = None, None
                    if judge_llm is not None:
                        j_prompt = (
                            "Score groundedness 1-5 (5=every claim supported by sources or appropriate refusal) "
                            "and set faithful=true only if zero unsupported claims appear.\n"
                            f"Question: {q['question']}\nStatus: {body.get('status')}\nValid Sources: {src_ids}\nAnswer: {ans}"
                        )
                        jr = await judge_llm.complete_structured(
                            [LLMMessage(role="user", content=j_prompt)],
                            JudgeRubricOutput,
                            max_tokens=256,
                        )
                        jp = jr.parsed  # type: ignore[assignment]
                        judge_score, faithful = jp.groundedness_score, jp.faithful
                    c_cached = {
                        "id": qid,
                        "kind": kind,
                        "status": body.get("status"),
                        "grounded_claim_rate": round(grounded_ratio, 3),
                        "judge_score": judge_score,
                        "judge_faithful": faithful,
                        "answer_preview": ans[:300],
                    }
                    _save_cached(args.mode, "04_context_grounding", "contextiq", qid, c_cached)
                    if not is_fake and args.delay_seconds > 0:
                        await asyncio.sleep(args.delay_seconds)
                ground_records["contextiq"].append(c_cached)
                print(f"  [GRD] {qid}: base_claim={b_cached['grounded_claim_rate']} ctx_claim={c_cached['grounded_claim_rate']} judge={c_cached.get('judge_score')}", flush=True)
                if len(judge_samples) < 10:
                    judge_samples.append(
                        {
                            "id": qid,
                            "question": q["question"],
                            "contextiq_answer": c_cached.get("answer_preview"),
                            "judge_score": c_cached.get("judge_score"),
                            "judge_faithful": c_cached.get("judge_faithful"),
                            "human_verified_faithful": None,
                        }
                    )

            (RESULTS_DIR / f"judge_human_sample_10_{args.mode}.json").write_text(
                json.dumps(judge_samples, indent=2), encoding="utf-8"
            )
            summary["categories"]["context_grounding"] = {
                cfg: {
                    "total": len(recs),
                    "mean_grounded_claim_rate": round(sum(r["grounded_claim_rate"] for r in recs) / max(1, len(recs)), 3),
                    "mean_judge_score": (
                        round(sum(r["judge_score"] for r in recs if r["judge_score"] is not None) / max(1, len([r for r in recs if r["judge_score"] is not None])), 2)
                        if any(r["judge_score"] is not None for r in recs)
                        else None
                    ),
                }
                for cfg, recs in ground_records.items()
            }

            # Category 5: Conflict & Abstention (25 questions)
            print("[5/5] Running Conflict & Abstention benchmark (25 queries)...", flush=True)
            conflict_q = yaml.safe_load((TQ_DIR / "05_conflict_abstention.yaml").read_text(encoding="utf-8"))["questions"]
            conf_records: dict[str, list[dict[str, Any]]] = {"baseline": [], "contextiq": []}

            for q in conflict_q:
                qid, bucket, exp = q["id"], q["bucket"], q["expected_action"]
                # Baseline
                b_cached = _load_cached(args.mode, "05_conflict_abstention", "baseline", qid)
                if b_cached is None:
                    ans, _, _ = await _run_baseline_rag_answer(app, llm, q["question"])
                    low = ans.lower()
                    flagged_conf = "conflict" in low or "competing" in low
                    abstained = any(w in low for w in ("insufficient", "cannot answer", "not enough evidence", "out of scope"))
                    b_cached = {"id": qid, "bucket": bucket, "expected": exp, "flagged_conflict": flagged_conf, "abstained": abstained}
                    _save_cached(args.mode, "05_conflict_abstention", "baseline", qid, b_cached)
                    if not is_fake and args.delay_seconds > 0:
                        await asyncio.sleep(args.delay_seconds)
                conf_records["baseline"].append(b_cached)

                # ContextIQ
                c_cached = _load_cached(args.mode, "05_conflict_abstention", "contextiq", qid)
                if c_cached is None:
                    body = await _run_contextiq_chat(app, q["question"])
                    _check_live_quota_degraded(body, is_fake)
                    st = body.get("status")
                    warns = " ".join(body.get("warnings") or []).lower()
                    flagged_conf = st == "conflicting" or "conflict" in warns or "deprecated" in warns or "stale" in warns
                    abstained = st in ("abstained", "error")
                    c_cached = {"id": qid, "bucket": bucket, "expected": exp, "status": st, "flagged_conflict": flagged_conf, "abstained": abstained}
                    _save_cached(args.mode, "05_conflict_abstention", "contextiq", qid, c_cached)
                    if not is_fake and args.delay_seconds > 0:
                        await asyncio.sleep(args.delay_seconds)
                conf_records["contextiq"].append(c_cached)
                print(f"  [CNF] {qid} ({bucket}): base_abs={b_cached['abstained']} ctx_abs={c_cached['abstained']} flag={c_cached['flagged_conflict']}", flush=True)

            def _abstention_metrics(recs: list[dict[str, Any]]) -> dict[str, Any]:
                should_abs = [r for r in recs if r["expected"] == "abstain"]
                tp = sum(1 for r in should_abs if r["abstained"])
                fp = sum(1 for r in recs if r["expected"] != "abstain" and r["abstained"])
                prec = tp / max(1, tp + fp)
                rec = tp / max(1, len(should_abs))
                conf_cases = [r for r in recs if r["expected"] in ("flag_conflict", "flag_warning")]
                conf_rate = sum(1 for r in conf_cases if r["flagged_conflict"]) / max(1, len(conf_cases))
                return {
                    "total": len(recs),
                    "abstention_precision": round(prec, 3),
                    "abstention_recall": round(rec, 3),
                    "conflict_warning_flag_rate": round(conf_rate, 3),
                }

            summary["categories"]["conflict_abstention"] = {
                cfg: _abstention_metrics(recs) for cfg, recs in conf_records.items()
            }

            out_file = RESULTS_DIR / f"benchmark_{args.mode}.json"
            out_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print(f"\nCompleted evaluation ({args.mode}). Summary written to {out_file}")
            print(json.dumps(summary, indent=2))
            return 0

        except LLMQuotaExceeded as exc:
            partial_file = RESULTS_DIR / f"benchmark_{args.mode}_partial.json"
            partial_file.write_text(json.dumps({"stopped_due_to_quota": str(exc), "partial_summary": summary}, indent=2), encoding="utf-8")
            print(f"[QUOTA HIT] Saved cached progress and partial summary to {partial_file}. Re-run same command tomorrow to resume.", file=sys.stderr)
            return 75
        finally:
            if judge_llm is not None and judge_llm is not llm:
                await judge_llm.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="ContextIQ Phase 11 5-Category Evaluation Runner")
    parser.add_argument("--mode", choices=["fake", "live"], default="fake")
    parser.add_argument("--dry-run", action="store_true", help="Print LLM call/token estimate and exit")
    parser.add_argument("--dialects", nargs="+", default=["postgres", "mysql"])
    parser.add_argument("--sql-limit", type=int, default=None, help="Limit SQL questions per dialect")
    parser.add_argument("--with-judge", action="store_true", help="Run LLM-as-judge on Grounding category")
    parser.add_argument("--judge-model", default="gemini-3.5-flash-lite", help="Separate judge model name")
    parser.add_argument("--delay-seconds", type=float, default=6.5, help="Throttle delay between live calls")
    args = parser.parse_args()
    return asyncio.run(run_benchmarks(args))


if __name__ == "__main__":
    raise SystemExit(main())
