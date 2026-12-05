import { apiClient, unwrapResult } from "@/lib/api/client";
import type {
  ConflictResponse,
  GlossaryTermResponse,
  GovernanceReport,
  MetricResponse,
  OwnerResponse,
  PolicyResponse,
} from "./types";

export async function listOwners(): Promise<OwnerResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/governance/owners"));
}

export async function listMetrics(): Promise<MetricResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/governance/metrics"));
}

export async function transitionMetricStatus(
  metricId: string,
  toStatus: "draft" | "in_review" | "approved" | "deprecated",
  changedBy: string = "admin",
  comment?: string
): Promise<MetricResponse> {
  return unwrapResult(
    await apiClient.POST("/api/v1/governance/metrics/{metric_id}/transition", {
      params: { path: { metric_id: metricId } },
      body: { to_status: toStatus, changed_by: changedBy, comment: comment || null },
    })
  );
}

export async function listGlossaryTerms(): Promise<GlossaryTermResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/governance/glossary"));
}

export async function listPolicies(): Promise<PolicyResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/governance/policies"));
}

export async function listConflicts(): Promise<ConflictResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/governance/conflicts"));
}

export async function detectConflicts(): Promise<ConflictResponse[]> {
  return unwrapResult(await apiClient.POST("/api/v1/governance/conflicts/detect"));
}

export async function resolveConflict(
  conflictId: string,
  winningObjectId?: string | null,
  notes?: string,
  resolvedBy: string = "admin",
  status: "resolved" | "accepted" = "resolved"
): Promise<ConflictResponse> {
  return unwrapResult(
    await apiClient.POST("/api/v1/governance/conflicts/{conflict_id}/resolve", {
      params: { path: { conflict_id: conflictId } },
      body: {
        status,
        winning_object_id: winningObjectId || null,
        resolution_notes: notes || "Resolved via governance UI",
        resolved_by: resolvedBy,
      },
    })
  );
}

export async function validateGovernance(
  entities: string[],
  includePiiScan: boolean = true
): Promise<GovernanceReport> {
  return unwrapResult(
    await apiClient.POST("/api/v1/governance/validate", {
      body: { entities, include_pii_scan: includePiiScan },
    })
  );
}
