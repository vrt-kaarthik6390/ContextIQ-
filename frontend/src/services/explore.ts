import { apiClient, unwrapResult } from "@/lib/api/client";
import type {
  ContextLineageResponse,
  DocumentResponse,
  EntityDetailResponse,
  EntitySearchResponse,
  NeighborResponse,
} from "./types";

export async function searchEntities(params: {
  q?: string;
  type?: string;
  status?: string;
  limit?: number;
  offset?: number;
}): Promise<EntitySearchResponse> {
  return unwrapResult(
    await apiClient.GET("/api/v1/context/entities", {
      params: {
        query: {
          q: params.q || undefined,
          type: params.type || undefined,
          status: params.status || undefined,
          limit: params.limit ?? 50,
          offset: params.offset ?? 0,
        },
      },
    })
  );
}

export async function getEntityDetail(entityId: string): Promise<EntityDetailResponse> {
  return unwrapResult(
    await apiClient.GET("/api/v1/context/entities/{entity_id}", {
      params: { path: { entity_id: entityId } },
    })
  );
}

export async function getEntityNeighbors(entityId: string): Promise<NeighborResponse[]> {
  return unwrapResult(
    await apiClient.GET("/api/v1/context/entities/{entity_id}/neighbors", {
      params: { path: { entity_id: entityId } },
    })
  );
}

export async function getEntityLineage(
  entityId: string,
  direction: "upstream" | "downstream",
  maxDepth: number = 4
): Promise<ContextLineageResponse> {
  return unwrapResult(
    await apiClient.GET("/api/v1/context/lineage/{entity_id}", {
      params: {
        path: { entity_id: entityId },
        query: { direction, max_depth: maxDepth },
      },
    })
  );
}

export async function listDocuments(): Promise<DocumentResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/documents"));
}
