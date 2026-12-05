"""LangGraph AgentState, intent enums, and Phase 7 structured response contracts."""

from __future__ import annotations

from typing import Any, Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel, Field

IntentType = Literal[
    "metric_definition",
    "dataset_info",
    "lineage",
    "documentation",
    "analytics_query",
    "out_of_scope",
]
ResponseStatus = Literal["verified", "partial", "conflicting", "abstained", "error"]
DecisionType = Literal["answer", "needs_sql", "abstain", "clarify"]


class RetrievalPlan(BaseModel):
    """Deterministic source routing plan decided from classified intent."""

    use_graph: bool = True
    use_documents: bool = True
    use_live_schema: bool = False
    use_metadata_provider: bool = False
    reason: str = ""


class MetricSummary(BaseModel):
    """Primary resolved metric metadata returned inside AgentResponse."""

    name: str
    definition: str
    approval_status: str | None = None


class SourceCitation(BaseModel):
    """Attributed source evidence item backing claims in the agent answer."""

    source_id: str
    source_type: str
    title: str
    section_path: str | None = None
    provider: str
    authority_level: Literal["authoritative", "provisional", "unreliable"]
    snippet: str | None = None
    retrieval_path: Literal["native", "mcp", "local"] = "native"
    retrieved_at: str | None = None
    freshness: str | None = None


class ClaimAttribution(BaseModel):
    """Single factual claim paired with verifying evidence source IDs."""

    statement: str
    evidence_ids: list[str] = Field(default_factory=list)
    grounded: bool = True


class TraceStep(BaseModel):
    """Execution telemetry entry recorded per visited LangGraph node."""

    node: str
    status: Literal["ok", "skipped", "error", "stub"] = "ok"
    elapsed_ms: float = 0.0
    tool_calls: list[str] = Field(default_factory=list)
    detail: str | None = None


class AgentResponse(BaseModel):
    """Canonical structured answer contract with Phase 9 confidence & claim attribution."""

    response_id: str | None = None
    answer: str
    status: ResponseStatus
    confidence: float | None = None
    confidence_breakdown: dict[str, Any] | None = None
    claims: list[ClaimAttribution] = Field(default_factory=list)
    metric: MetricSummary | None = None
    sources: list[SourceCitation] = Field(default_factory=list)
    owner: str | None = None
    lineage: list[str] = Field(default_factory=list)
    sql: str | None = None
    query_result: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    """Payload for POST /api/v1/chat and POST /api/v1/chat/stream."""

    question: str = Field(..., min_length=1, max_length=4000)
    session_id: UUID | None = None
    data_source_id: UUID | None = None
    dialect: str | None = None
    user_context: dict[str, Any] = Field(default_factory=dict)


class ChatResponse(AgentResponse):
    """Full HTTP response combining AgentResponse fields with session & execution trace."""

    session_id: UUID
    message_id: UUID
    intent: IntentType
    decision: DecisionType
    trace: list[TraceStep] = Field(default_factory=list)


class ChatSessionSummary(BaseModel):
    """Summary item for GET /api/v1/chat/sessions."""

    id: UUID
    title: str
    created_at: Any
    updated_at: Any


class ChatMessageRecord(BaseModel):
    """Persisted message row returned by GET /api/v1/chat/sessions/{id}."""

    id: UUID
    session_id: UUID
    role: Literal["user", "assistant"]
    content: str
    structured_response: dict[str, Any] | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    created_at: Any


class ChatSessionDetail(ChatSessionSummary):
    """Session header with ordered chat messages."""

    messages: list[ChatMessageRecord] = Field(default_factory=list)


class AgentState(TypedDict, total=False):
    """Mutable state dictionary carried across ContextIQ LangGraph nodes."""

    question: str
    session_id: str
    user_context: dict[str, Any]
    intent: IntentType
    intent_confidence: float
    clarification_question: str | None
    retrieval_plan: dict[str, Any]
    metadata_evidence: list[dict[str, Any]]
    schema_context: list[dict[str, Any]]
    document_evidence: list[dict[str, Any]]
    canonical_context: dict[str, Any]
    conflicts: list[dict[str, Any]]
    evidence_assessment: dict[str, Any]
    decision: DecisionType
    selected_data_source: dict[str, Any]
    sql_context: dict[str, Any]
    sql: str | None
    sql_tables_used: list[str]
    sql_assumptions: list[str]
    sql_metric_used: str | None
    sql_validation: dict[str, Any]
    sql_attempts: int
    sql_attempt_log: list[dict[str, Any]]
    sql_repair_feedback: list[str]
    sql_blocked_reason: str | None
    sql_blocked_status: Literal["conflicting", "partial"] | None
    filtered_restricted_assets: list[str]
    permission_denied_reason: str | None
    query_result: dict[str, Any] | None
    response: dict[str, Any]
    trace: list[dict[str, Any]]
    errors: list[str]
    step_count: int
