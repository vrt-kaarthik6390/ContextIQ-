"""Phase 8 SQL benchmark runner evaluating dialect SQL generation and result-set accuracy."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import select

# Support running both from repo root and inside /app container
if Path("/app/app").is_dir() and "/app" not in sys.path:
    sys.path.insert(0, "/app")
elif Path("backend/app").is_dir() and "backend" not in sys.path:
    sys.path.insert(0, str(Path("backend").resolve()))

from app.core.config import get_settings  # noqa: E402
from app.database.connection.manager import ConnectionManager  # noqa: E402
from app.database.connection.models import DataSource  # noqa: E402
from app.database.connection.registry import create_default_registry  # noqa: E402
from app.database.connection.secrets import SecretsCipher  # noqa: E402
from app.db.session import create_engine, create_session_factory  # noqa: E402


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
    na = _norm_cell(a)
    nb = _norm_cell(b)
    if na is None or nb is None:
        return na is None and nb is None
    if isinstance(na, float) and isinstance(nb, float):
        return abs(na - nb) <= max(tol, 1e-4 * abs(nb))
    return na == nb


def _rows_match(
    gen_rows: list[dict[str, Any]],
    gold_rows: list[dict[str, Any]],
    tol: float = 0.01,
) -> bool:
    """Order-insensitive multiset comparison over sorted normalized row tuples."""
    if len(gen_rows) != len(gold_rows):
        return False
    if not gold_rows:
        return True

    def _row_sig(row: dict[str, Any]) -> list[Any]:
        vals = [_norm_cell(v) for v in row.values()]
        return sorted(vals, key=lambda x: (x is None, str(type(x).__name__), str(x)))

    remaining = [_row_sig(r) for r in gold_rows]
    for g_row in gen_rows:
        g_sig = _row_sig(g_row)
        matched_idx: int | None = None
        for idx, cand in enumerate(remaining):
            if len(cand) != len(g_sig):
                continue
            if all(_cells_equal(ga, gb, tol=tol) for ga, gb in zip(g_sig, cand, strict=True)):
                matched_idx = idx
                break
        if matched_idx is None:
            return False
        remaining.pop(matched_idx)
    return True


async def _ask_agent_http(
    client: httpx.AsyncClient,
    *,
    question: str,
    data_source_id: str,
    dialect: str,
) -> dict[str, Any]:
    resp = await client.post(
        "/api/v1/chat",
        json={
            "question": question,
            "data_source_id": data_source_id,
            "dialect": dialect,
        },
    )
    resp.raise_for_status()
    return dict(resp.json())


async def run_benchmark(
    *,
    yaml_path: Path,
    dialects: list[str],
    api_url: str,
    delay_seconds: float,
    limit: int | None,
    verify_golden_only: bool,
    out_json: Path | None,
) -> int:
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    questions: list[dict[str, Any]] = list(data.get("questions") or [])
    if limit is not None:
        questions = questions[:limit]

    settings = get_settings()
    eng = create_engine(settings.DATABASE_URL)
    sf = create_session_factory(eng)
    cipher = SecretsCipher(settings.SECRETS_ENCRYPTION_KEY)
    mgr = ConnectionManager(registry=create_default_registry(), cipher=cipher)
    records: list[dict[str, Any]] = []

    app = None
    try:
        ds_by_dialect: dict[str, DataSource] = {}
        async with sf() as sess:
            all_ds = list(
                (await sess.scalars(select(DataSource).where(DataSource.is_active.is_(True)))).all()
            )
            for ds in all_ds:
                canon = "postgres" if ds.dialect in ("postgres", "postgresql") else ds.dialect
                ds_by_dialect[canon] = ds

        http_client: httpx.AsyncClient | None = None
        if not verify_golden_only:
            if api_url:
                http_client = httpx.AsyncClient(base_url=api_url.rstrip("/"), timeout=120.0)
            else:
                from app.main import create_app

                app = create_app(settings=settings)
                await app.router.lifespan_context(app).__aenter__()

        for dialect in dialects:
            if dialect not in ds_by_dialect:
                print(f"[SKIP] No active data source for dialect={dialect}", flush=True)
                continue
            ds = ds_by_dialect[dialect]
            adapter = await mgr.get_adapter(ds)
            try:
                for q in questions:
                    qid = q["id"]
                    diff = q["difficulty"]
                    expected_behavior = q.get("expected_behavior", "execute")
                    gold_sql = q["golden_sql"][dialect]
                    gold_res = await adapter.execute_query(gold_sql, max_rows=1000)

                    if verify_golden_only:
                        ok = gold_res.row_count >= 0
                        records.append(
                            {
                                "id": qid,
                                "dialect": dialect,
                                "difficulty": diff,
                                "expected_behavior": expected_behavior,
                                "golden_rows": gold_res.row_count,
                                "exec_ok": ok,
                                "result_match": ok,
                                "status": "golden_only",
                            }
                        )
                        print(
                            f"[GOLD] {dialect:8s} {qid:32s} rows={gold_res.row_count}",
                            flush=True,
                        )
                        continue

                    if http_client is not None:
                        body = await _ask_agent_http(
                            http_client,
                            question=q["question"],
                            data_source_id=str(ds.id),
                            dialect=dialect,
                        )
                    else:
                        from app.agents.state import ChatRequest

                        assert app is not None
                        async with app.state.db_session_factory() as sess:
                            chat_resp = await app.state.chat_agent_service.ask(
                                sess,
                                ChatRequest(
                                    question=q["question"],
                                    data_source_id=ds.id,
                                    dialect=dialect,
                                ),
                            )
                            body = chat_resp.model_dump(mode="json")

                    qr = body.get("query_result") or {}
                    exec_ok = bool(qr.get("execution_id"))
                    if expected_behavior == "block_or_clarify":
                        matched = (
                            body.get("status") in ("conflicting", "partial", "abstained")
                            and not exec_ok
                        )
                    else:
                        matched = exec_ok and _rows_match(
                            list(qr.get("rows") or []),
                            gold_res.rows,
                        )

                    records.append(
                        {
                            "id": qid,
                            "dialect": dialect,
                            "difficulty": diff,
                            "expected_behavior": expected_behavior,
                            "status": body.get("status"),
                            "exec_ok": exec_ok,
                            "result_match": matched,
                            "gen_sql": body.get("sql"),
                            "gold_rows": gold_res.row_count,
                            "gen_rows": qr.get("row_count"),
                            "warnings": (body.get("warnings") or [])[:2],
                        }
                    )
                    print(
                        f"[{dialect:8s}] {qid:32s} diff={diff:14s} "
                        f"status={str(body.get('status')):11s} "
                        f"exec={exec_ok!s:5s} match={matched!s:5s}",
                        flush=True,
                    )
                    if delay_seconds > 0:
                        await asyncio.sleep(delay_seconds)
            finally:
                await adapter.close()

        if http_client is not None:
            await http_client.aclose()
    finally:
        await eng.dispose()

    by_dialect: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_diff: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_dialect[r["dialect"]].append(r)
        by_diff[r["difficulty"]].append(r)

    print("\n=== SQL Benchmark Summary ===", flush=True)
    for d, items in sorted(by_dialect.items()):
        exec_items = [x for x in items if x["expected_behavior"] == "execute"]
        exec_rate = (
            100.0 * sum(1 for x in exec_items if x["exec_ok"]) / len(exec_items)
            if exec_items
            else 0.0
        )
        acc = 100.0 * sum(1 for x in items if x["result_match"]) / len(items) if items else 0.0
        print(
            f"Dialect={d:8s} | total={len(items):2d} | exec_rate={exec_rate:5.1f}% "
            f"| accuracy={acc:5.1f}%",
            flush=True,
        )

    print("\n--- By Difficulty ---", flush=True)
    for diff, items in sorted(by_diff.items()):
        exec_items = [x for x in items if x["expected_behavior"] == "execute"]
        exec_rate = (
            100.0 * sum(1 for x in exec_items if x["exec_ok"]) / len(exec_items)
            if exec_items
            else 0.0
        )
        acc = 100.0 * sum(1 for x in items if x["result_match"]) / len(items) if items else 0.0
        print(
            f"Difficulty={diff:15s} | total={len(items):2d} | exec_rate={exec_rate:5.1f}% "
            f"| accuracy={acc:5.1f}%",
            flush=True,
        )

    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(records, indent=2), encoding="utf-8")
        print(f"\nSaved detailed results to {out_json}", flush=True)

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ContextIQ Phase 8 SQL evaluation benchmark.")
    parser.add_argument(
        "--questions",
        type=Path,
        default=Path("/evaluation/test_questions/sql_questions.yaml"),
    )
    parser.add_argument("--dialects", default="postgres,mysql")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--delay-seconds", type=float, default=0.5)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--verify-golden-only", action="store_true")
    parser.add_argument("--out-json", type=Path, default=None)
    args = parser.parse_args()

    dialects = [d.strip() for d in args.dialects.split(",") if d.strip()]
    raise SystemExit(
        asyncio.run(
            run_benchmark(
                yaml_path=args.questions,
                dialects=dialects,
                api_url=args.api_url,
                delay_seconds=args.delay_seconds,
                limit=args.limit,
                verify_golden_only=args.verify_golden_only,
                out_json=args.out_json,
            )
        )
    )


if __name__ == "__main__":
    main()
