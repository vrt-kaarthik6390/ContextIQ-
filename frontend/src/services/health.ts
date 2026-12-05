import { apiClient, unwrapResult } from "@/lib/api/client";
import type { DatabaseHealthResponse, HealthResponse } from "./types";

export async function getSystemHealth(): Promise<{
  backend: HealthResponse | null;
  database: DatabaseHealthResponse | null;
  requestId: string | null;
  error: string | null;
}> {
  try {
    const h = await apiClient.GET("/health");
    const requestId = h.response.headers.get("x-request-id");
    const backend = unwrapResult(h);
    let database: DatabaseHealthResponse | null = null;
    try {
      const db = await apiClient.GET("/health/db");
      if (db.data) database = db.data;
    } catch {
      database = null;
    }
    return { backend, database, requestId, error: null };
  } catch (err) {
    return {
      backend: null,
      database: null,
      requestId: null,
      error: err instanceof Error ? err.message : "Backend health check failed",
    };
  }
}
