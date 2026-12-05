"""Intent classification node: cheap rule pre-check + structured LLM fallback."""

from __future__ import annotations

import re
import time
from typing import Any

from pydantic import BaseModel, Field

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.state import AgentState, IntentType
from app.llm.base import LLMMessage
from app.llm.exceptions import LLMError, LLMQuotaExceeded

_OUT_OF_SCOPE_RE = re.compile(
    r"\b(weather|forecast|joke|poem|recipe|president|capital\s+of|sports|movie|song)\b",
    re.I,
)
_LINEAGE_RE = re.compile(
    r"\b(lineage|upstream|downstream|derived\s+from|depends\s+on|built\s+from|"
    r"feeds\s+into|impact\s+of|what\s+uses)\b",
    re.I,
)
_DATASET_RE = re.compile(
    r"\b(schema|columns?|table\s+structure|foreign\s+keys?|primary\s+key|"
    r"who\s+owns\s+table|dataset\s+info|describe\s+table)\b",
    re.I,
)
_ANALYTICS_RE = re.compile(
    r"^(?:how\s+many|count\b|calculate\b|compute\b|sum\b|find\b|show\b|which\s+\d+|"
    r"what\s+(?:is|was|were|are)\s+(?:the\s+)?(?:total|sum|average|avg|mean|min|minimum|"
    r"max|maximum|top\s+\d+|overall|number\s+of|count\s+of))|"
    r"\b(?:per\s+month|per\s+day|by\s+month|by\s+segment|by\s+country|by\s+category|"
    r"by\s+status|in\s+q[1-4]\s+\d{4}|in\s+(?:january|february|march|april|may|june|july|"
    r"august|september|october|november|december)\s+\d{4}|"
    r"last\s+(?:month|quarter|week|year))\b",
    re.I,
)
_DEFINITION_RE = re.compile(
    r"\b(what\s+(?:is|are)(?:\s+(?:an?|the))?\b|define\b|definition\s+of|"
    r"formula\s+for|meaning\s+of|what\s+does\s+.+\s+mean|"
    r"how\s+is\s+.+\s+defined|who\s+owns)\b",
    re.I,
)
_DOC_RE = re.compile(
    r"\b(policy|policies|pii|masking|onboarding|handbook|faq|guide|documentation|"
    r"workflow|approval\s+process)\b",
    re.I,
)


class IntentClassificationResult(BaseModel):
    """Structured LLM output for ambiguous intent classification."""

    intent: IntentType
    confidence: float = Field(ge=0.0, le=1.0)
    clarification_question: str | None = None


def rule_based_intent(question: str) -> tuple[IntentType, float]:
    """Deterministic zero-LLM pre-classifier returning `(intent, confidence)`."""
    cleaned = question.strip()
    if len(cleaned) < 4:
        return "out_of_scope", 0.30
    if _OUT_OF_SCOPE_RE.search(cleaned):
        return "out_of_scope", 0.95
    if _LINEAGE_RE.search(cleaned):
        return "lineage", 0.92
    if _DATASET_RE.search(cleaned):
        return "dataset_info", 0.90
    if _ANALYTICS_RE.search(cleaned):
        return "analytics_query", 0.88
    if _DOC_RE.search(cleaned):
        return "documentation", 0.88
    if _DEFINITION_RE.search(cleaned):
        return "metric_definition", 0.90
    return "metric_definition", 0.50


async def run_classify_intent(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Classify user question intent using rule pre-check and optional 1 LLM call."""
    started = time.perf_counter()
    question = state["question"].strip()
    trace = list(state.get("trace") or [])
    errors = list(state.get("errors") or [])
    tool_calls: list[str] = ["rule_precheck"]

    intent, conf = rule_based_intent(question)
    clarification: str | None = None

    if conf < 0.75:
        tool_calls.append("llm.complete_structured")
        prompt = (
            "Classify the user's enterprise intelligence question into one of: "
            "metric_definition, dataset_info, lineage, documentation, analytics_query, "
            "out_of_scope. "
            "If the request is too vague to identify any metric, table, policy, or question, "
            "set confidence < 0.55 and provide a concise clarification_question.\n"
            f"Question: {question}"
        )
        try:
            resp = await runtime.llm_client.complete_structured(
                [LLMMessage(role="user", content=prompt)],
                IntentClassificationResult,
            )
            if isinstance(resp.parsed, IntentClassificationResult):
                intent = resp.parsed.intent
                conf = float(resp.parsed.confidence)
                if conf < 0.55:
                    clarification = (
                        resp.parsed.clarification_question
                        or "Could you clarify which metric, table, or policy you are asking about?"
                    )
        except (LLMQuotaExceeded, LLMError, ValueError) as exc:
            errors.append(f"Intent classifier fell back to deterministic rules: {exc}")
            if conf < 0.45:
                clarification = (
                    "Could you clarify which metric, dataset, lineage path, or policy you need?"
                )

    trace.append(
        build_trace_entry(
            "classify_intent",
            started,
            tool_calls=tool_calls,
            detail=f"intent={intent} conf={conf:.2f}",
        )
    )
    return {
        "intent": intent,
        "intent_confidence": conf,
        "clarification_question": clarification,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
