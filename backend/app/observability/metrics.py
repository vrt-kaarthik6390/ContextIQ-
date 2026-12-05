"""Lightweight Prometheus text-format metrics registry and /metrics endpoint."""

from __future__ import annotations

import threading
from collections import defaultdict

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

router = APIRouter(tags=["observability"])

_LOCK = threading.Lock()
_HTTP_REQUESTS: dict[tuple[str, str, str], int] = defaultdict(int)
_HTTP_DURATION_SUM: dict[str, float] = defaultdict(float)
_HTTP_DURATION_COUNT: dict[str, int] = defaultdict(int)
_SQL_OUTCOMES: dict[str, int] = defaultdict(int)


def _normalize_path(path: str) -> str:
    """Collapse UUID/numeric IDs to bounded cardinality route labels."""
    parts = [p for p in path.split("/") if p]
    if not parts:
        return "/"
    norm: list[str] = []
    for seg in parts[:5]:
        if len(seg) >= 32 and "-" in seg:
            norm.append(":id")
        elif seg.isdigit():
            norm.append(":num")
        else:
            norm.append(seg)
    return "/" + "/".join(norm)


def record_http_request(method: str, path: str, status_code: int, duration_seconds: float) -> None:
    """Record a completed HTTP request count and duration."""
    norm_path = _normalize_path(path)
    if norm_path == "/metrics":
        return
    with _LOCK:
        _HTTP_REQUESTS[(method.upper(), norm_path, str(status_code))] += 1
        _HTTP_DURATION_SUM[norm_path] += max(0.0, duration_seconds)
        _HTTP_DURATION_COUNT[norm_path] += 1


def record_sql_outcome(outcome: str) -> None:
    """Record SQL validation/execution outcomes (`allowed` | `blocked`)."""
    with _LOCK:
        _SQL_OUTCOMES[outcome] += 1


def render_prometheus_text() -> str:
    """Render current counters in Prometheus 0.0.4 text exposition format."""
    lines = [
        "# HELP contextiq_http_requests_total Total HTTP requests handled by backend.",
        "# TYPE contextiq_http_requests_total counter",
    ]
    with _LOCK:
        for (method, path, code), count in sorted(_HTTP_REQUESTS.items()):
            lines.append(
                f'contextiq_http_requests_total{{method="{method}",'
                f'path="{path}",status="{code}"}} {count}'
            )
        lines.extend(
            [
                "# HELP contextiq_http_request_duration_seconds_sum Cumulative latency in seconds.",
                "# TYPE contextiq_http_request_duration_seconds_sum counter",
            ]
        )
        for path, total_s in sorted(_HTTP_DURATION_SUM.items()):
            lines.append(
                f'contextiq_http_request_duration_seconds_sum{{path="{path}"}} {total_s:.6f}'
            )
        lines.extend(
            [
                "# HELP contextiq_http_request_duration_seconds_count Count of timed requests.",
                "# TYPE contextiq_http_request_duration_seconds_count counter",
            ]
        )
        for path, cnt in sorted(_HTTP_DURATION_COUNT.items()):
            lines.append(
                f'contextiq_http_request_duration_seconds_count{{path="{path}"}} {cnt}'
            )
        lines.extend(
            [
                "# HELP contextiq_sql_outcomes_total SQL engine outcomes by classification.",
                "# TYPE contextiq_sql_outcomes_total counter",
            ]
        )
        for outcome, cnt in sorted(_SQL_OUTCOMES.items()):
            lines.append(f'contextiq_sql_outcomes_total{{outcome="{outcome}"}} {cnt}')
    return "\n".join(lines) + "\n"


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> PlainTextResponse:
    """Expose Prometheus scrape endpoint."""
    return PlainTextResponse(
        content=render_prometheus_text(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
