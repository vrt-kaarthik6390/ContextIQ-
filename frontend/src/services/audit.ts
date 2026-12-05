import { apiClient, unwrapResult } from "@/lib/api/client";
import type {
  AuditLogRecord,
  SourceAccessRuleCreate,
  SourceAccessRuleResponse,
} from "./types";

export async function listAuditEvents(params: {
  actor?: string;
  action?: string;
  outcome?: string;
  limit?: number;
  offset?: number;
}): Promise<AuditLogRecord[]> {
  return unwrapResult(
    await apiClient.GET("/api/v1/audit", {
      params: {
        query: {
          actor: params.actor || undefined,
          action: params.action || undefined,
          outcome: params.outcome || undefined,
          limit: params.limit ?? 100,
          offset: params.offset ?? 0,
        },
      },
    })
  );
}

export async function listAccessRules(): Promise<SourceAccessRuleResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/security/access-rules"));
}

export async function createAccessRule(
  payload: SourceAccessRuleCreate
): Promise<SourceAccessRuleResponse> {
  return unwrapResult(await apiClient.POST("/api/v1/security/access-rules", { body: payload }));
}

export async function deleteAccessRule(ruleId: string): Promise<void> {
  unwrapResult(
    await apiClient.DELETE("/api/v1/security/access-rules/{rule_id}", {
      params: { path: { rule_id: ruleId } },
    })
  );
}
