import type { components } from "@/lib/api/schema";

export type Schema = components["schemas"];

export type CurrentUser = Schema["CurrentUserResponse"];
export type TokenResponse = Schema["TokenResponse"];
export type HealthResponse = Schema["HealthResponse"];
export type DatabaseHealthResponse = Schema["DatabaseHealthResponse"];

export type ChatRequest = Schema["ChatRequest"];
export type ChatResponse = Schema["ChatResponse"];
export type ChatSessionSummary = Schema["ChatSessionSummary"];
export type ChatSessionDetail = Schema["ChatSessionDetail"];
export type ChatMessageRecord = Schema["ChatMessageRecord"];
export type SourceCitation = Schema["SourceCitation"];
export type ClaimAttribution = Schema["ClaimAttribution"];
export type TraceStep = Schema["TraceStep"];
export type ResponseProvenanceDetail = Schema["ResponseProvenanceDetail"];

export type DataSourceResponse = Schema["DataSourceResponse"];
export type DataSourceCreate = Schema["DataSourceCreate"];
export type ConnectionTestResult = Schema["ConnectionTestResult"];
export type ScanResult = Schema["ScanResult"];
export type MetadataProviderResponse = Schema["MetadataProviderResponse"];
export type MetadataProviderCreate = Schema["MetadataProviderCreate"];
export type MetadataConnectionTestResult = Schema["MetadataConnectionTestResult"];
export type McpServerResponse = Schema["McpServerResponse"];
export type McpServerCreate = Schema["McpServerCreate"];
export type McpServerTestResult = Schema["McpServerTestResult"];
export type McpToolInfo = Schema["McpToolInfo"];
export type SyncRunResponse = Schema["SyncRunResponse"];
export type FreshnessReportResponse = Schema["FreshnessReportResponse"];

export type EntitySummary = Schema["EntitySummary"];
export type EntitySearchResponse = Schema["EntitySearchResponse"];
export type EntityDetailResponse = Schema["EntityDetailResponse"];
export type NeighborResponse = Schema["NeighborResponse"];
export type ContextLineageResponse = Schema["ContextLineageResponse"];
export type DocumentResponse = Schema["DocumentResponse"];
export type RetrievedContext = Schema["RetrievedContext"];

export type OwnerResponse = Schema["OwnerResponse"];
export type MetricResponse = Schema["MetricResponse"];
export type GlossaryTermResponse = Schema["GlossaryTermResponse"];
export type ConflictResponse = Schema["ConflictResponse"];
export type PolicyResponse = Schema["PolicyResponse"];
export type GovernanceReport = Schema["GovernanceReport"];

export type AuditLogRecord = Schema["AuditLogRecord"];
export type SourceAccessRuleResponse = Schema["SourceAccessRuleResponse"];
export type SourceAccessRuleCreate = Schema["SourceAccessRuleCreate"];

export interface ConfidenceComponentsPayload {
  authority_score: number;
  freshness_score: number;
  agreement_score: number;
  coverage_score: number;
  validation_score: number;
}

export interface ConfidenceBreakdownPayload {
  score: number;
  status: string;
  components: ConfidenceComponentsPayload;
  weights: Record<string, number>;
  explanation: string;
}

export interface SqlValidationSummary {
  ok?: boolean;
  errors?: string[];
  warnings?: string[];
  dialect?: string;
  tables_touched?: string[];
  columns_touched?: string[];
  limit_applied?: number | null;
  explain_ok?: boolean | null;
}

export interface QueryResultPayload {
  execution_id?: string;
  dialect?: string;
  sql?: string;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  truncated?: boolean;
  elapsed_ms?: number;
  warnings?: string[];
}
